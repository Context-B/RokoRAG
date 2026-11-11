"""Windows-share input handling; validation does not establish share access."""
import re


def smb_location(value):
    if not isinstance(value, str) or not value.startswith('\\\\'):
        raise ValueError(r'Enter a Windows UNC location such as \\server\share\backups.')
    parts = value[2:].split('\\')
    if len(parts) < 2 or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}', parts[0]):
        raise ValueError('Enter a server name and share.')
    if any(not part or part in {'.', '..'} or part.endswith((' ', '.'))
           or any(ord(c) < 32 or ord(c) == 127 or c in '/:*?"<>|' for c in part)
           for part in parts[1:]):
        raise ValueError('The backup share contains an unsupported path component.')
    return dict(unc=value, source='//' + '/'.join(parts[:2]), subdirectory='/'.join(parts[2:]))


def credentials(username, password, domain=''):
    for name, value in [('username', username), ('password', password), ('domain', domain)]:
        if not isinstance(value, str) or any(c in value for c in '\r\n\0'):
            raise ValueError(f'Invalid SMB {name}.')
    if not username or not password:
        raise ValueError('SMB username and password are required.')
    return f'username={username}\npassword={password}\ndomain={domain}\n'
