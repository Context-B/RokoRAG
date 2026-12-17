"""Manage tagged releases through publish, remove and the command-line interface.

Operations use temporary local builds, Docker, GHCR and GitHub's release and
Git APIs. The shared release journal must not expose a builder's profile path.
"""
import argparse
import base64
from contextlib import contextmanager, nullcontext
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import quote
from uuid import uuid4
import zipfile

from build_release import catalog, file_checksum, fingerprint, package, verify_files
from registry_preflight import credentials, check_push
from release_notes import MARKER as NOTES_MARKER, release_notes

ASSET = 'release-artifacts.json'
STATE = 'rokorag-release-management'
LOCK = 'rokorag-release-lock'
DIGEST = re.compile(r'sha256:[a-f0-9]{64}')
TOOL_HELP = {
    'gh': 'Install GitHub CLI: winget install --id GitHub.cli --exact\n'
          'Then reopen PowerShell and run: gh auth login',
    'git': 'Install Git for Windows and reopen PowerShell.',
    'docker': 'Install Docker CLI and configure a Linux Docker engine.',
    'uv': 'Install uv: winget install --id astral-sh.uv --exact\nThen reopen PowerShell.',
    'go': 'Install the Go SDK required by the tagged build and reopen PowerShell.',
    'dotnet': 'Install the .NET SDK required by Native\'s global.json and reopen PowerShell.',
}


def missing_tool(executable):
    hint = TOOL_HELP.get(str(executable), 'Install the executable or correct its path.')
    return f"Required executable '{executable}' was not found on PATH.\n{hint}"


def check_prerequisites(action, preview=False, resume=False):
    required = ['gh']
    if action == 'publish' and not preview:
        required += ['docker'] if resume else ['git', 'docker', 'uv', 'go', 'dotnet']
    elif action in {'remove', 'preflight'} and not preview:
        required += ['docker']
    missing = [missing_tool(tool) for tool in required if shutil.which(tool) is None]
    if missing:
        raise RuntimeError('\n\n'.join(missing))


def launch(command, **kwargs):
    cwd = kwargs.get('cwd')
    if cwd is not None and not Path(cwd).is_dir():
        raise RuntimeError(f"Cannot launch '{command[0]}': working directory does not exist: {cwd}")
    try:
        return subprocess.run(command, **kwargs)
    except FileNotFoundError as error:
        raise RuntimeError(missing_tool(command[0])) from error
    except OSError as error:
        raise RuntimeError(f"Could not launch executable '{command[0]}': {error}") from error


def run(*args, data=None, env=None, cwd=None):
    result = launch(list(map(str, args)), input=data, capture_output=True, text=True, env=env, cwd=cwd)
    if result.returncode:
        raise RuntimeError(f'{args[0]} failed: {result.stderr.strip()}')
    return result.stdout


class GitHub:
    def __init__(self, repository):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
            raise ValueError('Expected owner/repository.')
        self.repository = repository
        self.base = f'repos/{repository}'

    def api(self, endpoint, method='GET', body=None):
        args = ['gh', 'api', endpoint, '--method', method]
        if body is not None:
            args += ['--input', '-']
        try:
            value = run(*args, data=json.dumps(body) if body is not None else None)
        except RuntimeError as error:
            raise RuntimeError(f'GitHub API {method} {endpoint}: {error}') from error
        return json.loads(value) if value.strip() else None

    def pages(self, endpoint):
        pages = json.loads(run('gh', 'api', endpoint, '--paginate', '--slurp'))
        return [item for page in pages for item in page]

    def releases(self):
        return self.pages(self.base + '/releases?per_page=100')

    def asset(self, release):
        assets = [a for a in release['assets'] if a['name'] == ASSET]
        if len(assets) != 1:
            raise ValueError(f"Release {release['tag_name']} has no unique dependency manifest; cleanup is blocked.")
        result = run('gh', 'api', self.base + f"/releases/assets/{assets[0]['id']}",
                     '-H', 'Accept: application/octet-stream')
        return validate_manifest(json.loads(result), self.repository, release['tag_name'])

    def upload(self, tag, path):
        run('gh', 'release', 'upload', tag, path, '--repo', self.repository, '--clobber')

    def check_tag(self, tag, commit):
        refs = self.api(self.base + '/git/matching-refs/tags/' + quote(tag, safe=''))
        ref = next((r for r in refs if r['ref'] == 'refs/tags/' + tag), None)
        if ref:
            obj = ref['object']
            while obj['type'] == 'tag':
                obj = self.api(self.base + '/git/tags/' + obj['sha'])['object']
            if obj['type'] != 'commit' or obj['sha'] != commit:
                raise ValueError('Existing Git tag points to a different source commit.')
        else:
            self.api(self.base + '/commits/' + commit)  # Ensure the source is available remotely.

    def state(self):
        refs = self.api(self.base + '/git/matching-refs/heads/' + STATE)
        if not any(r['ref'] == 'refs/heads/' + STATE for r in refs):
            return {}
        tree = self.api(self.base + '/git/trees/' + STATE + '?recursive=1')
        if tree.get('truncated'):
            raise ValueError('Management journal listing was truncated; cleanup is blocked.')
        entries = tree['tree']
        result = {}
        for entry in entries:
            if not entry['path'].startswith('release-operations/') or entry['type'] != 'blob':
                continue
            value = self.api(self.base + '/contents/' + entry['path'] + '?ref=' + STATE)
            result[entry['path'].split('/')[-1]] = json.loads(base64.b64decode(value['content']))
        return result

    def save(self, tag, value):
        refs = self.api(self.base + '/git/matching-refs/heads/' + STATE)
        if not any(r['ref'] == 'refs/heads/' + STATE for r in refs):
            repo = self.api(self.base)
            head = self.api(self.base + '/git/ref/heads/' + repo['default_branch'])['object']['sha']
            self.api(self.base + '/git/refs', 'POST', {'ref': 'refs/heads/' + STATE, 'sha': head})
        name = hashlib.sha256(tag.encode()).hexdigest() + '.json'
        endpoint = self.base + '/contents/release-operations/' + name
        previous = self.state().get(name)
        body = {'message': f'Release operation: {tag}', 'branch': STATE,
                'content': base64.b64encode(json.dumps(value, indent=2).encode()).decode()}
        if previous is not None:
            body['sha'] = self.api(endpoint + '?ref=' + STATE)['sha']
        self.api(endpoint, 'PUT', body)

    @contextmanager
    def lock(self):
        repo = self.api(self.base)
        head = self.api(self.base + '/git/ref/heads/' + repo['default_branch'])['object']['sha']
        tree = self.api(self.base + '/git/commits/' + head)['tree']['sha']
        commit = self.api(self.base + '/git/commits', 'POST',
                          {'message': 'Release lock ' + uuid4().hex, 'tree': tree, 'parents': [head]})
        try:
            self.api(self.base + '/git/refs', 'POST', {'ref': 'refs/heads/' + LOCK, 'sha': commit['sha']})
        except RuntimeError as error:
            raise RuntimeError('Cannot acquire release lock. Check permissions or an existing operation; '
                               'never remove a lock while Publish/Remove is running.') from error
        try:
            yield
        finally:
            current = self.api(self.base + '/git/ref/heads/' + LOCK)
            if current['object']['sha'] == commit['sha']:
                self.api(self.base + '/git/refs/heads/' + LOCK, 'DELETE')


