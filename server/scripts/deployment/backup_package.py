"""Versioned recovery packages using age authenticated public-key encryption.

Only the recipient is retained on the server. The customer retains the private
key separately and supplies it transiently for recovery verification.
"""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile

MAX_MANIFEST = 1024 * 1024


class DecryptionError(ValueError):
    """Key mismatch or damaged ciphertext; safe to retry before restoration."""


def generate_key():
    from pyrage import x25519
    identity = x25519.Identity.generate()
    return str(identity.to_public()), str(identity)


def checksum(path, check=None):
    with Path(path).open('rb') as stream:
        digest = hashlib.sha256()
        while data := stream.read(1024 * 1024):
            if check:
                check()
            digest.update(data)
        return digest.hexdigest()


def safe_name(name):
    path = PurePosixPath(name)
    return (isinstance(name, str) and bool(name) and not path.is_absolute() and '\\' not in name
            and ':' not in name and all(part not in {'', '.', '..'} for part in name.split('/')))


def create(destination, files, metadata, recipient, *, staging=None, check=None):
    import pyrage
    public = pyrage.x25519.Recipient.from_str(recipient)
    destination = Path(destination)
    if any(not safe_name(name) or name == 'manifest.json' for name in files):
        raise ValueError('Invalid recovery package member.')
    manifest = dict(version=1, metadata=metadata, files={
        name: dict(size=Path(path).stat().st_size, sha256=checksum(path, check)) for name, path in files.items()})
    encoded = json.dumps(manifest, sort_keys=True).encode()
    if len(encoded) > MAX_MANIFEST:
        raise ValueError('Recovery manifest is too large.')
    with tempfile.TemporaryDirectory(dir=staging or destination.parent, prefix='package-') as directory:
        plain = Path(directory) / 'recovery.tar'
        with tarfile.open(plain, 'w') as archive:
            info = tarfile.TarInfo('manifest.json')
            info.size, info.mode = len(encoded), 0o600
            archive.addfile(info, io.BytesIO(encoded))
            for name, path in files.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode = manifest['files'][name]['size'], 0o600
                with Path(path).open('rb') as stream:
                    class HashingReader:
                        def __init__(self):
                            self.digest = hashlib.sha256()

                        def read(self, size=-1):
                            if check:
                                check()
                            data = stream.read(size)
                            self.digest.update(data)
                            return data
                    reader = HashingReader()
                    archive.addfile(info, reader)
                    if reader.digest.hexdigest() != manifest['files'][name]['sha256']:
                        raise ValueError('Recovery source changed while the package was being created.')
        # Exclusive creation prevents following a supplied symlink/overwriting
        # an earlier package. age streams rather than loading a DB into memory.
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with plain.open('rb') as source, os.fdopen(fd, 'wb') as output:
                class CheckedReader:
                    def read(self, size=-1):
                        if check:
                            check()
                        return source.read(size)
                pyrage.encrypt_io(CheckedReader(), output, [public])
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
    return manifest


@contextmanager
def verified(package, identity, *, directory, max_bytes=16 * 1024**3):
    """Decrypt, check the entire manifest, and expose only verified regular files.

    Caller provides an owned work directory and disk budget, never a browser
    path. No archive extraction is performed until age authentication succeeds.
    """
    import pyrage
    private = pyrage.x25519.Identity.from_str(identity.strip())
    with tempfile.TemporaryDirectory(dir=directory, prefix='recovery-') as temporary:
        root = Path(temporary)
        plain = root / 'archive.tar'
        io_errors = []
        class CheckedSource:
            def __init__(self, source):
                self.source = source

            def read(self, size=-1):
                try:
                    return self.source.read(size)
                except OSError as error:
                    io_errors.append(error)
                    raise
        class BoundedWriter:
            def __init__(self, output):
                self.output, self.total = output, 0

            def write(self, data):
                self.total += len(data)
                if self.total > max_bytes:
                    error = ValueError('Recovery package exceeds the available restore budget.')
                    io_errors.append(error)
                    raise error
                try:
                    return self.output.write(data)
                except OSError as error:
                    io_errors.append(error)
                    raise

            def flush(self):
                try:
                    return self.output.flush()
                except OSError as error:
                    io_errors.append(error)
                    raise

        with Path(package).open('rb') as source, plain.open('xb') as output:
            try:
                pyrage.decrypt_io(CheckedSource(source), BoundedWriter(output), [private])
            except Exception as error:
                if io_errors:
                    raise io_errors[0] from None
                # age also reports ciphertext authentication failures as OSError.
                # Actual source/output failures have been captured above.
                if isinstance(error, (pyrage.DecryptError, OSError)):
                    raise DecryptionError('Recovery package could not be decrypted. The key may not match, or the backup may be damaged.') from None
                raise
        with tarfile.open(plain, 'r:') as archive:
            members = archive.getmembers()
            if (not members or members[0].name != 'manifest.json' or members[0].size > MAX_MANIFEST
                    or len(members) > 10000 or sum(item.size for item in members) > max_bytes
                    or any(not item.isfile() or not safe_name(item.name) for item in members)
                    or len({item.name for item in members}) != len(members)):
                raise ValueError('Invalid recovery archive contents.')
            manifest = json.load(archive.extractfile(members[0]))
            if (manifest.get('version') != 1 or not isinstance(manifest.get('files'), dict)
                    or set(manifest['files']) != {item.name for item in members[1:]}):
                raise ValueError('Unsupported or incomplete recovery manifest.')
            destination = root / 'verified'
            destination.mkdir(mode=0o700)
            for member in members[1:]:
                entry = manifest['files'][member.name]
                if member.size != entry['size']:
                    raise ValueError('Recovery member size differs from its manifest.')
                path = destination.joinpath(*PurePosixPath(member.name).parts)
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                digest = hashlib.sha256()
                with archive.extractfile(member) as source, path.open('xb') as output:
                    while data := source.read(1024 * 1024):
                        output.write(data)
                        digest.update(data)
                if digest.hexdigest() != entry['sha256']:
                    raise ValueError('Recovery member failed its integrity check.')
        if manifest.get('metadata', {}).get('backup_type') == 'full':
            from scripts.deployment import tde_seal
            if tde_seal.validate_manifest(manifest):
                key = tde_seal.decrypt(destination, manifest, identity)
                del key
        yield destination, manifest


