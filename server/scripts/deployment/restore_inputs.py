"""Terminal inputs for restore; never pass secret material through the shell."""
from datetime import datetime, timezone
import getpass
import sys
from pathlib import Path
from contextlib import contextmanager, ExitStack


class Cancelled(ValueError):
    pass


_line_editing_initialized = False


def enable_line_editing():
    """Activate terminal editing without retaining paths or accidental secrets."""
    global _line_editing_initialized
    if _line_editing_initialized or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    _line_editing_initialized = True
    try:
        import readline
    except ImportError:
        print('Terminal line editing is unavailable; use Backspace to correct input before pressing Enter.')
    else:
        readline.set_auto_history(False)


def prompt(message):
    enable_line_editing()
    value = input(message).strip()
    if value.lower() in {'q', 'cancel'}:
        raise Cancelled('Restore cancelled before database replacement.')
    return value


def backup_file(value):
    path = Path(value).expanduser().absolute()
    if not path.is_file():
        raise ValueError(f'Backup file does not exist or is not a regular file: {path}')
    with path.open('rb'):
        pass
    return path


def backup_path(value=None, *, interactive=True):
    while True:
        try:
            return backup_file(value if value is not None else prompt('Backup file path (visible; q to cancel): '))
        except Cancelled:
            raise
        except (ValueError, OSError) as error:
            if not interactive:
                raise
            print(str(error))
            value = None


def choose_backup(folder):
    print('Choose a backup. Enter q to cancel.')
    try:
        entries = [(p, p.stat()) for p in Path(folder).glob('backup-*.tar.age') if p.is_file() and not p.is_symlink()]
    except OSError:
        entries = []
        print('The export folder could not be read. You can enter another backup path.')
    entries.sort(key=lambda item: (item[1].st_mtime, item[0].name), reverse=True)
    for index, (path, info) in enumerate(entries, 1):
        date = datetime.fromtimestamp(info.st_mtime, timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        print(f'{index}. {path.name} — modified {date} — {info.st_size / 1024**2:.1f} MiB')
    if not entries:
        print('No completed backup files found in ' + str(folder))
    print('p. Enter another file path')
    while True:
        choice = prompt('Backup number, p, or q: ')
        try:
            if choice.lower() == 'p':
                return backup_path()
            if choice.isdigit() and 1 <= int(choice) <= len(entries):
                return backup_file(entries[int(choice) - 1][0])
            print('Choose a listed number, p, or q.')
        except (ValueError, OSError) as error:
            if isinstance(error, Cancelled):
                raise
            print(str(error))


def read_identity(path=None, *, paste=False):
    if path is None:
        while True:
            choice = '2' if paste else prompt('Private key: 1 = read a key file, 2 = paste the key, q = cancel: ')
            if choice == '1':
                path = Path(prompt('Private key file path (visible): ')).expanduser()
                break
            if choice == '2':
                print('Paste only the AGE-SECRET-KEY-... line. Input is hidden because it is secret.')
                text = getpass.getpass('Private key (hidden): ')
                if text.strip().lower() in {'q', 'cancel'}:
                    raise Cancelled('Restore cancelled before database replacement.')
                break
            print('Choose 1, 2, or q.')
    if path is not None:
        with Path(path).expanduser().open('r', encoding='utf-8-sig') as stream:
            text = stream.read(65537)
        if len(text) > 65536:
            raise ValueError('Private key file is too large.')
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith('#')]
    if len(lines) != 1:
        raise ValueError('Supply exactly one age private key; comments are allowed in key files.')
    try:
        from pyrage.x25519 import Identity
        Identity.from_str(lines[0])
    except Exception:
        raise ValueError('Invalid age private key. Supply the AGE-SECRET-KEY-... line, not the public key or a file path.') from None
    return lines[0]


def retry_identity(path=None, *, interactive):
    while True:
        try:
            paste = False
            if path is None and interactive:
                choice = prompt('Private key: 1 = read a key file, 2 = paste the key, q = cancel: ')
                if choice == '1':
                    path = Path(prompt('Private key file path (visible; q to cancel): ')).expanduser()
                elif choice == '2':
                    paste = True
                else:
                    print('Choose 1, 2, or q.')
                    continue
            return read_identity(path, paste=paste)
        except Cancelled:
            raise
        except (ValueError, OSError) as error:
            if not interactive:
                raise
            # Unicode errors can contain fragments of the secret file.
            print('Key file is not valid UTF-8 text.' if isinstance(error, UnicodeError) else str(error))
            if path is not None:
                value = prompt('Key file path (visible), m to change input method, or q to cancel: ')
                path = None if value.lower() == 'm' else Path(value)
            else:
                path = None


@contextmanager
def verified_input(package, identity_file, staging, budget, folder, *, interactive, progress=print):
    from scripts.deployment import backup_package
    while True:
        identity = retry_identity(identity_file, interactive=interactive)
        progress('Decrypting and checking the backup package…', flush=True)
        with ExitStack() as resources:
            try:
                files, manifest = resources.enter_context(backup_package.verified(
                    package, identity, directory=staging, max_bytes=budget))
            except backup_package.DecryptionError as error:
                if not interactive:
                    raise
                print(str(error))
            else:
                del identity
                # Exceptions from restore itself must never enter the retry loop.
                yield package, files, manifest
                return
        del identity
        while True:
            choice = prompt('1 = try another key, 2 = choose another backup, q = cancel: ')
            if choice in {'1', '2'}:
                break
            print('Choose 1, 2, or q.')
        identity_file = None
        if choice == '2':
            package = choose_backup(folder)