def validate_manifest(value, repository, tag, incomplete=False):
    if (value.get('schemaVersion') != 1 or value.get('repository') != repository
            or value.get('tag') != tag or not isinstance(value.get('images'), list)
            or not isinstance(value.get('assets'), list)
            or (not value['assets'] and not (incomplete and value.get('incomplete')))):
        raise ValueError(f'Invalid dependency manifest for {tag}; cleanup is blocked.')
    for image in value['images']:
        if (not isinstance(image.get('managed'), bool) or not isinstance(image.get('repository'), str)
                or not DIGEST.fullmatch(image.get('digest', ''))):
            raise ValueError(f'Invalid image dependency in {tag}.')
        if image['managed'] and not image['repository'].startswith('ghcr.io/' + repository.split('/')[0].lower() + '/rokorag-'):
            raise ValueError('Managed image is outside the RokoRAG GHCR namespace.')
    for asset in value['assets']:
        if (Path(asset.get('name', '')).name != asset.get('name') or not asset.get('name')
                or not re.fullmatch('[a-f0-9]{64}', asset.get('sha256', ''))):
            raise ValueError('Invalid release asset checksum or name.')
    return value


def identity(image):
    return image['repository'], image['digest']


def exclusive_images(target, retained):
    used = {identity(i) for m in retained for i in m['images']}
    return {identity(i): i for i in target['images'] if i['managed'] and identity(i) not in used}


def extract(archive, destination):
    """Reject links and paths outside the payload, even in locally supplied builds."""
    with (zipfile.ZipFile(archive) if archive.suffix == '.zip' else tarfile.open(archive)) as source:
        members = source.infolist() if archive.suffix == '.zip' else source.getmembers()
        for member in members:
            name = member.filename if archive.suffix == '.zip' else member.name
            if '\\' in name or not (destination / name).resolve().is_relative_to(destination.resolve()):
                raise ValueError('Unsafe installer archive path.')
            if archive.suffix == '.tar' and not (member.isfile() or member.isdir()):
                raise ValueError('Installer archive must not contain links or special files.')
            if archive.suffix == '.zip' and (member.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('Installer archive must not contain links.')
        if archive.suffix == '.zip':
            source.extractall(destination)
        else:
            source.extractall(destination, filter='data')


def prepared(directory, work):
    payloads = {}
    for pattern, kind in [('rokorag-native-*.zip', 'native'), ('rokorag-docker-*.tar', 'docker')]:
        candidates = list(directory.glob(pattern))
        if len(candidates) != 1:
            raise ValueError(f'Prepared build must contain exactly one {pattern}.')
        archive = candidates[0]
        checksum = archive.with_suffix(archive.suffix + '.sha256').read_text().split()[0]
        if file_checksum(archive) != checksum:
            raise ValueError(f'Installer checksum mismatch: {archive.name}')
        path = work / kind
        path.mkdir()
        extract(archive, path)
        manifest = json.loads((path / 'release-manifest.json').read_text())
        verify_files(path, manifest)
        if manifest.get('artifact') != kind or manifest.get('schemaVersion') != 1:
            raise ValueError('Unsupported prepared installer manifest.')
        payloads[kind] = (path, manifest, checksum)
    for key in ('version', 'sources', 'sourceVersions', 'sourceMode', 'sourceSnapshots', 'compatibility'):
        if payloads['native'][1].get(key) != payloads['docker'][1].get(key):
            raise ValueError(f'Native and Docker builds disagree on {key}.')
    return payloads


def image_info(reference):
    return json.loads(run('docker', 'image', 'inspect', reference))[0]


def public_manifest(reference):
    # A temporary empty Docker configuration ensures that customer access is anonymous.
    with tempfile.TemporaryDirectory() as config:
        try:
            # The legacy manifest command can reject valid OCI indexes. Buildx
            # returns the original manifest bytes, which we independently hash.
            result = launch(['docker', '--config', config, 'buildx', 'imagetools', 'inspect', '--raw', reference],
                            capture_output=True, timeout=90)
            if result.returncode:
                raise RuntimeError('Docker Buildx manifest inspection failed: '
                                   + result.stderr.decode('utf-8', errors='replace').strip())
            if '@' in reference:
                expected = reference.rsplit('@', 1)[1]
                actual = 'sha256:' + hashlib.sha256(result.stdout).hexdigest()
                if not DIGEST.fullmatch(expected) or expected != actual:
                    raise RuntimeError(f'Manifest digest mismatch: expected {expected}, received {actual}.')
            return json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f'Anonymous image inspection timed out after 90 seconds for {reference}.') from None
        except RuntimeError as error:
            raise RuntimeError(f'Anonymous image access failed for {reference}. '
                               f'Check registry access, image integrity and Docker Buildx availability. {error}') from error


