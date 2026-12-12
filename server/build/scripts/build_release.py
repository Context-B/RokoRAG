"""Build and package release artifacts from the application and Native repositories.

Use main for the CLI, build_release for orchestration, or package to archive a
staged installer. Builds read source repositories, run build tools, may access
container registries, and write release archives and checksum files.
"""
import argparse
from contextlib import contextmanager, nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import tarfile
import time
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.deployment.release_artifacts import catalog, fingerprint, PLATFORM, verify_files, file_checksum
sys.path.insert(0, str(Path(__file__).resolve().parent))
from scripts.deployment import image_sources
from image_archive import validate_archive
from local_registry import start_registry
from docs_bundle import bundle as documentation_bundle, documentation_files


class BuildTimings:
    def __init__(self):
        self.started = time.monotonic()
        self.stages = []

    @contextmanager
    def stage(self, name):
        print(f'Build stage: {name}', file=sys.stderr, flush=True)
        started = time.monotonic()
        status = 'FAILED'
        try:
            yield
            status = 'done'
        finally:
            elapsed = time.monotonic() - started
            self.stages.append((name, elapsed, status))
            print(f'Build stage: {name} — {elapsed:.1f}s ({status})', file=sys.stderr, flush=True)

    def summary(self):
        print('\nBuild timing summary:', file=sys.stderr)
        for name, elapsed, status in self.stages:
            print(f'  {elapsed:8.1f}s  {name} ({status})', file=sys.stderr)
        print(f'  {time.monotonic() - self.started:8.1f}s  Total elapsed (including preparation and cleanup)',
              file=sys.stderr, flush=True)


def run(command, *, cwd=None, capture=False, env=None, input=None):
    try:
        result = subprocess.run([str(part) for part in command], cwd=cwd, env=env, check=True,
                                stdout=subprocess.PIPE if capture else None, text=True, input=input)
    except FileNotFoundError as error:
        raise ValueError(f'Could not start {command[0]!s} (working directory: {cwd or Path.cwd()}): {error}') from error
    return result.stdout.strip() if capture else None


def revision(repository, ref):
    return run(['git', 'rev-parse', '--verify', f'{ref}^{{commit}}'], cwd=repository, capture=True)


def checkout(repository, commit, destination):
    prefix = run(['git', 'rev-parse', '--show-prefix'], cwd=repository, capture=True)
    repository_root = run(['git', 'rev-parse', '--show-toplevel'], cwd=repository, capture=True)
    tree = f'{commit}:{prefix.rstrip("/")}' if prefix else commit
    # The tree already selects the component; a subdirectory cwd would apply
    # Git's implicit path prefix again and fail for monorepo components.
    data = subprocess.check_output(['git', 'archive', '--format=zip', tree], cwd=repository_root)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(destination)


def working_tree_snapshot(repository, destination):
    """Copy current Git-visible files, excluding ignored local state and outputs."""
    repository = Path(repository).resolve()
    names = subprocess.check_output(
        ['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=repository)
    hashes = {}
    for raw in sorted(set(names.split(b'\0')) - {b''}):
        relative = raw.decode('utf-8')
        path = repository / relative
        if not path.exists():  # Staged or unstaged deletion.
            continue
        if not path.resolve().is_relative_to(repository):
            raise ValueError(f'Source file points outside its repository: {relative}')
        if not path.is_file():
            raise ValueError(f'Unsupported source entry (possibly a submodule): {relative}')
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        hashes[relative] = hashlib.sha256(target.read_bytes()).hexdigest()
    return fingerprint(hashes)


def image_repository_prefix(value):
    """Require an explicit registry so typos cannot silently target Docker Hub."""
    message = ('Set imageRepositoryPrefix to registry[:port]/namespace, '
               'for example docker.io/my-org or registry.example.com:5000/rokorag.')
    if not isinstance(value, str) or '/' not in value:
        raise ValueError(message)
    host, *components = value.split('/')
    hostname, separator, port = host.partition(':')
    labels = hostname.split('.')
    if (not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?', label) for label in labels)
            or not ('.' in hostname or hostname == 'localhost' or separator)
            or (separator and (not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535))
            or not all(re.fullmatch(r'[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*', part) for part in components)
            or len(value) > 200):
        raise ValueError(message)
    return value


def configuration(path):
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding='utf-8'))
    native = Path(data['nativeRepository'])
    if native.is_absolute():
        raise ValueError('nativeRepository must be relative to build.json.')
    data['nativeRepository'] = (path.parent / native).resolve()
    command = data.get('dockerCommand', ['docker'])
    if not isinstance(command, list) or not command or not all(isinstance(item, str) and item for item in command):
        raise ValueError('dockerCommand must be a non-empty argument array.')
    data['dockerCommand'] = command
    if 'dockerHubNamespace' in data:
        raise ValueError('Replace dockerHubNamespace with imageRepositoryPrefix, e.g. docker.io/my-org.')
    if data.get('imageRepositoryPrefix') is not None:
        data['imageRepositoryPrefix'] = image_repository_prefix(data['imageRepositoryPrefix'])
    return data


