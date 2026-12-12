"""Shared release image recipes and strict, build-free artifact selection."""
import copy
import hashlib
import json
from pathlib import Path
import re

PLATFORM = 'linux/amd64'
MANIFEST = 'release-manifest.json'
VARIABLE = re.compile(r'\$\{([A-Z][A-Z0-9_]*)(?::-([^}]*))?\}')


def validate_repository_prefix(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]{1,5})?(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+', value):
        raise ValueError('Use an image repository prefix such as registry.example.com:5001/rokorag-dev, without a scheme, credentials, tag or digest.')
    host = value.split('/')[0]
    if ':' in host and not 1 <= int(host.rsplit(':', 1)[1]) <= 65535:
        raise ValueError('Registry port must be between 1 and 65535.')
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_checksum(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def expand(value, settings):
    if isinstance(value, dict):
        return {key: expand(item, settings) for key, item in value.items()}
    if isinstance(value, str):
        def replace(match):
            result = settings.get(match[1]) or match[2]
            if result is None:
                raise ValueError(f'Missing release build setting: {match[1]}')
            return result
        return VARIABLE.sub(replace, value)
    return value


def variant(name, settings):
    if name in {'docling', 'docling-audio', 'fastembed'}:
        key = 'FASTEMBED_GPU_UUID' if name == 'fastembed' else 'DOCLING_GPU_UUID'
        return 'gpu' if settings.get(key) else 'cpu'
    return 'default'


def recipe(service, name, settings, selected=None):
    selected = selected or variant(name, settings)
    build = expand(copy.deepcopy(service.get('build')), settings)
    from shared.docling_images import image
    if name == 'docling-audio':
        build['args']['DOCLING_BASE_IMAGE'] = image(settings, selected)
        build['args']['DOCLING_TRITON_VERSION'] = '3.7.1' if selected == 'gpu' else '3.8.0'
    if build:
        # Release images never contain IDE debugging dependencies.
        if name in {'console', 'rokorag'}:
            build['dockerfile'] = build['dockerfile'].replace('.dev', '')
            build.get('args', {}).pop('PYDEVD_PYCHARM_VERSION', None)
        if name == 'fastembed':
            build.setdefault('args', {})['FASTEMBED_EXTRA'] = (
                'fastembed-gpu-service' if selected == 'gpu' else 'fastembed-service')
    return {'platform': PLATFORM, 'build': build,
            'upstream': None if build else (image(settings, selected) if name == 'docling' else expand(service['image'], settings)),
            'secretAdapter': bool(service.get('x-rokorag-secret-wrapper'))}


def catalog(root):
    root = Path(root)
    template = json.loads((root / 'deployment/swarm/stack.template.json').read_text())
    settings = json.loads((root / 'deployment/swarm/development.json').read_text())['settings']
    return {name: {choice: recipe(service, name, settings, choice)
                   for choice in (('cpu', 'gpu') if name in {'fastembed', 'docling', 'docling-audio'} else ('default',))}
            for name, service in template['services'].items()}


def is_release(root):
    return (Path(root) / MANIFEST).exists() or (Path(root) / '.release-bundle').exists()


def read_manifest(root):
    try:
        data = json.loads((Path(root) / MANIFEST).read_text(encoding='utf-8'))
        if data['schemaVersion'] != 1 or data['platform'] != PLATFORM or not isinstance(data['images'], dict):
            raise ValueError('Unsupported release manifest')
        if data.get('artifact') not in (None, 'native', 'docker'):
            raise ValueError('Unsupported release artifact')
        return data
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError('Missing or invalid release manifest. Obtain the complete release ZIP; installation cannot build missing artifacts.') from error


def verify_files(root, manifest=None):
    root = Path(root).resolve()
    data = manifest or read_manifest(root)
    files = data.get('files')
    if not isinstance(files, dict) or not files:
        raise ValueError('Release manifest has no file checksums.')
    for relative, checksum in files.items():
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise ValueError(f'Missing or invalid release file: {relative}')
        if file_checksum(target) != checksum:
            raise ValueError(f'Release file checksum mismatch: {relative}')


def native_path(root):
    root = Path(root).resolve()
    manifest = read_manifest(root)
    verify_files(root, manifest)
    native = manifest['native']
    if native['runtime'] != 'win-x64' or not isinstance(native.get('selfContained'), bool):
        raise ValueError('Unsupported Native release artifact.')
    executable = (root / native['executable']).resolve()
    if not executable.is_relative_to(root) or not executable.is_file():
        raise ValueError('Native executable is missing from the release.')
    return executable


def select_images(root, config, stack):
    data = read_manifest(root)
    template = json.loads((Path(root) / 'deployment/swarm/stack.template.json').read_text())
    from scripts.deployment import image_sources
    from scripts.deployment.installation_paths import installation_directory
    registry = data.get('imageDelivery') == 'registry-v1'
    sources = image_sources.receipt(root, installation_directory(config['stack'])) if registry else {}
    selected = {}
    for name, service in stack['services'].items():
        choice = variant(name, config['settings'])
        try:
            artifact = data['images'][name][choice]
            expected = recipe(template['services'][name], name, config['settings'], choice)
            if artifact['recipeHash'] != fingerprint(expected):
                raise ValueError(f'{name}: custom image/build settings require a custom release.')
            reference = artifact['reference']
            # Docker references select images in both offline and registry releases.
            # imageId/sourceImageId are build provenance, not installation requirements.
            if not isinstance(reference, str) or not re.fullmatch(
                    r'(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]+)?/)*'
                    r'[a-z0-9]+(?:[._-][a-z0-9]+)*'
                    r'(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}(?:@sha256:[a-f0-9]{64})?|@sha256:[a-f0-9]{64})', reference):
                raise ValueError(f'{name}: release image must have a Docker version tag or digest.')
            prefix = config.get('image_repository_prefix')
            if registry:
                reference = image_sources.resolve(artifact, sources)
            elif prefix:
                prefix = validate_repository_prefix(prefix)
                if expected['build'] or expected['secretAdapter']:
                    reference = prefix + '/' + reference.rsplit('/', 1)[-1]
        except (KeyError, TypeError) as error:
            raise ValueError(f'Release has no {name}/{choice} artifact. No build fallback is allowed.') from error
        selected[name] = reference
        service['image'] = reference
        if name == 'console' and data.get('version'):
            service.setdefault('environment', {})['ROKORAG_RELEASE_VERSION'] = data['version']
        # Source-development commands use an IDE launcher absent from release images.
        command = service.get('command', [])
        if isinstance(command, list) and command[:3] == ['python', '-Xfrozen_modules=off', 'scripts/pycharm_debug.py']:
            service['command'] = ['python', '-m', *command[3:]]
        environment = service.get('environment', {})
        for key in list(environment):
            if key.startswith('PYCHARM_DEBUG_'):
                del environment[key]
        if expected['secretAdapter']:
            health = service.get('healthcheck', {}).get('test', [])
            launcher = '/usr/local/bin/rokorag-secret-entrypoint'
            if health and health[0] in {'CMD', 'CMD-SHELL'} and (len(health) < 2 or health[1] != launcher):
                command = health[1:] if health[0] == 'CMD' else ['/bin/sh', '-c', health[1]]
                service['healthcheck']['test'] = ['CMD', launcher, *command]
    return selected


def bundled_references(manifest):
    """Explicit archive membership, with compatibility for older complete bundles."""
    archive = manifest.get('imageArchive')
    if not archive:
        return set()
    references = archive.get('references')
    if references is None:
        return {item['reference'] for variants in manifest['images'].values() for item in variants.values()}
    if not isinstance(references, list) or not all(isinstance(ref, str) for ref in references):
        raise ValueError('Invalid bundled image reference list.')
    return set(references)


def verify_registry_image(docker, reference, verbose=False):
    """Verify a linux/amd64 manifest binding or acquire it with an engine-verified pull."""
    _, separator, digest = reference.partition('@')
    if not separator or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        raise ValueError(f'Expected a registry manifest digest for {reference}')
    info = docker.inspect('image', reference) or {}
    digests = {entry.rsplit('@', 1)[-1] for entry in info.get('RepoDigests') or []}
    if digest not in digests and (info.get('Descriptor') or {}).get('digest') != digest:
        try:
            docker.run('pull', '--platform', PLATFORM, reference, stream=verbose)
        except Exception as error:
            raise ValueError(f'Cannot pull {reference}: {error}') from error
        info = docker.inspect('image', reference) or {}
    if (info.get('Os'), info.get('Architecture')) != ('linux', 'amd64'):
        raise ValueError(f'Expected {PLATFORM} content for {reference}.')


def pull_images(root, docker, config, stack, *, rebuild=False, verbose=False):
    if rebuild:
        raise ValueError('--rebuild is a source-development option, not a release installation option.')
    from scripts.deployment.registry_trust import trust_bundle_registry
    manifest = read_manifest(root)
    if manifest.get('imageDelivery') == 'registry-v1':
        from scripts.deployment import image_sources
        from scripts.deployment.installation_paths import installation_directory
        image_sources.receipt(root, installation_directory(config['stack']), capture=True)
    selected = select_images(root, config, stack)  # Validate all before pulling anything.
    if manifest.get('imageDelivery') == 'registry-v1':
        # Keep both the current installation and the candidate runnable before migration.
        prior = set(config.get('images', {}).values())
        for reference in sorted(prior.union(selected.values())):
            verify_registry_image(docker, reference, verbose)
        config['images'] = dict(selected)
        config['image_inputs'] = {name: fingerprint(ref) for name, ref in selected.items()}
        return
    bundled = bundled_references(manifest).intersection(selected.values())
    if bundled:
        # Loading only the manager would leave worker nodes unable to run these images.
        info = json.loads(docker.run('info', '--format', '{{json .Swarm}}'))
        if info.get('Nodes') != 1:
            raise ValueError('Bundled images require a single-node Swarm. Use a registry build for multiple Docker nodes.')
        metadata = manifest['imageArchive']
        archive = (Path(root) / metadata['path']).resolve()
        if (not archive.is_relative_to(Path(root).resolve()) or not archive.is_file()
                or manifest.get('files', {}).get(metadata['path']) != metadata['sha256']
                or file_checksum(archive) != metadata['sha256']):
            raise ValueError('Bundled image archive is missing or its checksum does not match.')
        if any(not docker.inspect('image', ref) for ref in bundled):
            print('Loading bundled application images into Docker; this may take several minutes.', flush=True)
            output = docker.run('image', 'load', '--input', str(archive))
            if any(marker in (output or '').lower() for marker in ('error unpacking', 'failed to extract', 'no space left', 'apply layer error')):
                raise ValueError('Docker could not unpack bundled images. Check free space under /var/lib/docker and /var/lib/containerd, then retry.')
        else:
            print('Required bundled images are already installed; skipping image import.', flush=True)
        for ref in bundled:
            if not docker.inspect('image', ref):
                raise ValueError(f'Bundled image reference is missing after loading the archive: {ref}')
    override = config.get('image_repository_prefix')
    registry = manifest.get('developmentRegistry')
    if not override or not registry or override.split('/')[0] == registry['endpoint']:
        trust_bundle_registry(root, docker, manifest)
    else:
        print('Registry address overridden; the target Docker engine must trust its TLS certificate.', flush=True)
    for reference in sorted(set(selected.values())):
        if reference not in bundled and not docker.inspect('image', reference):
            docker.run('pull', '--platform', PLATFORM, reference, stream=verbose)
        info = docker.inspect('image', reference)
        services = ', '.join(name for name, ref in selected.items() if ref == reference)
        if not info:
            raise ValueError(f'Release image is unavailable for {services}: {reference}')
        if not info.get('Os') or not info.get('Architecture'):
            raise ValueError(f'Release image metadata is incomplete for {services}: {reference}. '
                             'Docker cannot read its platform configuration. Verify the bundle export/import; '
                             'this is not evidence of a platform mismatch.')
        if info.get('Os') != 'linux' or info.get('Architecture') != 'amd64':
            raise ValueError(f'Wrong image platform for {services}: {reference}; '
                             f'found {info.get("Os")}/{info.get("Architecture")}, expected linux/amd64.')
    config.setdefault('images', {}).update(selected)
    config.setdefault('image_inputs', {}).update({name: fingerprint(ref) for name, ref in selected.items()})