def managed_package(service, recipe):
    # The Bifrost migration kept the litellm network/service alias for clients.
    # Name the published package for the implementation in the tagged recipe.
    build = recipe.get('build')
    if (service == 'litellm' and isinstance(build, dict)
            and build.get('dockerfile', '').replace('\\', '/') == 'deployment/Dockerfile.bifrost'):
        return 'rokorag-bifrost'
    return 'rokorag-' + service


def preflight(github, remote, private=False):
    print('Checking GitHub access, package visibility and Docker upload permissions before building...', flush=True)
    repo = github.api(github.base)
    if not repo.get('permissions', {}).get('push'):
        raise RuntimeError(f'GitHub account does not have push access to {github.repository}.')
    # Read the catalog from the exact tagged source, not the current working tree.
    with tempfile.TemporaryDirectory(prefix='rokorag-preflight-') as directory:
        root = Path(directory)
        for name in ('stack.template.json', 'development.json'):
            relative = 'deployment/swarm/' + name
            value = github.api(github.base + '/contents/server/' + relative + '?ref=' + remote['commit'])
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(base64.b64decode(value['content']))
        recipes = catalog(root)
    owner = github.repository.split('/')[0].lower()
    managed = {managed_package(service, r) for service, variants in recipes.items()
               for r in variants.values() if r['build'] or r['secretAdapter']}
    scope = 'orgs' if repo['owner']['type'] == 'Organization' else 'users'
    packages = github.pages(f'{scope}/{owner}/packages?package_type=container&per_page=100')
    private_packages = sorted(p['name'] for p in packages if p['name'] in managed and p.get('visibility') != 'public')
    if private_packages and not private:
        raise RuntimeError('Release packages must be public for anonymous installation: '
                           + ', '.join(f'ghcr.io/{owner}/{name}' for name in private_packages)
                           + '. In GitHub, open each package > Package settings > Change visibility > Public. '
                           'This is a visibility problem, not a PAT scope problem. No build was started.')
    authorization = credentials(interactive=private)
    for name in sorted(managed):
        print(f'Testing upload permissions: ghcr.io/{owner}/{name}...', flush=True)
        check_push(owner + '/' + name, authorization)
        print(f'Upload permission verified: ghcr.io/{owner}/{name}', flush=True)
    upstream = {r['upstream'] for variants in recipes.values() for r in variants.values()
                if not (r['build'] or r['secretAdapter'])}
    for reference in sorted(upstream):
        public_manifest(reference)
    new = managed - {p['name'] for p in packages}
    if new and not private:
        print('New packages may initially be private after their first push; make them public before retrying: '
              + ', '.join(sorted(new)), flush=True)
    print('Preflight passed. ' + ('Managed images will be checked using Docker credentials; release stays a draft.'
          if private else 'Final publication and anonymous image access will also be checked after upload.'), flush=True)


def push_image(target):
    retried_registry_denial = False
    for attempt in range(1, 5):
        print(f'Uploading {target} (attempt {attempt}/4)...', flush=True)
        try:
            run('docker', 'push', target)
            return
        except RuntimeError as error:
            message = str(error).lower()
            transient = any(value in message for value in (
                'timeout', 'timed out', 'connection reset', 'unexpected eof',
                'tls handshake timeout', '502 bad gateway', '503 service unavailable', '504 gateway timeout'))
            denied = any(value in message for value in ('denied', 'unauthorized', 'forbidden'))
            # GHCR has returned this bare denial transiently even when an
            # identical push immediately succeeds with unchanged credentials.
            bare_denial = ' '.join(message.split()) in {
                'docker failed: error from registry: denied denied',
                'docker failed: error from registry: denied'}
            retry_denial = bare_denial and not retried_registry_denial
            if attempt == 4 or (not retry_denial and (denied or not transient)):
                raise RuntimeError(f'Image upload failed for {target}: {error}') from error
            delay = 2 ** attempt
            if retry_denial:
                retried_registry_denial = True
                print(f'GHCR returned an unspecified denial; retrying this image once in {delay} seconds.', flush=True)
            else:
                print(f'Registry connection interrupted; retrying this image in {delay} seconds.', flush=True)
            time.sleep(delay)