class Docker:
    def __init__(self, command):
        self.command = command
        self._inspect_platform_supported = None

    def path(self, value):
        """Return a client-side path; never use this for daemon-side bind mounts."""
        value = str(Path(value).resolve())
        if os.name == 'nt' and Path(self.command[0]).name.lower() in {'wsl', 'wsl.exe'}:
            if self.command[-2:] != ['--exec', 'docker']:
                raise ValueError('WSL dockerCommand must end with --exec, docker.')
            return run(self.command[:-1] + ['wslpath', '-a', value], capture=True)
        return value

    def __call__(self, *args, capture=False, input=None):
        return run(self.command + list(args), capture=capture, input=input)

    def run(self, *args, input=None, stream=False):
        return self(*args, capture=not stream, input=input)

    def inspect(self, reference):
        return json.loads(self('image', 'inspect', reference, capture=True))[0]

    def inspect_platform(self, reference):
        if self._inspect_platform_supported is None:
            help_text = self('image', 'inspect', '--help', capture=True)
            self._inspect_platform_supported = bool(re.search(r'(?m)^\s+--platform\b', help_text))
        if not self._inspect_platform_supported:
            # Older clients inspect the locally selected image. verify_image still
            # checks its OS, architecture, configuration, and root filesystem.
            return self.inspect(reference)
        return json.loads(self('image', 'inspect', '--platform', PLATFORM, reference, capture=True))[0]


def verify_image(docker, reference, *, pull=False):
    def inspect():
        info = docker.inspect_platform(reference)
        return (info if info.get('Os') == 'linux' and info.get('Architecture') == 'amd64'
                and isinstance(info.get('Config'), dict)
                and isinstance(info.get('RootFS', {}).get('Layers'), list) else None)
    try:
        info = inspect()
    except subprocess.CalledProcessError:
        info = None
    if info is None and pull:
        print(f'Repairing incomplete local image from its pinned source: {reference}', flush=True)
        docker('pull', '--platform', PLATFORM, reference)
        info = inspect()
    if info is None:
        raise ValueError(f'Incomplete or wrong-platform local image: {reference}; expected readable linux/amd64 configuration and layers.')
    return info


def build_launcher(tree):
    source = tree / 'deployment/swarm/secret-entrypoint.go'
    destination = tree / 'deployment/swarm/bin/linux-amd64'
    destination.mkdir(parents=True, exist_ok=True)
    binary = destination / 'secret-entrypoint'
    run(['go', 'build', '-trimpath', '-buildvcs=false', '-ldflags=-s -w', '-o', binary, source],
        env={**os.environ, 'GOOS': 'linux', 'GOARCH': 'amd64', 'CGO_ENABLED': '0'})
    return binary


def build_desktop_extension(source, tree):
    assets = tree / 'console/desktop_assets'
    assets.mkdir(parents=True, exist_ok=True)
    version = (source / 'VERSION').read_text().strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('Desktop extension VERSION must be major.minor.patch.')
    (assets / 'version.txt').write_text(version)
    for arch in ('amd64', 'arm64'):
        output = assets / arch / 'rokorag-proxy.exe'
        output.parent.mkdir(parents=True, exist_ok=True)
        run(['go', 'build', '-trimpath', '-buildvcs=false', '-ldflags=-s -w', '-o', output, './cmd/proxy'],
            cwd=source, env={**os.environ, 'GOOS': 'windows', 'GOARCH': arch, 'CGO_ENABLED': '0'})


def test_launcher(tree, docker, recipes, *, output_directory=None):
    """Run the Linux secret launcher tests before publishing release images.

    GIVEN a checkout, a Docker command wrapper, and the release recipe mapping.
    WHEN the Go tests are cross-compiled and run in the pinned Linux image.
    THEN any failing test raises CalledProcessError and the container is removed.

    The optional output directory receives the test binary. The function
    returns None after a successful container exit.
    """
    # Compile Linux tests on Windows, then execute against a pinned Linux image.
    output = Path(output_directory) if output_directory is not None else tree.parent / 'launcher-tests'
    output.mkdir()
    run(['go', 'test', '-c', '-o', output / 'launcher.test',
         tree / 'deployment/swarm/secret-entrypoint.go',
         tree / 'deployment/swarm/secret-entrypoint_test.go'],
        env={**os.environ, 'GOOS': 'linux', 'GOARCH': 'amd64', 'CGO_ENABLED': '0'})
    image = image_sources.upstream(recipes['rabbitmq']['default']['upstream'], image_sources.overrides())
    # Bind mounts refer to the daemon's filesystem, which may be in WSL or remote.
    # Copy through the client instead, and set Linux permissions after copying.
    container = docker('create', '--platform', PLATFORM, '--entrypoint', '/bin/sh',
                       image, '-c', 'chmod 755 /tmp/launcher.test && exec /tmp/launcher.test -test.v',
                       capture=True)
    try:
        docker('cp', docker.path(output / 'launcher.test'), f'{container}:/tmp/launcher.test')
        docker('start', '--attach', container)
        # An attached start does not propagate the container's exit status.
        exit_code = int(docker('inspect', '--format', '{{.State.ExitCode}}', container, capture=True))
        if exit_code:
            raise subprocess.CalledProcessError(exit_code, ['launcher.test', '-test.v'])
    finally:
        docker('rm', '--force', container)


def published_digest(docker, tag):
    """Return the registry digest acknowledged by this push, never a local index ID."""
    output = docker('push', tag, capture=True)
    matches = re.findall(r'\bdigest: (sha256:[0-9a-f]{64})\b', output)
    if len(set(matches)) != 1:
        raise ValueError(f'Cannot establish published digest for {tag}: expected a digest in the push receipt.')
    return tag.rsplit(':', 1)[0] + '@' + matches[0]



