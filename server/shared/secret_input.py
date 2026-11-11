"""Interactive secret entry with fixed feedback, never secret echo."""
import contextlib
import os
import sys


def _read(read_character, output):
    def next_character():
        value = read_character()
        if value in ('', '\x04'): raise EOFError('Pairing-code input ended.')
        if value == '\x03': raise KeyboardInterrupt
        return value
    characters = []
    pasted = False
    visible = None
    while True:
        status = 'Input received - press Enter to continue' if characters else 'Waiting for input…'
        if status != visible:
            output.write('\r' + status.ljust(48))
            output.flush()
            visible = status
        character = next_character()
        if character == '\x1b':
            # Bracketed paste keeps embedded newlines from submitting the code.
            sequence = next_character()
            if sequence == '[':
                for _ in range(16):
                    part = next_character()
                    sequence += part
                    if not part or part.isalpha() or part == '~':
                        break
            if sequence == '[200~': pasted = True
            elif sequence == '[201~': pasted = False
            continue
        if character in ('\r', '\n'):
            if not pasted and characters:
                return ''.join(characters)
            continue
        if character in ('\b', '\x7f'):
            if characters: characters.pop()
        elif character == '\x15':
            characters.clear()
        elif character.isprintable() and len(characters) <= 8192:
            characters.append(character)


@contextlib.contextmanager
def _keyboard():
    if os.name == 'nt':
        import msvcrt
        def read():
            character = msvcrt.getwch()
            if character in ('\x00', '\xe0'):
                msvcrt.getwch()  # Ignore arrow/function keys without inserting their scan code.
                return '\x00'
            return character
        yield read
    else:
        import termios
        descriptor = sys.stdin.fileno()
        saved = termios.tcgetattr(descriptor)
        settings = [*saved[:-1], saved[-1][:]]
        settings[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
        settings[6][termios.VMIN] = 1
        settings[6][termios.VTIME] = 0
        try:
            termios.tcsetattr(descriptor, termios.TCSANOW, settings)
            def read():
                value = os.read(descriptor, 1)
                return (value.decode('ascii', errors='ignore') or '\x00') if value else ''
            yield read
        finally:
            termios.tcsetattr(descriptor, termios.TCSAFLUSH, saved)


def read_secret(message):
    if not sys.stdin.isatty():
        raise ValueError('Enrollment needs an interactive terminal for pairing-code input. Rerun setup in a terminal.')
    output = sys.stderr
    bracketed = os.name != 'nt' and output.isatty()
    with _keyboard() as read:
        try:
            if bracketed: output.write('\x1b[?2004h')
            output.write(message.rstrip() + '\n')
            output.flush()
            return _read(read, output)
        finally:
            if bracketed: output.write('\x1b[?2004l')
            output.write('\n')
            output.flush()