def single_platform_index(index):
    entries = index.get('manifests', [])
    runtime = [entry for entry in entries if entry.get('platform') == {'os': 'linux', 'architecture': 'amd64'}]
    if len(runtime) != 1 or not DIGEST.fullmatch(runtime[0].get('digest', '')):
        raise ValueError('Expected exactly one linux/amd64 image in the published index.')
    for entry in entries:
        if entry is runtime[0]:
            continue
        annotations = entry.get('annotations', {})
        if (entry.get('platform') != {'os': 'unknown', 'architecture': 'unknown'}
                or annotations.get('vnd.docker.reference.type') != 'attestation-manifest'
                or annotations.get('vnd.docker.reference.digest') != runtime[0]['digest']
                or not DIGEST.fullmatch(entry.get('digest', ''))):
            raise ValueError('Published index contains an additional platform or unrelated artifact.')
    return runtime[0]


def uploaded_digest(target, info, details):
    if isinstance(details, list):
        try:
            result = launch(['docker', 'buildx', 'imagetools', 'inspect', '--raw', target],
                            capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f'Uploaded index inspection timed out for {target}; retry with -resume.') from None
        if result.returncode:
            raise RuntimeError(f'Uploaded index inspection failed for {target}: '
                               + result.stderr.decode('utf-8', errors='replace').strip())
        digest = 'sha256:' + hashlib.sha256(result.stdout).hexdigest()
        local = info.get('Descriptor', {})
        if (local.get('mediaType') not in {'application/vnd.oci.image.index.v1+json',
                                         'application/vnd.docker.distribution.manifest.list.v2+json'}
                or digest != local.get('digest') or digest != info['Id']):
            raise ValueError('Published image index differs from the tested image.')
        index = json.loads(result.stdout)
        if index.get('subject') or index.get('artifactType'):
            raise ValueError('Published index is an unexpected artifact.')
        single_platform_index(index)
        return digest
    if not isinstance(details, dict) or 'Descriptor' not in details:
        raise ValueError('Expected an image manifest or a single-platform index with attestations.')
    image_manifest = details.get('SchemaV2Manifest') or details.get('OCIManifest') or {}
    if image_manifest.get('subject') or image_manifest.get('artifactType'):
        raise ValueError('Published image is an unexpected artifact.')
    digest = details['Descriptor']['digest']
    local = info.get('Descriptor', {})
    # Classic Docker stores use the config digest as Id; containerd stores can
    # use a manifest/index digest instead. Compare the corresponding identity.
    if local.get('digest') == info['Id']:
        matches = digest == info['Id']
    else:
        matches = image_manifest.get('config', {}).get('digest') == info['Id']
    if not matches:
        raise ValueError('Published image differs from the tested image.')
    return digest


def promote(payload, manifest, owner, preview=False, prepare_only=False, progress=None, private=False):
    recipes = catalog(payload)
    if set(manifest['images']) != set(recipes) or any(
            set(manifest['images'][name]) != set(variants) for name, variants in recipes.items()):
        raise ValueError('Prepared image catalog is incomplete.')
    result = []
    loaded = False
    for service, variants in manifest['images'].items():
        for variant, item in variants.items():
            recipe = recipes[service][variant]
            if item.get('recipeHash') != fingerprint(recipe):
                raise ValueError(f'Prepared image recipe mismatch: {service}/{variant}')
            managed = bool(recipe['build'] or recipe['secretAdapter'])
            if not managed:
                reference = recipe['upstream']
                if not preview and not prepare_only:
                    public_manifest(reference)
            else:
                reference = item['reference']
                try:
                    info = image_info(reference)
                except RuntimeError:
                    if preview:
                        raise ValueError(f'Image unavailable locally: {reference}. Load the prepared image archive first.')
                    if manifest.get('imageArchive') and not loaded:
                        run('docker', 'load', '--input', payload / manifest['imageArchive']['path'])
                        loaded = True
                    else:
                        run('docker', 'pull', '--platform', 'linux/amd64', reference)
                    info = image_info(reference)
                if info.get('Os') != 'linux' or info.get('Architecture') != 'amd64':
                    raise ValueError('Prepared images must be linux/amd64.')
                if item.get('imageId') and info['Id'] != item['imageId']:
                    raise ValueError(f'Local image does not match the tested build: {reference}')
                if not item.get('imageId') and '@sha256:' not in reference:
                    raise ValueError('Prepared registry image is not digest pinned.')
                target = f'ghcr.io/{owner}/{managed_package(service, recipe)}:content-{info["Id"].split(":")[1]}'
                if preview or prepare_only:
                    print(f'Promote {reference} -> {target}')
                    continue
                run('docker', 'tag', info['Id'], target)
                push_image(target)
                try:
                    details = json.loads(run('docker', 'manifest', 'inspect', '--verbose', target))
                except RuntimeError as error:
                    raise RuntimeError(f'Uploaded image inspection failed for {target}: {error}') from error
                publication_digest = uploaded_digest(target, info, details)
                reference = target.split(':')[0] + '@' + publication_digest
            from scripts.deployment.image_sources import upstream
            reference = upstream(reference, {})
            if not preview and not prepare_only and (not managed or isinstance(details, list)):
                raw = json.loads(run('docker', 'buildx', 'imagetools', 'inspect', '--raw', reference))
                if 'manifests' in raw:
                    matches = [m['digest'] for m in raw['manifests'] if m.get('platform', {}).get('os') == 'linux'
                               and m['platform'].get('architecture') == 'amd64']
                    if len(matches) != 1 or not DIGEST.fullmatch(matches[0]):
                        raise ValueError(f'Expected one linux/amd64 manifest for {reference}')
                    reference = reference.split('@')[0] + '@' + matches[0]
            item.update(sourceGroup='rokorag' if managed else reference.split('/')[0], platform='linux/amd64')
            repository, digest = reference.split('@', 1)
            # Strip any descriptive tag from the repository part.
            repository = repository.rsplit(':', 1)[0] if ':' in repository.rsplit('/', 1)[-1] else repository
            item['reference'] = repository + '@' + digest
            result.append({'service': service, 'variant': variant, 'platform': 'linux/amd64',
                           'repository': repository, 'digest': publication_digest if managed else digest, 'managed': managed,
                           **({'tag': target.split(':')[1]} if managed else {})})
            if progress:
                progress(copy.deepcopy(result))
            if managed and not private:
                public_manifest(reference)
    return result


