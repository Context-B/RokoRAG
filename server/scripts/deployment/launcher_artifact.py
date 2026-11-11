"""Validate the launcher shipped in a release; never compile or download code."""
import hashlib
import json
from pathlib import Path


def load_launcher(root: Path) -> tuple[bytes, str]:
    directory = root / 'deployment/swarm/bin/linux-amd64'
    from scripts.deployment.release_artifacts import is_release, verify_files
    if is_release(root):
        verify_files(root)
        binary = (directory / 'secret-entrypoint').read_bytes()
        if len(binary) < 20 or binary[:6] != b'\x7fELF\x02\x01' or binary[18:20] != b'\x3e\x00':
            raise ValueError('Invalid release launcher: expected Linux amd64 ELF.')
        return binary, hashlib.sha256(binary).hexdigest()
    try:
        manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
        binary = (directory / 'secret-entrypoint').read_bytes()
        source = (root / 'deployment/swarm/secret-entrypoint.go').read_bytes()
        checksum = hashlib.sha256(binary).hexdigest()
        if (manifest['version'] != 1 or manifest['platform'] != 'linux/amd64'
                or manifest['sha256'] != checksum
                or manifest['source_sha256'] != hashlib.sha256(source).hexdigest()
                or len(binary) < 20 or binary[:6] != b'\x7fELF\x02\x01'
                or binary[18:20] != b'\x3e\x00'):
            raise ValueError('artifact mismatch')
        return binary, checksum
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError('Missing or invalid bundled Linux amd64 secret launcher. '
                         'Obtain the complete verified RokoRAG release bundle matching this source. '
                         'Installation never compiles or downloads the launcher.') from error