def registry_dockerfile(path, recipe_args, sources):
    """Return rendered build instructions and external base references for preflight.

    Image-valued global ARGs and literal external FROM instructions use the same
    source mapping. Local multi-stage aliases stay local to the Docker build.
    """
    lines, bases, stages, args = [], set(), set(), {}
    for line in path.read_text(encoding='utf-8').splitlines():
        match = re.fullmatch(r'ARG (\w+_IMAGE)=(\S+)', line)
        if match:
            name, default = match.groups()
            args[name] = image_sources.upstream(recipe_args.get(name, default), sources)
            line = f'ARG {name}={args[name]}'
        match = re.fullmatch(r'FROM (\S+)(?: AS (\S+))?', line, re.IGNORECASE)
        if match:
            token, alias = match.groups()
            if token not in stages and token != 'scratch':
                base = args.get(token.removeprefix('${').removesuffix('}'))
                if base is None:
                    if '$' in token:
                        raise ValueError(f'Unknown Dockerfile base image: {token}')
                    base = image_sources.upstream(token, sources)
                    line = 'FROM ' + base + (f' AS {alias}' if alias else '')
                bases.add(base)
            if alias:
                stages.add(alias)
        lines.append(line)
    return '\n'.join(lines) + '\n', bases


def preflight_sources(tree, docker, recipes, namespace, sources):
    """Check every build input and push a small probe before expensive compilation."""
    references = set()
    for variants in recipes.values():
        for recipe in variants.values():
            build = recipe['build']
            if build:
                path = tree / 'deployment' / build['context'] / build['dockerfile']
                _, bases = registry_dockerfile(path, build.get('args', {}), sources)
                references.update(bases)
            else:
                references.add(image_sources.upstream(recipe['upstream'], sources))
    for reference in sorted(references):
        try:
            docker('buildx', 'imagetools', 'inspect', reference, capture=True)
        except subprocess.CalledProcessError as error:
            raise ValueError(f'Registry preflight cannot read {reference}. Check the selected registry, TLS trust and Docker login.') from error
    probe = namespace + '/rokorag-registry-check:preflight'
    try:
        docker('build', '--platform', PLATFORM, '-t', probe, '-', input='FROM scratch\nLABEL org.rokorag.purpose=registry-preflight\n')
        docker('push', probe)
    except subprocess.CalledProcessError as error:
        raise ValueError(f'Cannot publish {probe}. Check ROKORAG_IMAGE_REPOSITORY and push permissions.') from error


def platform_reference(docker, reference):
    """Resolve a pinned index to its linux/amd64 manifest; reject ambiguous indexes."""
    repository, digest = reference.split('@')
    manifest = json.loads(docker('buildx', 'imagetools', 'inspect', '--raw', reference, capture=True))
    if 'manifests' in manifest:
        matches = [m['digest'] for m in manifest['manifests']
                   if m.get('platform', {}).get('os') == 'linux' and m['platform'].get('architecture') == 'amd64']
        if len(matches) != 1:
            raise ValueError(f'Expected one linux/amd64 manifest in {reference}')
        digest = matches[0]
    if not image_sources.DIGEST.fullmatch(digest):
        raise ValueError(f'Invalid registry digest for {reference}')
    return repository + '@' + digest