def resolve_tag(repository, tag):
    github = GitHub(repository)
    try:
        ref = github.api(github.base + '/git/ref/tags/' + quote(tag, safe=''))
    except RuntimeError as error:
        if 'HTTP 404' not in str(error):
            raise
        try:
            github.api(github.base)
        except RuntimeError as access_error:
            raise RuntimeError(
                f'Cannot access repository {repository} while resolving tag {tag}. '
                f'Check the repository name and gh authentication/permissions. {access_error}'
            ) from error
        raise RuntimeError(
            f'Remote tag {tag!r} was not found in {repository}. '
            'Publish requires the source tag to be pushed to the remote repository. '
            'In this repository, tag the intended committed release source, then run '
            f'git push origin refs/tags/{tag}. Publish does not create source tags.'
        ) from error
    obj = ref['object']
    tag_object = obj['sha']
    seen = set()
    while obj['type'] == 'tag':
        if obj['sha'] in seen:
            raise ValueError('Cyclic annotated tag.')
        seen.add(obj['sha'])
        obj = github.api(github.base + '/git/tags/' + obj['sha'])['object']
    if obj['type'] != 'commit':
        raise ValueError(f'{repository}: release tag must resolve to a commit.')
    return {'repository': repository, 'object': tag_object, 'commit': obj['sha']}


def fetch_checkout(remote, tag, path):
    run('git', 'init', path)
    run('git', 'remote', 'add', 'origin', f'https://github.com/{remote["repository"]}.git', cwd=path)
    run('git', '-c', 'credential.helper=', '-c', 'credential.helper=!gh auth git-credential',
        'fetch', '--no-tags', 'origin', f'refs/tags/{tag}:refs/tags/{tag}', cwd=path)
    fetched_object = run('git', 'rev-parse', 'refs/tags/' + tag, cwd=path).strip()
    fetched_commit = run('git', 'rev-parse', f'refs/tags/{tag}^{{commit}}', cwd=path).strip()
    if fetched_object != remote['object'] or fetched_commit != remote['commit']:
        raise ValueError('Remote tag changed while fetching; nothing will be published.')
    run('git', 'checkout', '--detach', remote['commit'], cwd=path)


def build_tagged(workspace, args, config):
    application = workspace / 'application'
    fetch_checkout(args.remote_tags['application'], args.tag, application)
    if args.remote_tags['native'] == args.remote_tags['application']:
        native = application / 'win-native'
    else:
        native = workspace / 'win-native'
        fetch_checkout(args.remote_tags['native'], args.tag, native)
    if not native.is_dir():
        raise ValueError('The release tag does not contain the win-native source directory.')
    server = application / 'server'
    builder = server / 'build/scripts/build_release.py'
    if not builder.is_file() or '--prepare-release' not in builder.read_text(encoding='utf-8'):
        raise ValueError('This tag predates isolated release publication. Tag a commit containing the updated build tooling.')
    # Only machine configuration is imported. Sources, outputs and image destination
    # cannot be selected by an uncommitted local build configuration.
    command = config.get('dockerCommand', ['docker'])
    if command != ['docker']:
        raise ValueError('Tagged publication uses the active Docker context; dockerCommand must be ["docker"].')
    build_config = {'nativeRepository': os.path.relpath(native, builder.parents[1]).replace('\\', '/'),
                    'nativeRevision': args.sources['native'], 'imageRepositoryPrefix': 'localhost/rokorag-release',
                    'bundleImages': False, 'dockerCommand': command}
    path = server / 'build/publish-machine.json'
    path.write_text(json.dumps(build_config), encoding='utf-8')
    command = ['uv', 'run', '--frozen', '--extra', 'test', '--project', str(server), 'python', str(builder),
               '--config', str(path), '--version', args.tag, '--app-revision', args.sources['application'],
               '--native-revision', args.sources['native'], '--prepare-release', '--publish']
    print(f'Building {args.tag} in {workspace}', flush=True)
    # Stream build progress; never hide a lengthy build behind captured output.
    result = launch(command, cwd=server, check=False)
    if result.returncode:
        raise RuntimeError(f'Tagged build failed (exit {result.returncode}).')
    return server / 'build/dist'


def resume_workspace(previous, args):
    """Resolve a journal entry to a retained build under the local temporary root.

    Older journals contain absolute paths. New entries contain a single folder
    name so public release records do not reveal the builder's Windows account.
    """
    if (not previous or previous.get('operation') != 'publish'
            or previous.get('remoteTags') != args.remote_tags
            or previous.get('sources') != args.sources
            or set(previous.get('preparedChecksums', {})) != {'native', 'docker'}):
        raise ValueError('No matching completed build is recorded for resume. Run Publish without -resume.')
    root = Path(tempfile.gettempdir()).resolve()
    recorded = Path(previous.get('workspace') or '')
    workspace = (root / recorded).resolve()
    if ((not recorded.is_absolute() and recorded.parts != (recorded.name,))
            or workspace.parent != root
            or not workspace.name.startswith('rokorag-tagged-release-')
            or not (workspace / 'application/server/build/dist').is_dir()):
        raise ValueError('Recorded release workspace is missing or outside the temporary release directory. '
                         'Run Publish without -resume.')
    return workspace