def publish_package(destination, database_tar, metadata, recipient, *, tde_key, check=None):
    """Shared by the production exporter and isolated restore acceptance test."""
    from scripts.deployment import tde_seal, export_storage as storage
    destination = Path(destination)
    partial = destination.with_name('.' + destination.name + '.partial')
    if destination.exists() or partial.exists():
        raise storage.ExportError('Backup output already exists.')
    try:
        ciphertext, recovery = tde_seal.seal(tde_key, recipient)
        with tempfile.TemporaryDirectory(dir=Path(database_tar).parent, prefix='sealed-key-') as directory:
            sealed = Path(directory) / 'tde.keyring.age'
            with sealed.open('xb') as stream:
                stream.write(ciphertext)
            metadata = dict(metadata, tde_recovery=recovery, recovery_tooling='tde-keyring-included',
                            external_keys_required=['age identity'])
            create(partial, {'database.tar': Path(database_tar), tde_seal.MEMBER: sealed},
                                  metadata, recipient, staging=Path(database_tar).parent, check=check)
        os.rename(partial, destination)
        if os.name == 'posix':
            descriptor = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        partial.unlink(missing_ok=True)


def validate_archive(path, major, budget):
    """Check regular files, paths, PostgreSQL major and expanded size before extracting a physical backup tar."""
    with tarfile.open(path, 'r:') as archive:
        names, total = set(), 0
        for member in archive:
            name = member.name.removeprefix('./').rstrip('/')
            if name in {'', '.'} and member.isdir():
                continue
            if (not safe_name(name) or name in names or
                    not (member.isfile() or member.isdir()) or member.mode & 0o7000):
                raise ValueError('Unsafe or duplicate database archive member.')
            names.add(name)
            total += member.size
            if total > budget:
                raise ValueError('Database exceeds the restore capacity budget.')
        required = {'PG_VERSION', 'global/pg_control', 'backup_manifest', 'pg_tde/wal_keys'}
        if not required <= names:
            raise ValueError('Incomplete physical database backup.')
        versions = [m for m in archive.getmembers() if m.name.removeprefix('./') == 'PG_VERSION']
        if versions[0].size > 16 or archive.extractfile(versions[0]).read().decode().strip() != major:
            raise ValueError('PostgreSQL major version mismatch.')


def verify_reads(sql):
    """Run read probes through a database SQL callback, raising if TDE tables or vectors cannot be read."""
    sql('SELECT pg_tde_verify_default_key()')
    sql("DO $$ DECLARE r record; BEGIN FOR r IN SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_am a ON a.oid=c.relam WHERE a.amname='tde_heap' AND c.relkind='r' LOOP EXECUTE format('SELECT count(*) FROM %I.%I', r.nspname, r.relname); END LOOP; END $$")
    sql("DO $$ DECLARE r record; BEGIN FOR r IN SELECT n.nspname,c.relname,a.attname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_type t ON t.oid=a.atttypid WHERE t.typname='vector' AND c.relkind='r' AND NOT a.attisdropped LOOP EXECUTE format('SELECT %I <-> %I FROM %I.%I WHERE %I IS NOT NULL LIMIT 1',r.attname,r.attname,r.nspname,r.relname,r.attname); END LOOP; END $$")