def build_images(tree, recipes, docker, namespace, version, launcher, *, bundle_images=False, bundle_own_images=False, canonical=None):
    images, cached = {}, {}
    bundled_sources = {}
    sources = image_sources.overrides()
    for name, variants in recipes.items():
        images[name] = {}
        for choice, recipe in variants.items():
            key = fingerprint(recipe)
            if key not in cached:
                tag = f'{namespace}/rokorag-{name}:{version}-{choice}'
                build = recipe['build']
                if build:
                    context = (tree / 'deployment' / build['context']).resolve()
                    command = ['build', '--platform', PLATFORM, '-t', tag, '-f', '-']
                    for argument, value in build.get('args', {}).items():
                        command += ['--build-arg', f'{argument}={image_sources.upstream(value, sources) if argument.endswith("_IMAGE") else value}']
                    instructions, _ = registry_dockerfile(context / build['dockerfile'], build.get('args', {}), sources)
                    docker(*command, docker.path(context), input=instructions)
                    base = tag
                else:
                    base = image_sources.upstream(recipe['upstream'], sources)
                    if not re.fullmatch(r'[^\s@]+@sha256:[a-f0-9]{64}', base):
                        raise ValueError(f'{name}: upstream release image must be digest pinned: {base}')
                    docker('pull', '--platform', PLATFORM, base)
                info = verify_image(docker, base, pull=not build)
                if recipe['secretAdapter']:
                    wrapper = tree.parent / 'wrappers' / key
                    wrapper.mkdir(parents=True)
                    shutil.copy2(launcher, wrapper / 'secret-entrypoint')
                    entrypoint = ['/usr/local/bin/rokorag-secret-entrypoint'] + (info['Config'].get('Entrypoint') or [])
                    (wrapper / 'Dockerfile').write_text(
                        f'FROM {base}\nCOPY --chmod=755 secret-entrypoint /usr/local/bin/rokorag-secret-entrypoint\n'
                        f'ENTRYPOINT {json.dumps(entrypoint)}\nCMD {json.dumps(info["Config"].get("Cmd") or [])}\n', encoding='utf-8')
                    tag += '-adapter'
                    docker('build', '--platform', PLATFORM, '-t', tag, docker.path(wrapper))
                if bundle_images or (bundle_own_images and (build or recipe['secretAdapter'])):
                    source = tag if build or recipe['secretAdapter'] else base
                    # Platform-filtered exports import the selected manifest, not
                    # its parent multi-platform index. Record that identity.
                    image_id = verify_image(docker, source, pull=not build and not recipe['secretAdapter'])['Id']
                    if not re.fullmatch(r'sha256:[a-f0-9]{64}', image_id):
                        raise ValueError(f'Invalid image ID for {tag}')
                    reference = source.split('@', 1)[0]
                    if ':' not in reference.rsplit('/', 1)[-1]:
                        reference += f':{version}'
                    if reference in bundled_sources and bundled_sources[reference] != image_id:
                        raise ValueError(f'Conflicting bundled images use the same tag: {reference}')
                    bundled_sources[reference] = image_id
                    if reference != source:
                        docker('tag', source, reference)
                    cached[key] = {'reference': reference, 'imageId': image_id, 'sourceReference': source}
                else:
                    owned = bool(build or recipe['secretAdapter'])
                    published = published_digest(docker, tag) if owned else base
                    digest = platform_reference(docker, published).split('@')[1]
                    if owned:
                        repository = (canonical or namespace) + '/' + tag.rsplit('/', 1)[1].split(':')[0]
                        group = 'rokorag'
                    else:
                        repository = image_sources.upstream(recipe['upstream'], {}).split('@')[0]
                        group = repository.split('/')[0]
                    cached[key] = {'reference': repository + '@' + digest, 'sourceGroup': group, 'platform': PLATFORM}
                if canonical and 'rokorag' not in sources and (build or recipe['secretAdapter']):
                    # Verify public visibility without using the publisher's Docker credentials.
                    with tempfile.TemporaryDirectory() as anonymous:
                        docker('--config', docker.path(anonymous), 'buildx', 'imagetools', 'inspect',
                               '--raw', cached[key]['reference'], capture=True)
                measured = docker.inspect(tag if build or recipe['secretAdapter'] else base).get('Size')
                if isinstance(measured, int) and measured > 0:
                    cached[key]['sizeBytes'] = measured
            images[name][choice] = {**cached[key], 'recipeHash': key}
    return images


def bundle_local_images(payload, images, docker, timings=None):
    stage = timings.stage if timings else lambda name: nullcontext()
    references = sorted({item['reference'] for variants in images.values()
                         for item in variants.values() if 'imageId' in item})
    if not references:
        raise ValueError('No release images to bundle.')
    archive = payload / 'images/local-images.tar'
    archive.parent.mkdir(parents=True, exist_ok=True)
    print(f'Exporting {len(references)} bundled release images; this may take several minutes.', flush=True)
    for reference in references:
        verify_image(docker, reference)
    try:
        with stage('Export Docker images'):
            docker('image', 'save', '--platform', PLATFORM, '--output', docker.path(archive), *references)
    except subprocess.CalledProcessError as error:
        sources = ', '.join(f'{name}/{choice}: {item.get("sourceReference", item["reference"])}'
                            for name, variants in images.items() for choice, item in variants.items())
        raise ValueError('Docker could not export complete linux/amd64 image content. '
                         'No release will be published. Check the Docker image store and the export error above. '
                         f'Release sources: {sources}') from error
    print('Verifying exported image configurations and layers (SHA-256); this reads the archive once...', flush=True)
    # The archive is authoritative for the identity installed by `docker load`.
    # Older inspectors can report the parent index even for a platform export.
    with stage('Verify Docker image archive'):
        validate_archive(archive, images, resolve_identities=True)
    gateway = images.get('native-gateway', {}).get('default')
    with stage('Checksum Docker image archive'):
        metadata = {'path': 'images/local-images.tar', 'sha256': file_checksum(archive), 'references': references}
    if gateway and gateway['reference'] in references:
        # The small bootstrap gateway must be testable without importing every image.
        bootstrap = payload / 'images/native-gateway.tar'
        with stage('Export and verify bootstrap gateway'):
            docker('image', 'save', '--platform', PLATFORM, '--output', docker.path(bootstrap), gateway['reference'])
            validate_archive(bootstrap, {'native-gateway': {'default': gateway}})
            metadata['gateway'] = {'path': 'images/native-gateway.tar', 'sha256': file_checksum(bootstrap)}
    return metadata


HISTOGRAM_ARCHIVE_SHA256 = '33997073eb6d82b7be4f27f9fc8ec9e28a395e0f20674d5d54bb2fa28a75488d'


def stage_monitoring_asset(destination):
    """Download the pinned amd64 ClickHouse initializer into the payload before generating its file manifest."""
    from urllib.request import urlopen
    # The shared ClickHouse initializer otherwise downloads this function at first startup.
    url = 'https://github.com/SigNoz/signoz/releases/download/histogram-quantile/v0.0.1/histogram-quantile_linux_amd64.tar.gz'
    with urlopen(url, timeout=60) as response:
        archive = response.read()
    if hashlib.sha256(archive).hexdigest() != HISTOGRAM_ARCHIVE_SHA256:
        raise ValueError('SigNoz histogram-quantile archive failed release verification.')
    (destination / 'deployment/signoz/histogram-quantile.tar.gz').write_bytes(archive)