def cleanup_workspace(workspace):
    workspace = Path(workspace).resolve()
    if workspace.parent != Path(tempfile.gettempdir()).resolve() or not workspace.name.startswith('rokorag-tagged-release-'):
        raise ValueError('Refusing to remove an unexpected temporary workspace path.')

    def retry_readonly(function, path, error):
        target = Path(path).resolve()
        if (not isinstance(error, PermissionError) or not target.is_relative_to(workspace)
                or function not in {os.unlink, os.remove, os.rmdir}):
            raise error
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        function(path)

    try:
        shutil.rmtree(workspace, onexc=retry_readonly)
    except OSError as error:
        print(f'Warning: release work completed, but temporary workspace cleanup could not finish: '
              f'{workspace}. {error}. No rebuild or upload retry is needed.', file=sys.stderr, flush=True)
        return False
    return True


def publish(args, github):
    config = json.loads(args.config.read_text(encoding='utf-8-sig')) if args.config else {}
    native_repository = config.get('nativeRemoteRepository', args.repository)
    application_tag = resolve_tag(args.repository, args.tag)
    args.remote_tags = {'application': application_tag,
                        'native': (application_tag.copy() if native_repository == args.repository
                                   else resolve_tag(native_repository, args.tag))}
    args.sources = {name: remote['commit'] for name, remote in args.remote_tags.items()}
    def verify_tags():
        for name, remote in args.remote_tags.items():
            if resolve_tag(remote['repository'], args.tag) != remote:
                raise ValueError(f'{name} tag moved during publication; draft remains unpublished.')
    args.verify_tags = verify_tags
    if args.preview:
        print(json.dumps({'tag': args.tag, 'remoteTags': args.remote_tags,
                          'workspace': 'new temporary checkouts; existing worktrees unchanged',
                          'imageDestination': 'ghcr.io/' + args.repository.split('/')[0].lower(),
                          'allowPrivateImages': getattr(args, 'private', False),
                          'keepDraft': getattr(args, 'private', False),
                          'output': str(args.output / args.tag), 'prerelease': not args.stable}, indent=2))
        return
    if getattr(args, 'private', False):
        preflight(github, application_tag, private=True)
    else:
        preflight(github, application_tag)
    if getattr(args, 'action', None) == 'preflight':
        return
    with github.lock():
        previous = next((v for v in github.state().values() if v['tag'] == args.tag), None)
        if previous and previous.get('remoteTags') != args.remote_tags:
            raise ValueError('Release journal records different source tags; choose a new release tag.')
        existing = next((r for r in github.releases() if r['tag_name'] == args.tag), None)
        if existing and not existing['draft']:
            manifest = github.asset(existing)
            if manifest.get('sourceMode') != 'committed' or manifest.get('remoteTags') != args.remote_tags:
                raise ValueError('Published release does not match both remote tags.')
            print('These tagged sources are already published.')
            return
        if existing and not previous:
            raise ValueError('An unmanaged draft already uses this tag.')
        resuming = getattr(args, 'resume', False)
        workspace = (resume_workspace(previous, args) if resuming
                     else Path(tempfile.mkdtemp(prefix='rokorag-tagged-release-')).resolve())
        state = {**(previous or {}), 'tag': args.tag, 'operation': 'publish', 'status': 'pending',
                 'sources': args.sources, 'remoteTags': args.remote_tags,
                 'preparedChecksums': previous['preparedChecksums'] if resuming else {}, 'workspace': workspace.name}
        try:
            github.save(args.tag, state)
            if resuming:
                print(f'Resuming uploads from completed build in {workspace}; skipping rebuild.', flush=True)
                args.directory = workspace / 'application/server/build/dist'
            else:
                args.directory = build_tagged(workspace, args, config)
            verify_tags()
            publish_built(args, github)
        except BaseException:
            print(f'Release workspace retained for diagnosis: {workspace}', file=sys.stderr, flush=True)
            print('If the build completed and publication began, retry Publish with -resume to reuse it. '
                  'Without -resume, Publish rebuilds in a fresh workspace.', file=sys.stderr, flush=True)
            raise
        else:
            cleanup_workspace(workspace)


