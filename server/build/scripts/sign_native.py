"""Sign a built Native release independently of the build.

Use sign_native_archive or the command-line main entry point. The signer
extracts into temporary storage, calls SignTool and Azure Artifact Signing,
and writes a new ZIP and SHA-256 sidecar next to the original.
"""
import argparse
import json
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from build_release import file_checksum, package, run, verify_files
from manage_release import extract


def _signing_paths():
    """Resolve the three configured signing inputs to existing Windows files."""
    if os.name != 'nt':
        raise ValueError('Native signing requires a Windows signing host.')
    paths = []
    for variable in ('ROKORAG_SIGNTOOL', 'ROKORAG_ARTIFACT_SIGNING_DLIB', 'ROKORAG_ARTIFACT_SIGNING_METADATA'):
        value = os.environ.get(variable)
        if not value or not Path(value).is_file():
            raise ValueError(f'{variable} must point to an existing file.')
        paths.append(Path(value).resolve())
    return tuple(paths)


def _extract_native(source, payload):
    """Validate a ZIP's Windows paths and return its verified Native manifest."""
    names = set()
    with zipfile.ZipFile(source) as archive:
        for member in archive.infolist():
            name = member.orig_filename.removesuffix('/')
            # ZIP paths must survive Windows extraction without normalization.
            if ('\\' in name or any(part in {'', '.', '..'} or ntpath.isreserved(part) for part in name.split('/'))
                    or name.casefold() in names):
                raise ValueError(f'Invalid or duplicate Native ZIP entry: {name!r}')
            names.add(name.casefold())
    extract(source, payload)
    manifest_path = payload / 'release-manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if (not isinstance(manifest, dict) or manifest.get('artifact') != 'native'
            or manifest.get('schemaVersion') != 1 or not isinstance(manifest.get('version'), str)):
        raise ValueError('Unsupported Native release manifest.')
    executable = 'native/win-x64/RokoRAG.Agent.Host.exe'
    native = manifest.get('native')
    if not isinstance(native, dict) or native.get('runtime') != 'win-x64' or native.get('executable') != executable:
        raise ValueError('Expected a win-x64 RokoRAG Native host.')
    verify_files(payload, manifest)
    actual_files = {path.relative_to(payload).as_posix() for path in payload.rglob('*')
                    if path.is_file() and path != manifest_path}
    if actual_files != manifest['files'].keys() or executable not in actual_files:
        raise ValueError('Native ZIP file inventory does not match its manifest.')
    return manifest


def _sign_payload(payload, signing_paths):
    """Sign staged first-party Windows binaries and PowerShell scripts in place."""
    signtool, dlib, metadata = signing_paths
    binaries = payload / 'native/win-x64'
    files = [binaries / 'RokoRAG.Agent.Host.exe']
    files.extend(sorted(binaries.rglob('RokoRAG.Agent.*.dll')))
    files.extend(sorted(path for path in payload.rglob('*') if path.is_file() and path.suffix.lower() == '.ps1'))
    for path in files:
        run([signtool, 'sign', '/fd', 'SHA256', '/tr', 'http://timestamp.acs.microsoft.com',
             '/td', 'SHA256', '/dlib', dlib, '/dmdf', metadata, path])
        # SignTool reports a missing timestamp as a warning with a nonzero exit.
        run([signtool, 'verify', '/pa', '/tw', path])


def _publish_new(staged, target):
    """Expose a staged file atomically, failing if its destination exists."""
    if os.name == 'nt':
        staged.rename(target)
    else:
        # POSIX rename replaces the destination. Link preserves it on collision.
        os.link(staged, target)


def sign_native_archive(source: Path) -> Path:
    """Verify and sign an existing Native ZIP, returning the new signed ZIP path.

    The original is read-only. A matching input sidecar is checked when present.
    Publish the signed ZIP last so consumers see its checksum when it appears.
    """
    source = source.absolute()
    if source.suffix != '.zip' or source.stem.lower().endswith('-signed') or not source.is_file():
        raise ValueError('Choose an existing unsigned Native ZIP.')
    target = source.with_name(f'{source.stem}-signed.zip')
    checksum = target.with_suffix('.zip.sha256')
    for path in (target, checksum):
        if os.path.lexists(path):
            raise FileExistsError(f'Signed output already exists: {path}')
    source_checksum = source.with_suffix(source.suffix + '.sha256')
    if source_checksum.exists():
        fields = source_checksum.read_text(encoding='ascii').split()
        if not fields or fields[0].lower() != file_checksum(source):
            raise ValueError(f'Input ZIP checksum mismatch: {source.name}')
    # Stage on the destination volume so publishing uses atomic filesystem operations.
    with tempfile.TemporaryDirectory(prefix='.rokorag-sign-', dir=source.parent) as directory:
        work = Path(directory)
        payload = work / 'payload'
        payload.mkdir()
        manifest = _extract_native(source, payload)
        _sign_payload(payload, _signing_paths())
        staged = package(payload, work, manifest['version'], manifest, bundle_name=target.name)
        _publish_new(staged.with_suffix('.zip.sha256'), checksum)
        try:
            _publish_new(staged, target)
        except BaseException:
            checksum.unlink()
            raise
    return target


def main() -> int:
    """Parse the input ZIP path, report the signed output, and return an exit status."""
    parser = argparse.ArgumentParser(description='Sign the files inside an existing RokoRAG Native ZIP.')
    parser.add_argument('--zip-path', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(sign_native_archive(args.zip_path))
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        print(f'Native signing failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