def stage_payload(tree, native_output, destination):
    """Stage runtime files from the selected source tree, omitting Native binaries for server-only builds."""
    for name in ('scripts', 'deployment', 'shared', 'app', 'rokorag', 'console'):
        shutil.copytree(tree / name, destination / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'node_modules', 'Dockerfile*', '*.go'))
    for name in ('pyproject.toml', 'uv.lock', 'rokorag.local.toml'):
        shutil.copy2(tree / name, destination / name)
    if native_output is not None:
        shutil.copytree(native_output, destination / 'native/win-x64')
    (destination / 'scripts/build_release.py').unlink(missing_ok=True)
    (destination / '.release-bundle').write_text('1\n')
    # A commit-only release must generate its lifecycle scripts with that
    # revision's generator even if the developer has edited the working copy.
    runpy.run_path(str(tree / 'scripts/setup/lifecycle_launchers.py'))['write_launchers'](destination)
    (destination / 'setup.ps1').write_text(
        '''[CmdletBinding()]
param([string]$Layout, [string]$Role, [string]$Distribution = 'Ubuntu-24.04',
      [string]$NativeApp, [string]$PreviousConfig,
      [Alias('runtime-account')][string]$RuntimeAccount,
      [Alias('image-repository-prefix')][string]$ImageRepositoryPrefix,
      [switch]$PrerequisitesOnly, [string[]]$DeployArguments = @())
& (Join-Path $PSScriptRoot "scripts/setup/windows.ps1") @PSBoundParameters
exit $LASTEXITCODE
''', encoding='utf-8')
    (destination / 'setup.sh').write_text('''#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd)
exec bash "$root/scripts/setup/unix-common.sh" "$@"
''', encoding='utf-8', newline='\n')
    # Working-tree builds may include CRLF files despite Git attributes.
    # Normalize the staged payload before recording its file checksums.
    for script in destination.rglob('*.sh'):
        script.write_bytes(script.read_bytes().replace(b'\r\n', b'\n'))
        script.chmod(0o755)


def stage_documentation(work, payload, commit, *, working_tree=False, include_help=True):
    """Write the documentation bundle to docs/rokorag-docs.md in the Linux payload.

    Operators can read the bundle offline or attach it to a chat assistant.
    The Windows packager also receives the inputs for release-matched Help. The
    application snapshot holds only server/, so the repository's docs/ folder
    is snapshotted separately at the same revision, as the desktop extension
    source is. Returns the written path.
    """
    root = work / 'docs-source'
    root.mkdir(parents=True, exist_ok=True)
    if working_tree:
        working_tree_snapshot(ROOT.parent / 'docs', root / 'docs')
    else:
        checkout(ROOT.parent / 'docs', commit, root / 'docs')
    source = f'commit {commit[:12]}' + (' plus uncommitted changes' if working_tree else '')
    target = payload / 'docs/rokorag-docs.md'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(documentation_bundle(documentation_files(root), root, source=source),
                      encoding='utf-8', newline='\n')
    # Keep operator sources from the same snapshot as the assistant bundle.
    # The Windows packager assigns its numeric version after image publication.
    guide = root / 'docs/wslc/guide.md'
    if include_help and guide.exists():
        help_sources = payload / 'docs/help-source'
        for name in ['wslc/guide.md', *re.findall(r'^@include ([^ |\n\r]+)', guide.read_text(encoding='utf-8'), re.M)]:
            if name == '@installer':
                continue
            source = (root / 'docs' / name).resolve()
            if not source.is_relative_to((root / 'docs').resolve()):
                raise ValueError(f'Help include outside docs: {name}')
            dest = help_sources / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        # Keep relative illustration paths for excerpts from the same snapshot.
        for source in (root / 'docs').rglob('*'):
            if source.suffix.lower() in {'.jpg', '.png', '.webp'} and source.is_file():
                dest = help_sources / source.relative_to(root / 'docs')
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
    return target


def split_native_payload(payload, destination):
    """Move Windows runtime/setup files out before exporting Docker images."""
    destination.mkdir(parents=True)
    if (payload / 'native').exists():
        shutil.move(str(payload / 'native'), destination / 'native')
    for path in sorted(payload.rglob('*')):
        if path.is_file() and path.suffix.lower() in {'.ps1', '.cs'}:
            target = destination / path.relative_to(payload)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), target)
    shutil.copy2(payload / '.release-bundle', destination / '.release-bundle')


def package_tar(destination, output, version):
    """Stream the Linux payload without compression and hash it as it is written."""
    bundle = output / f'rokorag-docker-{version}-linux-amd64.tar'
    if bundle.exists():
        raise ValueError(f'Release already exists: {bundle}; choose a new version.')
    temporary = bundle.with_suffix('.tar.partial')
    digest = hashlib.sha256()
    class Writer:
        def __init__(self, target):
            self.target = target
            self.copied = 0
            self.reported = time.monotonic()

        def write(self, data):
            self.target.write(data)
            digest.update(data)
            self.copied += len(data)
            if time.monotonic() - self.reported >= 5:
                print(f'Archive: {self.copied / 2**30:.2f} GiB written...', flush=True)
                self.reported = time.monotonic()

    try:
        print(f'Creating {bundle.name} without compression...', flush=True)
        with temporary.open('wb') as target:
            with tarfile.open(fileobj=Writer(target), mode='w|', bufsize=8 * 1024 * 1024) as archive:
                archive.copybufsize = 8 * 1024 * 1024
                for path in sorted(destination.rglob('*')):
                    if path.is_file():
                        info = archive.gettarinfo(str(path), path.relative_to(destination).as_posix())
                        info.mode = 0o755 if path.suffix == '.sh' else 0o644
                        with path.open('rb') as source:
                            archive.addfile(info, source)
        temporary.replace(bundle)
    finally:
        temporary.unlink(missing_ok=True)
    bundle.with_suffix('.tar.sha256').write_text(digest.hexdigest() + '  ' + bundle.name + '\n')
    return bundle