def publish_built(args, github):
    with tempfile.TemporaryDirectory(prefix='rokorag-publish-') as temp:
        payloads = prepared(args.directory, Path(temp))
        docker_path, original, _ = payloads['docker']
        if original.get('sourceMode') != 'committed' or original.get('sources') != args.sources:
            raise ValueError('Publication requires the exact committed sources resolved from both remote tags.')
        inputs = {kind: checksum for kind, (_, _, checksum) in payloads.items()}
        if getattr(args, 'resume', False):
            previous = next((v for v in github.state().values() if v['tag'] == args.tag), None)
            if not previous or previous.get('preparedChecksums') != inputs:
                raise ValueError('Retained build checksums differ from the release journal; resume is blocked.')
        if args.preview:
            promote(docker_path, copy.deepcopy(original), args.repository.split('/')[0].lower(), True)
            print(json.dumps({'tag': args.tag, 'preparedChecksums': inputs, 'prerelease': not args.stable}, indent=2))
            return
        with nullcontext():  # The tagged build and publication share the caller's lock.
            github.check_tag(args.tag, original['sources']['application'])
            # Load/verify the complete prepared image set before any remote mutation.
            promote(docker_path, copy.deepcopy(original), args.repository.split('/')[0].lower(), prepare_only=True)
            releases = github.releases()
            existing = next((r for r in releases if r['tag_name'] == args.tag), None)
            previous = next((v for v in github.state().values() if v['tag'] == args.tag), None)
            if previous and previous.get('sources') != args.sources:
                raise ValueError('This release tag belongs to a different prepared build.')
            if existing and not existing['draft']:
                published = github.asset(existing)
                if published.get('preparedChecksums') != inputs:
                    raise ValueError('Published release differs; choose a new tag.')
                if previous and previous['status'] != 'complete':
                    previous.update(status='complete', manifest=published)
                    github.save(args.tag, previous)
                print('This prepared build is already published.')
                return
            if existing and not previous:
                raise ValueError('An unmanaged draft already uses this tag.')
            state = {'tag': args.tag, 'operation': 'publish', 'status': 'pending', 'preparedChecksums': inputs,
                     'images': (previous or {}).get('images', []), 'sources': args.sources,
                     'remoteTags': args.remote_tags, 'workspace': (previous or {}).get('workspace')}
            github.save(args.tag, state)
            if not existing:
                existing = github.api(github.base + '/releases', 'POST',
                    {'tag_name': args.tag, 'target_commitish': original['sources']['application'],
                     'name': args.tag, 'draft': True, 'prerelease': not args.stable,
                      'body': release_notes(args)})
            elif args.notes or not existing.get('body') or existing.get('body', '').startswith(NOTES_MARKER):
                github.api(github.base + f'/releases/{existing["id"]}', 'PATCH', {'body': release_notes(args)})
            manifest = copy.deepcopy(original)
            def record_progress(images):
                known = {identity(i): i for i in state['images']}
                known.update({identity(i): i for i in images})
                state['images'] = list(known.values())
                github.save(args.tag, state)
            images = promote(docker_path, manifest, args.repository.split('/')[0].lower(), progress=record_progress,
                             private=getattr(args, 'private', False))
            # Persist promoted dependencies before changing assets, including retry recovery.
            state['images'] = images
            github.save(args.tag, state)
            for relative in manifest.get('files', {}):
                if relative.startswith('images/') or relative == manifest.get('developmentRegistry', {}).get('certificate'):
                    (docker_path / relative).unlink(missing_ok=True)
            manifest['imageDelivery'] = 'registry-v1'
            manifest.pop('imageArchive', None)
            manifest.pop('developmentRegistry', None)
            (docker_path / 'release-manifest.json').unlink()
            output = Path(temp) / 'output'
            docker_archive = package(docker_path, output, args.tag, manifest)
            native_source = next(args.directory.glob('rokorag-native-*.zip'))
            native_archive = output / f'rokorag-native-{args.tag}-win-x64.zip'
            shutil.copy2(native_source, native_archive)
            native_archive.with_suffix('.zip.sha256').write_text(file_checksum(native_archive) + '  ' + native_archive.name + '\n')
            assets = [{'name': p.name, 'size': p.stat().st_size, 'sha256': file_checksum(p)} for p in sorted(output.iterdir())]
            if any(a['size'] >= 2 * 1024**3 for a in assets):
                raise ValueError('An installer exceeds GitHub Releases\' 2 GiB per-asset limit.')
            dependency = {'schemaVersion': 1, 'repository': args.repository, 'tag': args.tag,
                          'remoteTags': args.remote_tags,
                          'preparedChecksums': inputs, 'images': images, 'assets': assets,
                          **{k: original[k] for k in ('sources', 'sourceMode', 'sourceVersions', 'sourceSnapshots') if k in original}}
            validate_manifest(dependency, args.repository, args.tag)
            (output / ASSET).write_text(json.dumps(dependency, indent=2) + '\n')
            for path in output.iterdir():
                github.upload(args.tag, path)
            refreshed = github.api(github.base + f'/releases/{existing["id"]}')
            for path in output.iterdir():
                asset = next(a for a in refreshed['assets'] if a['name'] == path.name)
                if asset.get('digest') != 'sha256:' + file_checksum(path) or asset['size'] != path.stat().st_size:
                    raise ValueError(f'Uploaded asset verification failed: {path.name}')
            args.verify_tags()
            if not getattr(args, 'private', False):
                github.api(github.base + f'/releases/{existing["id"]}', 'PATCH', {'draft': False})
            state.update(status='complete', manifest=dependency)
            github.save(args.tag, state)
            args.output.mkdir(parents=True, exist_ok=True)
            destination = args.output / args.tag
            shutil.copytree(output, destination, dirs_exist_ok=True)
            if getattr(args, 'private', False):
                print(f'Private image validation complete. Release {args.tag} remains a draft in '
                      f'https://github.com/{args.repository}/releases. Package visibility was not changed.')
            else:
                print(f'Published https://github.com/{args.repository}/releases/tag/{args.tag}')


def package_endpoint(github, image):
    owner, name = image['repository'].removeprefix('ghcr.io/').split('/', 1)
    account = github.api('users/' + owner)
    scope = 'orgs' if account['type'] == 'Organization' else 'users'
    return f'{scope}/{owner}/packages/container/{quote(name, safe="")}'


