"""Resolve release image locations for builds, Linux installs and WSLC helpers.

Use upstream for third-party inputs and resolve for manifest entries. The
receipt function snapshots non-secret overrides in installation state.
refresh_attempt replaces that file only at the start of a fresh Windows
install attempt. Both use the manifest hash to isolate release selections.
"""
import json
import os
import re
from pathlib import Path

from scripts.deployment.release_artifacts import file_checksum, validate_repository_prefix

VARIABLES = {'rokorag': 'ROKORAG_IMAGE_REPOSITORY', 'docker.io': 'ROKORAG_DOCKERHUB_REGISTRY',
             'ghcr.io': 'ROKORAG_GHCR_REGISTRY', 'quay.io': 'ROKORAG_QUAY_REGISTRY'}
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')


def overrides(environment=None):
    """Return validated source overrides from this caller, ignoring empty values."""
    environment = os.environ if environment is None else environment
    sources = {}
    for source, variable in VARIABLES.items():
        value = environment.get(variable)
        if not value:
            continue
        try:
            if source != 'rokorag' and '/' in value:
                raise ValueError('expected a registry host without a namespace')
            validate_repository_prefix(value if source == 'rokorag' else value + '/probe')
            host = value.split('/')[0]
            if '.' not in host and ':' not in host and host != 'localhost':
                raise ValueError('use a fully qualified registry hostname or host:port')
        except ValueError as error:
            raise ValueError(f'{variable}: {error}') from error
        sources[source] = value
    return sources


def upstream(reference, sources):
    """Expand Docker familiar names, preserving upstream repository, tag and digest."""
    first, sep, tail = reference.partition('/')
    if not sep or not ('.' in first or ':' in first or first == 'localhost'):
        first, tail = 'docker.io', reference
    if first == 'docker.io' and '/' not in tail:
        tail = 'library/' + tail
    return sources.get(first, first) + '/' + tail


def resolve(item, sources):
    """Return an explicit digest reference; source selection cannot change content."""
    ref = item['reference']
    repo, sep, digest = ref.partition('@')
    if not sep or not DIGEST.fullmatch(digest) or item['platform'] != 'linux/amd64':
        raise ValueError(f'Invalid linux/amd64 release image: {ref}')
    group = item['sourceGroup']
    if group == 'rokorag':
        return sources.get(group, repo.rsplit('/', 1)[0]) + '/' + ref.rsplit('/', 1)[-1]
    if group not in VARIABLES or group != repo.split('/')[0]:
        raise ValueError(f'Invalid image source for {ref}')
    return upstream(ref, sources)


def _receipt_path(root, state):
    """Return the state file for one release directory, independent of its installer version."""
    name = file_checksum(Path(root) / 'release-manifest.json')
    return Path(state) / 'image-sources' / (name + '.json')


def refresh_attempt(root, state, environment):
    """Replace provisional Windows sources from a complete variable map before planning.

    The single fresh-install host supplies every supported variable, including
    blanks for cleared settings. Invalid input must leave the last attempt intact.
    """
    from shared.native_enrollment import atomic_write

    if not isinstance(environment, dict) or set(environment) != set(VARIABLES.values()) or not all(
            isinstance(value, str) for value in environment.values()):
        raise ValueError('Expected all Windows image source settings for this installation attempt.')
    selected = overrides(environment)
    atomic_write(_receipt_path(root, state), json.dumps(selected))


def receipt(root, state, *, capture=False):
    """Read the release-specific source map, capturing it once before mutation.

    The manifest checksum separates candidate and prior releases even when
    both use the same version label. A hard link publishes a complete receipt
    without overwriting a competing installer's first selection.
    """
    import tempfile
    path = _receipt_path(root, state)
    directory = path.parent
    if path.is_file():
        return json.loads(path.read_text(encoding='utf-8'))
    environment = dict(os.environ)
    metadata = Path(root).parent / 'installer-manifest.json'
    if os.name == 'nt' and metadata.is_file():
        import winreg
        version = json.loads(metadata.read_text(encoding='utf-8-sig'))['InstallerVersion']
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Context B\RokoRAG\ImageSources' + chr(92) + version) as key:
                for variable in VARIABLES.values():
                    if variable not in environment:
                        try:
                            environment[variable] = winreg.QueryValueEx(key, variable)[0]
                        except FileNotFoundError:
                            continue
        except FileNotFoundError:
            pass
    selected = overrides(environment)
    if capture:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False, mode='w', encoding='utf-8') as handle:
            temp = Path(handle.name)
            json.dump(selected, handle)
        try:
            try:
                os.link(temp, path)
            except FileExistsError:
                return json.loads(path.read_text(encoding='utf-8'))
        finally:
            temp.unlink()
    return selected


if __name__ == '__main__':
    # Backup preview runs before a machine profile exists on replacement PCs.
    import sys
    release, state = map(Path, sys.argv[1:])
    manifest = json.loads((release / 'release-manifest.json').read_text(encoding='utf-8'))
    if manifest.get('imageDelivery') != 'registry-v1':
        raise SystemExit('Restore requires a registry-based release.')
    sources = receipt(release, state, capture=True)
    print(json.dumps({service: resolve(manifest['images'][service]['default'], sources)
                      for service in ('console', 'postgres')}))