def package(destination, output, version, manifest, *, bundle_name=None):
    """Hash the staged payload and write an archive and SHA-256 sidecar.

    A caller repackaging a ZIP can supply its output basename while preserving
    the version recorded in the manifest.
    """
    print('Calculating release file checksums...', flush=True)
    manifest['files'] = {path.relative_to(destination).as_posix(): file_checksum(path)
                         for path in sorted(destination.rglob('*'))
                         if path.is_file() and path != destination / 'release-manifest.json'}
    (destination / 'release-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    output.mkdir(parents=True, exist_ok=True)
    artifact = manifest.get('artifact')
    if artifact == 'docker':
        # File checksums were calculated immediately above; avoid rereading the
        # multi-GB image archive merely to compare it to the hash just computed.
        return package_tar(destination, output, version)
    verify_files(destination, manifest)
    suffix = {'native': 'win-x64', 'docker': 'linux-amd64'}.get(artifact)
    default_name = f'rokorag-{artifact}-{version}-{suffix}.zip' if suffix else f'rokorag-{version}.zip'
    bundle = output / (bundle_name or default_name)
    if bundle.exists():
        raise ValueError(f'Release already exists: {bundle}; choose a new version.')
    temporary = bundle.with_suffix('.zip.partial')
    try:
        print(f'Creating {bundle.name}...', flush=True)
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(destination.rglob('*')):
                if path.is_file():
                    relative = path.relative_to(destination).as_posix()
                    if relative == manifest.get('imageArchive', {}).get('path'):
                        size = path.stat().st_size
                        print(f'Storing {relative} without compression ({size / 2**30:.2f} GiB)...', flush=True)
                        entry = zipfile.ZipInfo.from_file(path, relative)
                        entry.compress_type = zipfile.ZIP_STORED
                        copied, reported = 0, time.monotonic()
                        with path.open('rb') as source, archive.open(entry, 'w', force_zip64=True) as target:
                            while chunk := source.read(8 * 1024 * 1024):
                                target.write(chunk)
                                copied += len(chunk)
                                if time.monotonic() - reported >= 5:
                                    print(f'Image archive: {copied / 2**30:.2f} / {size / 2**30:.2f} GiB copied '
                                          f'({copied * 100 / size:.0f}%).', flush=True)
                                    reported = time.monotonic()
                        print('Image archive stored.', flush=True)
                    else:
                        archive.write(path, relative)
        temporary.replace(bundle)
    finally:
        temporary.unlink(missing_ok=True)
    print('Calculating final ZIP checksum...', flush=True)
    bundle.with_suffix('.zip.sha256').write_text(file_checksum(bundle) + '  ' + bundle.name + '\n')
    return bundle


def source_versions(tree, native):
    application = tomllib.loads((tree / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
    versions = ET.parse(native / 'Directory.Build.props').getroot().findall('./PropertyGroup/Version')
    if len(versions) != 1:
        raise ValueError('Native source must declare one Version in Directory.Build.props.')
    native_version = versions[0].text
    for value in (application, native_version):
        if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', value):
            raise ValueError('Source versions must be explicit major.minor.patch versions, optionally with a prerelease suffix.')
    return {'application': application, 'native': native_version}


def clear_release_archives(output, *, native_only=False, server_only=False):
    """Clear obsolete archives for the requested outputs, preserving other deliverables and signed ZIPs."""
    # Only generated archives and their sidecars; never remove extracted installs.
    prefix = 'rokorag-*'
    if native_only:
        prefix = 'rokorag-native-*'
    elif server_only:
        prefix = 'rokorag-docker-*'
    for pattern in (prefix + '.zip', prefix + '.zip.sha256', prefix + '.zip.partial',
                    prefix + '.tar', prefix + '.tar.sha256', prefix + '.tar.partial'):
        for path in output.glob(pattern):
            if path.name.lower().endswith(('-signed.zip', '-signed.zip.sha256')):
                continue
            if path.is_file() or path.is_symlink():
                print(f'Removing previous build artifact: {path.name}', file=sys.stderr)
                path.unlink()


def validate_migration_markers(tree):
    migrations = tree / 'deployment/sql/migrations'
    files = sorted(migrations.glob('*/*.sql'))
    if not files:
        raise ValueError('No SQL migrations found in the release source.')
    for path in files:
        markers = re.findall(r'^\s*--\s*migrate:(up|down)\b[^\r\n]*', path.read_text(encoding='utf-8'), re.MULTILINE)
        if markers != ['up', 'down']:
            raise ValueError(f'{path.relative_to(tree)}: expected one -- migrate:up followed by one -- migrate:down.')


def build_release(args):
    timings = BuildTimings() if args.publish and not args.plan else None
    try:
        return _build_release(args, timings)
    finally:
        if timings:
            timings.summary()


def _build_release(args, timings):
    stage = timings.stage if timings else lambda name: nullcontext()
    output_directory = getattr(args, 'output_directory', None) or ROOT / 'build/dist'
    native_only = getattr(args, 'native_only', False)
    server_only = getattr(args, 'server_only', False)
    prepare_release = getattr(args, 'prepare_release', False)
    if getattr(args, 'bundle_images', False) or getattr(args, 'bundle_own_images', False):
        raise ValueError('Bundled-image switches cannot be combined with registry delivery.')
    if args.publish and not args.plan:
        clear_release_archives(output_directory, native_only=native_only, server_only=server_only)
    config = configuration(args.config)
    if not native_only and config.get('bundleImages'):
        raise ValueError('Bundled-image releases have been retired. Configure registry image sources.')
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}', args.version):
        raise ValueError('Version must be a safe Docker tag/file name, at most 64 characters.')
    native_repo = config['nativeRepository']
    app_revision = revision(ROOT, args.app_revision)
    native_revision = revision(native_repo, args.native_revision or config.get('nativeRevision', 'HEAD'))
    # Keep Native on a short TEMP path: the Windows loader rejects long paths
    # to SQLite's test DLL even when Python and the filesystem accept them.
    with (tempfile.TemporaryDirectory(prefix='rokorag-release-', dir=getattr(args, 'work_directory', None)) as temporary,
          tempfile.TemporaryDirectory(prefix='rr-native-') as native_temporary):
        work = Path(temporary)
        tree, native = work / 'app', Path(native_temporary) / 'native-source'
        snapshots = None
        with stage('Snapshot application and Native sources'):
            if getattr(args, 'working_tree', False):
                print('Development build: using current files from both repositories, including uncommitted changes. '
                      'Git-ignored files are excluded. Use -committed for a commit-only build.', file=sys.stderr)
                snapshots = {'application': working_tree_snapshot(ROOT, tree),
                             'native': working_tree_snapshot(native_repo, native)}
            else:
                checkout(ROOT, app_revision, tree)
                checkout(native_repo, native_revision, native)
        if not native_only:
            validate_migration_markers(tree)
        recipes = {} if native_only else catalog(tree)
        versions = source_versions(tree, native)
        if args.plan:
            print(json.dumps({'version': args.version, 'applicationRevision': app_revision,
                              'nativeRevision': native_revision,
                              'sourceMode': 'working-tree' if snapshots else 'committed',
                              'sourceSnapshots': snapshots,
                              'imageRepositoryPrefix': config.get('imageRepositoryPrefix'),
                              'imageDelivery': 'registry-v1',
                              'imageSourceOverrides': image_sources.overrides(),
                              'releaseFiles': ([] if server_only else [f'rokorag-native-{args.version}-win-x64.zip']) +
                                              ([] if native_only else [f'rokorag-docker-{args.version}-linux-amd64.tar']),
                              'sourceVersions': versions,
                              'artifacts': recipes}, indent=2))
            return
        namespace = config.get('imageRepositoryPrefix')
        if not namespace and not prepare_release and not native_only:
            namespace = json.loads((ROOT / 'build/build.json').read_text(encoding='utf-8')).get('imageRepositoryPrefix')
        if not args.publish:
            raise ValueError('Use --plan to inspect, or --publish to build and push images and assemble the ZIP.')
        if not native_only:
            docker = Docker(config['dockerCommand'])
            docker('version')
            run(['go', 'version'])
        if not server_only:
            run(['dotnet', '--version'], cwd=native)
        if os.name != 'nt':
            raise ValueError('The coordinating build requires Windows for Native tests; Linux images can be built through WSL.')
        # Refuse an old application revision that cannot consume a release manifest.
        if not (tree / 'scripts/deployment/release_artifacts.py').is_file():
            raise ValueError('Commit the release deployment support before building that application revision.')
        if not native_only and not prepare_release:
            canonical = image_repository_prefix(namespace)
            sources = image_sources.overrides()
            if getattr(args, 'working_tree', False) and 'rokorag' not in sources:
                raise ValueError('Set ROKORAG_IMAGE_REPOSITORY to the writable development repository before building.')
            namespace = sources.get('rokorag', canonical)
            with stage('Check registry sources and push access'):
                preflight_sources(tree, docker, recipes, namespace, sources)
        native_output = None
        if not server_only:
            # Tests and publish compile from the same snapshot and share one binary identity.
            native_stamp = '-p:NativeBuildUtc=' + datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec='milliseconds')
            # Exported snapshots contain no .git directory for the SDK to query.
            native_properties = [native_stamp, '-p:NativeBuildKind=' + ('dev' if snapshots else 'build'),
                                 f'-p:SourceRevisionId={native_revision}']
            if snapshots:
                native_properties.append(f'-p:NativeSnapshotId={snapshots["native"]}')
            with stage('Native build and tests'):
                run(['dotnet', 'test', 'RokoRAG.WinAgent.slnx', '--configuration', 'Release', *native_properties], cwd=native)
            native_output = work / 'native-publish'
            with stage('Publish Native'):
                run(['dotnet', 'publish', 'src/RokoRAG.Agent.Host/RokoRAG.Agent.Host.csproj', '-c', 'Release',
                     '-r', 'win-x64', '--self-contained', 'false', '-p:PublishSingleFile=false',
                     '-p:PublishTrimmed=false', '-p:DebugType=None', *native_properties,
                     '-o', native_output], cwd=native)
            if any(not (native_output / name).is_file() for name in (
                    'RokoRAG.Agent.Host.exe', 'RokoRAG.Agent.Host.dll',
                    'RokoRAG.Agent.Host.deps.json', 'RokoRAG.Agent.Host.runtimeconfig.json')):
                raise ValueError('Native publish did not produce a complete framework-dependent application.')
        images = {}
        if not native_only:
            desktop = work / 'desktop-source'
            if getattr(args, 'working_tree', False):
                snapshots['desktop'] = working_tree_snapshot(ROOT.parent / 'clients/claude-desktop', desktop)
            else:
                checkout(ROOT.parent / 'clients/claude-desktop', app_revision, desktop)
            with stage('Build desktop extensions'):
                build_desktop_extension(desktop, tree)
            with stage('Build secret launcher'):
                launcher = build_launcher(tree)
            with stage('Test secret launcher'):
                test_launcher(tree, docker, recipes)
            with stage('Build, pull and publish Docker images'):
                images = build_images(tree, recipes, docker, namespace, args.version, launcher,
                                      bundle_own_images=prepare_release, canonical=None if prepare_release else canonical)
        if set(images) != set(recipes) or any(set(images[name]) != set(variants) for name, variants in recipes.items()):
            raise ValueError('Release image catalog is incomplete.')
        payload = work / 'payload'
        with stage('Stage installer payload'):
            stage_payload(tree, native_output, payload)
            if not native_only:
                stage_monitoring_asset(payload)
        with stage('Bundle documentation'):
            stage_documentation(work, payload, app_revision, working_tree=bool(snapshots),
                                include_help=not getattr(args, 'exclude_wslc_help_source', False))
        if not server_only:
            shutil.copy2(native / 'scripts/create-pairing-code.ps1', payload / 'scripts/create-pairing-code.ps1')
            shutil.copy2(native / 'scripts/deregister-application.ps1', payload / 'scripts/deregister-application.ps1')
        native_payload = work / 'native-payload'
        split_native_payload(payload, native_payload)
        manifest = {'schemaVersion': 1, 'version': args.version, 'platform': PLATFORM,
                    'sources': {'application': app_revision, 'native': native_revision},
                    'sourceVersions': versions,
                    'compatibility': {'nativeRelease': versions['native'], 'deploymentProtocol': 3},
                    'native': {'runtime': 'win-x64', 'selfContained': False,
                               'executable': 'native/win-x64/RokoRAG.Agent.Host.exe'},
                    'images': images, 'validation': {'nativeTests': 'not-run' if server_only else 'passed', 'launcherTests': 'not-run' if native_only else 'passed', 'gpuExecution': 'not-run'}}
        if not native_only and not prepare_release:
            manifest['imageDelivery'] = 'registry-v1'
        manifest['sourceMode'] = 'working-tree' if snapshots else 'committed'
        if snapshots:
            manifest['sourceSnapshots'] = snapshots
        native_manifest = {key: value for key, value in manifest.items()
                           if key not in {'imageArchive', 'developmentRegistry', 'images'}}
        native_manifest.update(artifact='native', images={})
        manifest['artifact'] = 'docker'
        if not server_only:
            with stage('Package and checksum Native ZIP'):
                print(package(native_payload, output_directory, args.version, native_manifest))
        if not native_only:
            with stage('Package and checksum Docker TAR'):
                print(package(payload, output_directory, args.version, manifest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    local = ROOT / 'build/build.local.json'
    parser.add_argument('--config', type=Path, default=local if local.exists() else ROOT / 'build/build.json')
    parser.add_argument('--version', default='dev-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S'))
    parser.add_argument('--output-directory', type=Path, help='Isolated destination for coordinated release artifacts.')
    parser.add_argument('--work-directory', type=Path, help='Staging directory for large release payloads; does not change test TEMP.')
    parser.add_argument('--app-revision', default='HEAD')
    parser.add_argument('--native-revision')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--server-only', action='store_true', help='Build the Docker TAR without compiling or packaging Native.')
    parser.add_argument('--exclude-wslc-help-source', action='store_true', help='Skip staging Windows operator guide sources.')
    selection.add_argument('--native-only', action='store_true', help='Build only the Windows Native ZIP; Docker and Go are not required.')
    parser.add_argument('--working-tree', action='store_true',
                        help='Build current Git-visible files from both repositories, including uncommitted changes.')
    parser.add_argument('--prepare-release', action='store_true',
                        help='Internal tagged publication: retain local images without bundling or pushing them.')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--plan', action='store_true')
    group.add_argument('--publish', action='store_true')
    group.add_argument('--registry-only', action='store_true', help='Start the standalone development registry.')
    try:
        args = parser.parse_args()
        if args.registry_only:
            config = configuration(args.config)
            if config.get('imageRepositoryPrefix'):
                print(f"Using configured registry {config['imageRepositoryPrefix']}.")
                return
            start_registry(Docker(config['dockerCommand']), config)
            return
        if args.prepare_release and (args.working_tree or args.native_only or args.server_only):
            raise ValueError('--prepare-release requires a complete committed-source build.')
        if args.working_tree and (args.app_revision != 'HEAD' or args.native_revision):
            raise ValueError('--working-tree cannot be combined with explicit source revisions.')
        build_release(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Release build failed: {error}\n')


if __name__ == '__main__':
    main()