def remove(args, github):
    def operation():
        releases = github.releases()
        target = next((r for r in releases if r['tag_name'] == args.tag), None)
        state = next((v for v in github.state().values() if v['tag'] == args.tag), None)
        if target and target['draft'] and state and not any(a['name'] == ASSET for a in target['assets']):
            # Our own incomplete draft can be abandoned without blocking all future cleanup.
            manifest = {'schemaVersion': 1, 'repository': args.repository, 'tag': args.tag,
                        'images': state.get('images', []), 'assets': [],
                        'preparedChecksums': state['preparedChecksums'], 'incomplete': True}
        else:
            manifest = github.asset(target) if target else (state or {}).get('manifest')
        if manifest is None:
            raise ValueError('No release manifest or removal journal exists for this tag.')
        validate_manifest(manifest, args.repository, args.tag, incomplete=True)
        pending = [s for s in github.state().values() if s['tag'] != args.tag and s['operation'] == 'publish' and s['status'] != 'complete']
        if pending:
            raise ValueError('An interrupted publication needs recovery before cleanup: ' + ', '.join(s['tag'] for s in pending))
        retained = [github.asset(r) for r in releases if r['tag_name'] != args.tag]
        candidates = exclusive_images(manifest, retained)
        print(json.dumps({'removeRelease': args.tag, 'imageCandidates': list(candidates.values()),
                          'preserveGitTag': True}, indent=2))
        if args.preview:
            return
        state = {'tag': args.tag, 'operation': 'remove', 'status': 'pending', 'manifest': manifest,
                 'preparedChecksums': manifest.get('preparedChecksums'), 'deleted': (state or {}).get('deleted', [])}
        github.save(args.tag, state)
        if target:
            github.api(github.base + f'/releases/{target["id"]}', 'DELETE')
        for key, image in candidates.items():
            if list(key) in state['deleted']:
                continue
            # Re-read every retained manifest immediately before each destructive request.
            if key not in exclusive_images(manifest, [github.asset(r) for r in github.releases()]):
                continue
            endpoint = package_endpoint(github, image)
            try:
                versions = github.pages(endpoint + '/versions?per_page=100')
            except RuntimeError as error:
                # Only a positively recorded prior deletion is safe to skip. An
                # unexplained 404 may mean revoked permissions, not absence.
                raise RuntimeError(f'Cannot verify package versions for {key}; cleanup remains pending.') from error
            version = next((v for v in versions if v['name'] == image['digest']), None)
            if version is None:
                continue
            tags = set(version.get('metadata', {}).get('container', {}).get('tags', []))
            allowed = {i.get('tag') for i in manifest['images'] if identity(i) == key}
            if tags - allowed:
                print(f'Preserving {key}: additional tags {sorted(tags - allowed)}')
                continue
            remote = json.loads(run('docker', 'buildx', 'imagetools', 'inspect', '--raw',
                                    image['repository'] + '@' + image['digest']))
            if 'subject' in remote or 'artifactType' in remote:
                raise ValueError('Unexpected OCI artifact; retain it for manual review.')
            if 'manifests' in remote:
                single_platform_index(remote)
            github.api(endpoint + f'/versions/{version["id"]}', 'DELETE')
            state['deleted'].append(list(key))
            github.save(args.tag, state)
        state['status'] = 'complete'
        github.save(args.tag, state)
    if args.preview:
        operation()
    else:
        with github.lock():
            operation()


def audit(github):
    releases = github.releases()
    for release in releases:
        try:
            manifest = github.asset(release)
            present = {a['name']: a for a in release['assets']}
            missing = [a['name'] for a in manifest['assets'] if a['name'] not in present
                       or present[a['name']].get('digest') != 'sha256:' + a['sha256']]
            print(json.dumps({'tag': release['tag_name'], 'draft': release['draft'], 'missingOrChangedAssets': missing}))
        except ValueError as error:
            print(str(error))
    for operation in github.state().values():
        if operation['status'] != 'complete' or (operation['operation'] == 'publish'
                and operation['tag'] not in {r['tag_name'] for r in releases}):
            print(json.dumps(operation))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['publish', 'preflight', 'remove', 'audit'])
    parser.add_argument('--repository', default='Context-B/RokoRAG')
    parser.add_argument('--tag')
    parser.add_argument('--config', type=Path, help='Machine settings and nativeRemoteRepository; never a source working tree.')
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'published')
    parser.add_argument('--notes', type=Path)
    parser.add_argument('--stable', action='store_true')
    parser.add_argument('--preview', action='store_true')
    parser.add_argument('--private', action='store_true',
                        help='Allow private managed images, prompt for missing Docker login, and keep the release a draft.')
    parser.add_argument('--resume', action='store_true', help='Reuse the completed build recorded in the release journal.')
    args = parser.parse_args()
    try:
        if args.resume and args.action != 'publish':
            raise ValueError('--resume is only supported for Publish.')
        if args.private and args.action not in {'publish', 'preflight'}:
            raise ValueError('--private is only supported for Publish and Preflight.')
        if args.action != 'audit' and (not args.tag or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', args.tag)):
            raise ValueError('Supply a safe release --tag (at most 64 characters).')
        github = GitHub(args.repository)
        check_prerequisites(args.action, args.preview, args.resume)
        if args.action in {'publish', 'preflight'}:
            publish(args, github)
        elif args.action == 'remove':
            remove(args, github)
        else:
            audit(github)
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        parser.exit(1, f'Release {args.action} failed: {error}\n')


if __name__ == '__main__':
    main()
