"""Verify release archive contents and deployment compatibility using local fixtures.

Pytest runs CLI and coordinator cases with temporary files and a simulated image
registry so package formats and installed behavior can be checked without a push.
"""
import copy
import hashlib
import importlib.util
import itertools
import shutil
import io
import json
from pathlib import Path
import tarfile
import tempfile
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

from scripts.deployment import release_artifacts as artifacts
from scripts.deployment import docker_operations as operations

ROOT = Path(__file__).resolve().parents[1]


def test_signoz_release_uses_pinned_community_image():
    """
    GIVEN the release bundle fixtures used by this case.
    WHEN artifacts.catalog() runs.
    THEN signoz release uses pinned community image.
    """
    import yaml
    recipe = artifacts.catalog(ROOT)['signoz']['default']
    assert recipe['build'] is None
    assert recipe['upstream'].startswith('signoz/signoz-community:')
    assert '@sha256:' in recipe['upstream']
    assert recipe['secretAdapter'] is False
    compose = yaml.safe_load((ROOT / 'deployment/signoz/compose.yaml').read_text())
    assert compose['services']['signoz']['image'] == recipe['upstream']


spec = importlib.util.spec_from_file_location('rokorag_build_release', ROOT / 'build/scripts/build_release.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def test_missing_build_command_reports_executable_and_working_directory():
    """
    GIVEN the release bundle fixtures used by this case.
    WHEN unittest.TestCase() runs.
    THEN missing build command reports executable and working directory.
    """
    with patch.object(builder.subprocess, 'run', side_effect=FileNotFoundError(2, 'not found')):
        with unittest.TestCase().assertRaisesRegex(ValueError, r'Could not start missing-tool.*build-directory'):
            builder.run(['missing-tool', '--version'], cwd='build-directory')


class MigrationFormatTests(unittest.TestCase):
    def test_all_release_migrations_have_ordered_dbmate_sections(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.validate_migration_markers() runs.
        THEN the assertions verify all release migrations have ordered dbmate sections.
        """
        builder.validate_migration_markers(ROOT)

    def test_rejects_missing_duplicate_or_reversed_markers_with_filename(self):
        """
        GIVEN release bundle with filename.
        WHEN builder.validate_migration_markers() runs.
        THEN the assertions verify rejects missing duplicate or reversed markers with
          filename.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            migration = root / 'deployment/sql/migrations/admin/007_example.sql'
            migration.parent.mkdir(parents=True)
            for text in ('CREATE TABLE example (id int);', '-- migrate:up\nSELECT 1;',
                         '-- migrate:down\n-- migrate:up', '-- migrate:up\n-- migrate:up\n-- migrate:down'):
                with self.subTest(text=text):
                    migration.write_text(text)
                    with self.assertRaisesRegex(ValueError, '007_example.sql'):
                        builder.validate_migration_markers(root)

    def test_accepts_forward_only_migration(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.validate_migration_markers() runs.
        THEN the assertions verify accepts forward only migration.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            migration = root / 'deployment/sql/migrations/admin/001_example.sql'
            migration.parent.mkdir(parents=True)
            migration.write_text('-- migrate:up\nSELECT 1;\n-- migrate:down\n-- Forward-only.')
            builder.validate_migration_markers(root)


class RepackagingTests(unittest.TestCase):
    def test_repackaging_excludes_only_the_root_manifest(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN bundle.extractall() runs.
        THEN set() equals {'test.txt', 'nested/release-manifest.json'}.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = root / 'payload'
            (payload / 'nested').mkdir(parents=True)
            (payload / 'test.txt').write_text('release contents')
            (payload / 'nested/release-manifest.json').write_text('{}')
            for version in ('first', 'second'):
                archive = builder.package(payload, root / 'dist', version, {'artifact': 'native'})
                with zipfile.ZipFile(archive) as bundle:
                    installed = root / version
                    bundle.extractall(installed)
                manifest = json.loads((installed / 'release-manifest.json').read_text())
                self.assertEqual(set(manifest['files']), {'test.txt', 'nested/release-manifest.json'})
                artifacts.verify_files(installed, manifest)


class SourceCheckoutTests(unittest.TestCase):
    def test_checkout_exports_committed_subdirectories_and_repository_root(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.run() runs.
        THEN actual equals expected.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            builder.run(['git', 'init', source])
            for name in ('server', 'win-native'):
                (source / name).mkdir()
                (source / name / 'tracked.txt').write_text(name)
            builder.run(['git', 'add', '.'], cwd=source)
            builder.run(['git', '-c', 'user.name=Release Test', '-c',
                         'user.email=release@example.com', 'commit', '-m', 'source'], cwd=source)
            commit = builder.revision(source, 'HEAD')
            (source / 'server/tracked.txt').write_text('uncommitted change')
            (source / 'server/untracked.txt').write_text('exclude me')
            for name in ('server', 'win-native', ''):
                with self.subTest(directory=name):
                    destination = root / ('export-' + (name or 'root'))
                    builder.checkout(source / name, commit, destination)
                    expected = ({'tracked.txt': name} if name else
                                {'server/tracked.txt': 'server', 'win-native/tracked.txt': 'win-native'})
                    actual = {p.relative_to(destination).as_posix(): p.read_text()
                              for p in destination.rglob('*') if p.is_file()}
                    self.assertEqual(actual, expected)


class TarBundle:
    def __init__(self, path):
        self.archive = tarfile.open(path)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.archive.close()

    def read(self, name):
        return self.archive.extractfile(name).read()

    def namelist(self):
        return self.archive.getnames()


def copy_build_inputs(tree):
    """Populate isolated release fixtures with the real Dockerfiles used by preflight."""
    for path in (ROOT / 'deployment').rglob('Dockerfile*'):
        if path.is_file():
            dest = tree / path.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)


class FakeDocker:
    def __init__(self):
        self.commands = []

    def __call__(self, *args, **kwargs):
        self.commands.append(args)
        if args[:3] == ('buildx', 'imagetools', 'inspect'):
            return json.dumps({'schemaVersion': 2, 'config': {'digest': 'sha256:' + 'a' * 64}})
        if args[0] == 'push':
            return 'v1: digest: sha256:' + hashlib.sha256(args[1].encode()).hexdigest() + ' size: 128'
        if args[0] == 'create':
            return 'test-container'
        if args[:3] == ('inspect', '--format', '{{.State.ExitCode}}'):
            return '0'

    def path(self, value):
        return str(value)

    def inspect(self, *args):
        ref = args[-1]
        repo = ref.rsplit(':', 1)[0]
        return {'Os': 'linux', 'Architecture': 'amd64', 'RootFS': {'Layers': []}, 'Config': {'Entrypoint': ['original'], 'Cmd': ['serve']},
                'Id': 'sha256:' + hashlib.sha256(ref.encode()).hexdigest(),
                'RepoDigests': [repo + '@sha256:' + hashlib.sha256(ref.encode()).hexdigest()]}

    inspect_platform = inspect

    def run(self, *args, **kwargs):
        self.commands.append(args)


class ReleaseBundleTests(unittest.TestCase):
    def test_script_services_remain_upstream_in_every_distribution_mode(self):
        """
        GIVEN the release bundle case configured with recipes.
        WHEN any() runs.
        THEN any() is false and item['reference'] equals the expected value.
        """
        recipes = {name: self.catalog[name] for name in ('rabbitmq', 'signoz')}
        with tempfile.TemporaryDirectory() as directory:
            for options in ({}, {'bundle_images': True}, {'bundle_own_images': True}):
                with self.subTest(options=options):
                    docker = FakeDocker()
                    images = builder.build_images(Path(directory), recipes, docker, 'rokorag-build', 'v1',
                                                  Path(directory) / 'unused-launcher', **options)
                    self.assertFalse(any(cmd[0] in {'build', 'push'} for cmd in docker.commands))
                    for name in recipes:
                        upstream = builder.image_sources.upstream(recipes[name]['default']['upstream'], {})
                        item = images[name]['default']
                        self.assertEqual(item['reference'], upstream.split('@')[0] if options.get('bundle_images') else upstream)
                        self.assertEqual('imageId' in item, bool(options.get('bundle_images')))

    def test_inspect_platform_detects_and_caches_client_flag_support(self):
        """
        GIVEN the release bundle case configured with good.
        WHEN builder.verify_image() runs.
        THEN inspect platform detects and caches client flag support.
        """
        good = FakeDocker().inspect('source')
        for supported in (False, True):
            with self.subTest(supported=supported):
                help_text = 'Options:\n      --platform string  Platform\n' if supported else 'Options:\n  --format string\n'
                docker = builder.Docker(['docker', '--context', 'other'])
                with patch.object(builder, 'run', side_effect=[help_text, json.dumps([good]),
                                                              json.dumps([good])]) as run:
                    self.assertEqual(builder.verify_image(docker, 'source', pull=True), good)
                    self.assertEqual(builder.verify_image(docker, 'source', pull=True), good)
                commands = [call.args[0] for call in run.call_args_list]
                self.assertEqual(commands[0], docker.command + ['image', 'inspect', '--help'])
                flags = ['--platform', 'linux/amd64'] if supported else []
                self.assertEqual(commands[1:], [docker.command + ['image', 'inspect'] + flags + ['source']] * 2)

    def test_legacy_inspect_rejects_wrong_platform_and_incomplete_images(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN FakeDocker().inspect() runs.
        THEN legacy inspect rejects wrong platform and incomplete images.
        """
        good = FakeDocker().inspect('source')
        for bad in ({**good, 'Architecture': 'arm64'}, {**good, 'Os': 'windows'},
                    {**good, 'Config': None}, {**good, 'RootFS': {}}):
            with self.subTest(image=bad):
                docker = builder.Docker(['docker'])
                with patch.object(builder, 'run', side_effect=['Options:', json.dumps([bad])]):
                    with self.assertRaisesRegex(ValueError, 'Incomplete or wrong-platform'):
                        builder.verify_image(docker, 'source')

    def test_docker_client_paths_preserve_native_contexts(self):
        """
        GIVEN the release bundle case configured with source.
        WHEN builder.Docker() runs.
        THEN run receives no calls and path equals str().
        """
        source = ROOT / 'build' / 'test files' / 'launcher.test'
        for command in (['docker'], ['docker.exe'],
                        ['docker', '--context', 'another-engine'],
                        ['docker', '--host', 'ssh://builder@example.test']):
            with self.subTest(command=command), patch.object(builder, 'run') as run:
                docker = builder.Docker(command)
                path = docker.path(source)
                run.assert_not_called()
                self.assertEqual(path, str(source.resolve()))
                docker('cp', path, 'container:/tmp/launcher.test')
                self.assertEqual(run.call_args.args[0],
                                 command + ['cp', path, 'container:/tmp/launcher.test'])

    def test_wsl_client_paths_use_the_configured_distribution(self):
        """
        GIVEN the release bundle case configured with source.
        WHEN docker.path() runs.
        THEN path equals translated and run.call_args.args[0] equals command[:-1] +
          ['wslpath', '-a', str(source.resolve())].
        """
        source = ROOT / 'build' / 'test files' / 'launcher.test'
        for executable in ('wsl', 'wsl.exe'):
            command = [executable, '--distribution', 'Other-Distro', '--exec', 'docker']
            translated = '/mnt/c/test files/launcher.test'
            with self.subTest(executable=executable), patch.object(builder, 'os', SimpleNamespace(name='nt', environ=builder.os.environ)), \
                 patch.object(builder, 'run', return_value=translated) as run:
                docker = builder.Docker(command)
                path = docker.path(source)
                self.assertEqual(path, translated)
                self.assertEqual(run.call_args.args[0],
                                 command[:-1] + ['wslpath', '-a', str(source.resolve())])
                docker('cp', path, 'container:/tmp/launcher.test')
                self.assertEqual(run.call_args.args[0],
                                 command + ['cp', translated, 'container:/tmp/launcher.test'])

    def test_launcher_copies_binary_and_propagates_container_failure(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.test_launcher() runs.
        THEN launcher copies binary and propagates container failure.
        """
        for exit_code in (0, 1):
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as directory:
                docker = Mock(side_effect=['test-container', None, None, str(exit_code), None])
                docker.path.side_effect = str
                recipes = {'rabbitmq': {'default': {'upstream': 'pinned-image'}}}
                with patch.object(builder, 'run'):
                    if exit_code:
                        with self.assertRaises(subprocess.CalledProcessError) as error:
                            builder.test_launcher(Path(directory) / 'app', docker, recipes)
                        self.assertEqual(error.exception.returncode, exit_code)
                    else:
                        builder.test_launcher(Path(directory) / 'app', docker, recipes)
                calls = docker.call_args_list
                self.assertEqual(calls[0].args[0], 'create')
                self.assertNotIn('--mount', calls[0].args)
                self.assertEqual(calls[1].args, ('cp', str(Path(directory) / 'launcher-tests/launcher.test'),
                                                'test-container:/tmp/launcher.test'))
                self.assertEqual(calls[-1].args, ('rm', '--force', 'test-container'))

    def test_launcher_removes_container_when_copy_fails(self):
        """
        GIVEN the release bundle scenario where copy fails.
        WHEN builder.test_launcher() runs.
        THEN launcher removes container when copy fails.
        """
        with tempfile.TemporaryDirectory() as directory:
            failure = subprocess.CalledProcessError(1, ['docker', 'cp'])
            docker = Mock(side_effect=['test-container', failure, None])
            docker.path.side_effect = str
            with patch.object(builder, 'run'), self.assertRaises(subprocess.CalledProcessError):
                builder.test_launcher(Path(directory) / 'app', docker,
                                      {'rabbitmq': {'default': {'upstream': 'pinned-image'}}})
            self.assertEqual(docker.call_args.args, ('rm', '--force', 'test-container'))

    def test_incomplete_local_image_is_pulled_once_and_rechecked(self):
        """
        GIVEN the release bundle case configured with docker and good.
        WHEN builder.verify_image() runs.
        THEN incomplete local image is pulled once and rechecked.
        """
        docker = FakeDocker()
        good = docker.inspect('source')
        with patch.object(docker, 'inspect_platform', side_effect=[{'Config': {}}, good]):
            self.assertEqual(builder.verify_image(docker, 'source', pull=True), good)
        self.assertEqual(docker.commands, [('pull', '--platform', 'linux/amd64', 'source')])
        with patch.object(docker, 'inspect_platform', return_value={'Config': {}}):
            with self.assertRaisesRegex(ValueError, 'Incomplete or wrong-platform'):
                builder.verify_image(docker, 'source', pull=True)

    def test_bundle_records_platform_identity_instead_of_index(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.build_images() runs.
        THEN bundle records platform identity instead of index.
        """
        with tempfile.TemporaryDirectory() as directory:
            docker = FakeDocker()
            original = docker.inspect_platform
            def platform(ref):
                return {**original(ref), 'Id': 'sha256:' + 'b' * 64}
            docker.inspect_platform = platform
            images = builder.build_images(Path(directory), {'collector': {'default': {
                'build': None, 'secretAdapter': False, 'upstream': 'example/image@sha256:' + 'a' * 64}}},
                docker, 'example', 'v1', Path(directory) / 'launcher', bundle_images=True)
            item = images['collector']['default']
            self.assertEqual(item['imageId'], 'sha256:' + 'b' * 64)
            self.assertEqual(item['reference'], 'docker.io/example/image:v1')

    def test_docker_tar_checksum_payload_and_executable_setup(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN artifacts.file_checksum() runs.
        THEN bundle.suffix equals '.tar' and the expected value equals
          artifacts.file_checksum().
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = root / 'payload'
            payload.mkdir()
            scripts = ('setup.sh', 'start.sh', 'stop.sh', 'restart.sh', 'reset.sh',
                       'restore.sh', 'scripts/helper.sh')
            for name in scripts:
                path = payload / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'#!/bin/bash\necho ready\n')
                path.chmod(0o644)  # Archive permissions must not depend on the build host.
            (payload / 'images.tar').write_bytes(b'image' * 1000)
            manifest = {'artifact': 'docker'}
            bundle = builder.package(payload, root / 'dist', 'test', manifest)
            self.assertEqual(bundle.suffix, '.tar')
            self.assertEqual(bundle.with_suffix('.tar.sha256').read_text().split()[0], artifacts.file_checksum(bundle))
            with tarfile.open(bundle) as archive:
                for name in scripts:
                    self.assertEqual(archive.getmember(name).mode, 0o755)
                self.assertEqual(archive.getmember('images.tar').mode, 0o644)
                self.assertEqual(archive.getmember('release-manifest.json').mode, 0o644)
                self.assertEqual(archive.extractfile('images.tar').read(), b'image' * 1000)
                saved = json.load(archive.extractfile('release-manifest.json'))
                self.assertEqual(saved['files']['images.tar'], artifacts.file_checksum(payload / 'images.tar'))
            self.assertFalse(bundle.with_suffix('.tar.partial').exists())

    def test_bundled_build_exports_all_runtime_images_without_push(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN any() runs.
        THEN any() is false and 'imageId' appears in item.
        """
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory) / 'tree'
            tree.mkdir()
            copy_build_inputs(tree)
            launcher = tree / 'launcher'
            launcher.write_bytes(b'ELF')
            docker = FakeDocker()
            images = builder.build_images(tree, self.catalog, docker, 'docker.io/example', 'v1', launcher,
                                          bundle_images=True)
            self.assertFalse(any(cmd[0] == 'push' for cmd in docker.commands))
            for name, variants in images.items():
                for variant, item in variants.items():
                    self.assertIn('imageId', item)
                    self.assertNotIn('rokorag-bundle/', item['reference'])
                    recipe = self.catalog[name][variant]
                    if recipe['build'] or recipe['secretAdapter']:
                        self.assertTrue(item['reference'].startswith('docker.io/example/rokorag-'))
                        self.assertIn(':v1-', item['reference'])
                    else:
                        upstream = builder.image_sources.upstream(recipe['upstream'], {}).split('@')[0]
                        expected = upstream if ':' in upstream.rsplit('/', 1)[-1] else upstream + ':v1'
                        self.assertEqual(item['reference'], expected)
            self.assertEqual(images['indexing-worker'], images['scan-worker'])
            self.assertNotEqual(images['fastembed']['cpu'], images['fastembed']['gpu'])
            def save(*args, **kwargs):
                docker.commands.append(args)
                if args[:2] == ('image', 'save'):
                    Path(args[5]).write_bytes(b'archive')
            with patch.object(FakeDocker, '__call__', side_effect=save), patch.object(builder, 'validate_archive') as validate:
                metadata = builder.bundle_local_images(tree, images, docker)
            self.assertEqual(validate.call_count, 2)
            self.assertEqual(metadata['gateway']['path'], 'images/native-gateway.tar')
            command = [c for c in docker.commands if c[:2] == ('image', 'save') or c[:2] == ['image', 'save']][0]
            self.assertEqual(command[2:4], ('--platform', 'linux/amd64'))
            self.assertEqual(set(command[6:]), {item['reference'] for variants in images.values()
                                              for item in variants.values() if 'imageId' in item})
            self.assertEqual(metadata['sha256'], hashlib.sha256(b'archive').hexdigest())

    def test_own_image_bundle_excludes_unmodified_upstream_images(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN any() runs.
        THEN any() is false and 'imageId' in item equals own.
        """
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory) / 'tree'
            tree.mkdir()
            copy_build_inputs(tree)
            launcher = tree / 'launcher'
            launcher.write_bytes(b'ELF')
            docker = FakeDocker()
            images = builder.build_images(tree, self.catalog, docker, 'rokorag-build', 'v1', launcher,
                                          bundle_own_images=True)
            self.assertFalse(any(cmd[0] == 'push' for cmd in docker.commands))
            expected = set()
            for name, variants in images.items():
                for choice, item in variants.items():
                    recipe = self.catalog[name][choice]
                    own = bool(recipe['build'] or recipe['secretAdapter'])
                    self.assertEqual('imageId' in item, own, (name, choice))
                    if own:
                        expected.add(item['reference'])
                    else:
                        self.assertEqual(item['reference'], builder.image_sources.upstream(recipe['upstream'], {}))
            def save(*args, **kwargs):
                docker.commands.append(args)
                if args[:2] == ('image', 'save'):
                    Path(args[5]).write_bytes(b'archive')
            with patch.object(FakeDocker, '__call__', side_effect=save), patch.object(builder, 'validate_archive'):
                metadata = builder.bundle_local_images(tree, images, docker)
            exports = [cmd for cmd in docker.commands if cmd[:2] == ('image', 'save')]
            self.assertEqual(set(exports[0][6:]), expected)
            self.assertEqual(set(metadata['references']), expected)
            self.assertNotIn('gateway', metadata)  # Unmodified Envoy is pulled, not bundled.
            self.assertEqual(len(exports), 1)

    def test_partial_bundle_loads_own_images_and_pulls_only_missing_upstream(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN artifacts.pull_images() runs.
        THEN partial bundle loads own images and pulls only missing upstream.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            manifest = self.manifest()
            bundled = {item['reference'] for name, variants in manifest['images'].items()
                       for choice, item in variants.items()
                       if self.catalog[name][choice]['build'] or self.catalog[name][choice]['secretAdapter']}
            archive = root / 'images.tar'
            archive.write_bytes(b'archive')
            checksum = artifacts.file_checksum(archive)
            manifest.update(imageArchive={'path': 'images.tar', 'sha256': checksum, 'references': sorted(bundled)},
                            files={'images.tar': checksum})
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            docker, available = FakeDocker(), {}
            image = {'Os': 'linux', 'Architecture': 'amd64'}
            def run(*args, **kwargs):
                docker.commands.append(args)
                if args[0] == 'info':
                    return '{"Nodes":1}'
                if args[:2] == ('image', 'load'):
                    available.update({ref: image for ref in bundled})
                elif args[0] == 'pull':
                    self.assertNotIn(args[-1], bundled)
                    available[args[-1]] = image
            docker.run = run
            docker.inspect = lambda kind, ref: available.get(ref)
            stack = {'services': {name: {} for name in self.catalog}}
            artifacts.pull_images(root, docker, self.config, stack)
            selected = {service['image'] for service in stack['services'].values()}
            self.assertEqual({cmd[-1] for cmd in docker.commands if cmd[0] == 'pull'}, selected - bundled)
            self.assertEqual(sum(cmd[:2] == ('image', 'load') for cmd in docker.commands), 1)
            from scripts.deployment.resource_plan import resolve
            with patch('scripts.deployment.resource_plan.specification', return_value={'revision': 'test', 'files': []}), \
                 patch('scripts.deployment.resource_plan.status', return_value={'state': 'ready', 'total_bytes': 0}):
                plan = resolve(root, docker, self.config, stack)
            self.assertEqual({item['reference'] for item in plan['images'] if item['source'] == 'bundle'}, selected & bundled)
            docker.commands.clear()
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertFalse(any(cmd[0] in {'pull', 'image'} for cmd in docker.commands))

    def test_own_bundle_rejects_conflicting_options_before_building(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.build_release() runs.
        THEN own bundle rejects conflicting options before building.
        """
        for option in ('bundle_images', 'native_only', 'registry_only'):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, 'cannot be combined'):
                builder.build_release(SimpleNamespace(publish=True, plan=False, bundle_own_images=True,
                                                     **{option: True}))

    def test_bundle_rejects_two_different_images_under_one_version_tag(self):
        """
        GIVEN the release bundle case configured with recipes.
        WHEN builder.build_images() runs.
        THEN bundle rejects two different images under one version tag.
        """
        recipes = {name: {'default': {'build': None, 'secretAdapter': False,
                                      'upstream': 'example/image:v1@sha256:' + digest * 64}}
                   for name, digest in [('first', 'a'), ('second', 'b')]}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'Conflicting bundled images use the same tag'):
                builder.build_images(Path(directory), recipes, FakeDocker(), 'docker.io/example',
                                     'v1', Path(directory) / 'launcher', bundle_images=True)

    def test_bundled_install_loads_verifies_and_never_pulls_local_images(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN artifacts.pull_images() runs.
        THEN bundled install loads verifies and never pulls local images.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            manifest = self.manifest()
            identity = 'sha256:' + 'a' * 64
            reference = 'rokorag-bundle/image:' + 'a' * 64
            manifest['images']['console']['default'].update(reference=reference, imageId=identity)
            (root / 'images').mkdir()
            archive = root / 'images/local-images.tar'
            archive.write_bytes(b'archive')
            checksum = artifacts.file_checksum(archive)
            manifest.update(imageArchive={'path': 'images/local-images.tar', 'sha256': checksum},
                            files={'images/local-images.tar': checksum})
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            docker = FakeDocker()
            loaded = {}
            upstream = next(name for name, variants in self.catalog.items()
                            if 'default' in variants and not variants['default']['build']
                            and not variants['default']['secretAdapter'])
            upstream_reference = manifest['images'][upstream]['default']['reference']
            def run(*args, **kwargs):
                docker.commands.append(args)
                if args[0] == 'info':
                    return '{"Nodes":1}'
                if args[:2] == ('image', 'load'):
                    loaded[reference] = {'Id': identity, 'Os': 'linux', 'Architecture': 'amd64'}
                    loaded[upstream_reference] = {'Os': 'linux', 'Architecture': 'amd64'}
                if args[0] == 'pull':
                    loaded[args[-1]] = {'Os': 'linux', 'Architecture': 'amd64'}
            docker.run = run
            docker.inspect = lambda kind, ref: loaded.get(ref)
            stack = {'services': {'console': {}, upstream: {}}}
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertEqual(stack['services']['console']['image'], reference)
            self.assertTrue(any(cmd[:2] == ('image', 'load') for cmd in docker.commands))
            self.assertFalse(any(cmd[0] == 'pull' for cmd in docker.commands))
            docker.commands.clear()
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertFalse(any(cmd[:2] == ('image', 'load') for cmd in docker.commands))
            archive.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                artifacts.pull_images(root, docker, self.config, stack)
            archive.write_bytes(b'archive')
            loaded.clear()
            docker.run = lambda *args, **kwargs: '{"Nodes":1}' if args[0] == 'info' else ''
            with self.assertRaisesRegex(ValueError, 'reference is missing'):
                artifacts.pull_images(root, docker, self.config, stack)
            docker.run = lambda *args, **kwargs: '{"Nodes":2}'
            with self.assertRaisesRegex(ValueError, 'single-node'):
                artifacts.pull_images(root, docker, self.config, stack)

    def test_complete_bundle_installs_and_retries_without_registry_access(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN self.fail() runs.
        THEN complete bundle installs and retries without registry access.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            manifest = self.manifest()
            available = {}
            for variants in manifest['images'].values():
                for item in variants.values():
                    identity = 'sha256:' + hashlib.sha256(item['reference'].encode()).hexdigest()
                    source_identity = 'sha256:' + hashlib.sha256(('source:' + item['reference']).encode()).hexdigest()
                    item.update(imageId=identity, sourceImageId=source_identity,
                                reference='docker.io/example/rokorag-' + hashlib.sha256(item['reference'].encode()).hexdigest()[:12] + ':1.2.3')
                    available[item['reference']] = {'Id': identity, 'Os': 'linux', 'Architecture': 'amd64'}
            archive = root / 'images.tar'
            archive.write_bytes(b'archive')
            checksum = artifacts.file_checksum(archive)
            manifest.update(imageArchive={'path': 'images.tar', 'sha256': checksum},
                            files={'images.tar': checksum})
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            docker, loaded = FakeDocker(), {}
            def run(*args, **kwargs):
                docker.commands.append(args)
                if args[0] == 'info':
                    return '{"Nodes":1}'
                if args[:2] == ('image', 'load'):
                    loaded.update(available)
                    return ''
                self.fail(f'Unexpected registry operation: {args}')
            docker.run = run
            docker.inspect = lambda kind, ref: loaded.get(ref)
            stack = {'services': {name: {} for name in self.catalog}}
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertEqual(sum(cmd[:2] == ('image', 'load') for cmd in docker.commands), 1)
            docker.commands.clear()
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertFalse(any(cmd[0] in {'pull', 'image'} for cmd in docker.commands))
            # Docker stores may report different IDs for the same version reference.
            ref = stack['services']['console']['image']
            loaded[ref] = {**available[ref], 'Id': 'sha256:' + '0' * 64}
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertEqual(loaded[ref]['Id'], 'sha256:' + '0' * 64)
            self.assertFalse(any(cmd[:2] == ('image', 'load') for cmd in docker.commands))

            # A new release uses new version tags; rollback can reuse retained A images.
            old_references = set(available)
            upgraded = copy.deepcopy(manifest)
            available.clear()
            for variants in upgraded['images'].values():
                for item in variants.values():
                    item['reference'] = item['reference'].replace(':1.2.3', ':1.2.4')
                    item['imageId'] = 'sha256:' + hashlib.sha256(item['reference'].encode()).hexdigest()
                    available[item['reference']] = {'Id': item['imageId'], 'Os': 'linux', 'Architecture': 'amd64'}
            (root / 'release-manifest.json').write_text(json.dumps(upgraded))
            docker.commands.clear()
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertTrue(all(service['image'].endswith(':1.2.4') for service in stack['services'].values()))
            self.assertTrue(old_references.issubset(loaded))
            self.assertTrue(any(cmd[:2] == ('image', 'load') for cmd in docker.commands))
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            docker.commands.clear()
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertTrue(all(service['image'].endswith(':1.2.3') for service in stack['services'].values()))
            self.assertFalse(any(cmd[:2] == ('image', 'load') for cmd in docker.commands))

    def test_registry_tags_install_without_archive_or_image_id_matching(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN loaded.get() runs.
        THEN args equals ('pull', '--platform', 'linux/amd64', reference) and
          stack['services']['console']['image'] equals reference.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            manifest = self.manifest()
            reference = 'docker.io/example/console:1.2.3'
            manifest['images']['console']['default'].update(reference=reference, imageId='legacy-build-id')
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            docker, loaded = FakeDocker(), {}
            def run(*args, **kwargs):
                docker.commands.append(args)
                self.assertEqual(args, ('pull', '--platform', 'linux/amd64', reference))
                loaded[reference] = {'Id': 'different-docker-store-id', 'Os': 'linux', 'Architecture': 'amd64'}
            docker.run = run
            docker.inspect = lambda kind, ref: loaded.get(ref)
            stack = {'services': {'console': {}}}
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertEqual(stack['services']['console']['image'], reference)
            docker.commands.clear()
            artifacts.pull_images(root, docker, self.config, stack)
            self.assertEqual(docker.commands, [])

    def test_selection_rejects_invalid_references_but_ignores_build_image_ids(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN invalid['images']['traefik']['default'].update() runs.
        THEN selection rejects invalid references but ignores build image IDs.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            manifest = self.manifest()
            source_id = 'sha256:' + 'a' * 64
            image_id = 'sha256:' + 'b' * 64
            artifact = manifest['images']['traefik']['default']
            artifact.update(imageId=image_id, sourceImageId=source_id,
                            reference='traefik:v3.7.11')
            manifest['imageArchive'] = {'path': 'images.tar', 'sha256': 'c' * 64}
            for changes in ({'reference': 'traefik'}, {'reference': 'traefik:bad tag'}):
                with self.subTest(changes=changes):
                    invalid = copy.deepcopy(manifest)
                    invalid['images']['traefik']['default'].update(changes)
                    (root / 'release-manifest.json').write_text(json.dumps(invalid))
                    with self.assertRaisesRegex(ValueError, 'version tag or digest'):
                        artifacts.select_images(root, self.config, {'services': {'traefik': {}}})
            # Registry releases use the same reference, even with legacy build metadata.
            manifest.pop('imageArchive')
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            self.assertEqual(artifacts.select_images(root, self.config, {'services': {'traefik': {}}}),
                             {'traefik': 'traefik:v3.7.11'})

    def test_failed_build_removes_previous_archives_before_configuration(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.build_release() runs.
        THEN failed build removes previous archives before configuration.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'build/dist'
            output.mkdir(parents=True)
            for name in ('rokorag-old.zip', 'rokorag-old.zip.sha256', 'rokorag-old.zip.partial', 'notes.txt'):
                (output / name).write_text('old')
            (output / 'extracted').mkdir()
            args = SimpleNamespace(publish=True, plan=False, config=None)
            with patch.object(builder, 'ROOT', root), patch.object(builder, 'configuration', side_effect=ValueError('bad config')):
                with self.assertRaisesRegex(ValueError, 'bad config'):
                    builder.build_release(args)
            self.assertEqual({p.name for p in output.iterdir()}, {'notes.txt', 'extracted'})

    def test_plan_does_not_clear_archives(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.build_release() runs.
        THEN plan does not clear archives.
        """
        args = SimpleNamespace(publish=False, plan=True, config=None)
        with patch.object(builder, 'clear_release_archives') as clear, patch.object(builder, 'configuration', side_effect=ValueError('bad config')):
            with self.assertRaises(ValueError):
                builder.build_release(args)
            clear.assert_not_called()

    def test_working_tree_snapshot_includes_edits_and_excludes_ignored_outputs(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN subprocess.run() runs.
        THEN working tree snapshot includes edits and excludes ignored outputs.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, target = root / 'source', root / 'snapshot'
            source.mkdir()
            subprocess.run(['git', 'init', '-q', str(source)], check=True)
            (source / '.gitignore').write_text('.local/\nobj/\n')
            (source / 'edited.py').write_text('original')
            (source / 'deleted.py').write_text('deleted')
            subprocess.run(['git', 'add', '.'], cwd=source, check=True)
            (source / 'edited.py').write_text('uncommitted edit')
            (source / 'deleted.py').unlink()
            (source / 'new.py').write_text('new source')
            for folder in ('.local', 'obj'):
                (source / folder).mkdir()
                (source / folder / 'private.txt').write_text('not source')
            digest = builder.working_tree_snapshot(source, target)
            self.assertEqual((target / 'edited.py').read_text(), 'uncommitted edit')
            self.assertTrue((target / 'new.py').exists())
            for omitted in ('deleted.py', '.local', 'obj', '.git'):
                self.assertFalse((target / omitted).exists())
            self.assertEqual(digest, builder.working_tree_snapshot(source, root / 'snapshot-again'))
            (source / 'new.py').write_text('changed again')
            self.assertNotEqual(digest, builder.working_tree_snapshot(source, root / 'snapshot-changed'))

    def setUp(self):
        self.catalog = artifacts.catalog(ROOT)
        self.template = json.loads((ROOT / 'deployment/swarm/stack.template.json').read_text())
        self.config = json.loads((ROOT / 'deployment/swarm/development.json').read_text())

    def manifest(self):
        return {'schemaVersion': 1, 'platform': artifacts.PLATFORM,
                'images': {name: {variant: {'reference': 'example/' + name + '@sha256:' + artifacts.fingerprint(recipe),
                                          'recipeHash': artifacts.fingerprint(recipe)}
                                  for variant, recipe in variants.items()}
                           for name, variants in self.catalog.items()}}

    def fixture(self, root):
        copy_build_inputs(root)
        directory = root / 'deployment/swarm'
        directory.mkdir(parents=True)
        (directory / 'stack.template.json').write_text(json.dumps(self.template))
        (root / 'release-manifest.json').write_text(json.dumps(self.manifest()))
        (root / '.release-bundle').write_text('1')

    def test_all_services_and_variants_including_optional_services(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN build.get() runs.
        THEN set() equals set() and set() equals {'cpu', 'gpu'}.
        """
        self.assertEqual(set(self.catalog), set(self.template['services']))
        self.assertEqual(set(self.catalog['fastembed']), {'cpu', 'gpu'})
        for name in ('console', 'rokorag'):
            build = self.catalog[name]['default']['build']
            self.assertFalse(build['dockerfile'].endswith('.dev'))
            self.assertNotIn('PYDEVD_PYCHARM_VERSION', build.get('args', {}))
        self.assertEqual(self.catalog['indexing-worker'], self.catalog['scan-worker'])

    def test_dashboard_version_follows_the_deployed_release(self):
        """GIVEN repackaged images WHEN planning Linux and Windows THEN each dashboard shows its own release label."""
        from scripts.deployment.windows_plan import resolve
        from jinja2 import Environment, FileSystemLoader

        dashboard = Environment(loader=FileSystemLoader(ROOT / 'console/templates')).get_template('admin/dashboard.html')
        dashboard.globals['request'] = {'state': {'principal': {}}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'payload'
            root.mkdir()
            self.fixture(root)
            manifest = dict(self.manifest(), version='evaluation-build')
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            stack = {'services': {name: {'environment': {}, 'volumes': []} for name in ('console', 'rokorag', 'postgres')},
                     'volumes': {}}
            artifacts.select_images(root, self.config, stack)
            env = stack['services']['console']['environment']
            self.assertIn('RokoRAG version: evaluation-build', dashboard.render(release_version=env['ROKORAG_RELEASE_VERSION']))
            (root.parent / 'installer-manifest.json').write_text(json.dumps({'InstallerVersion': '1.2.3'}))
            with patch('scripts.deployment.windows_plan.ops.render', return_value=(stack, {}, {})):
                resolve(dict(self.config, observability=False), root, root.parent)
                self.assertNotIn('ROKORAG_WSLC_HELP', env)
                help_dir = root.parent / 'help'
                help_dir.mkdir()
                (help_dir / 'index.html').write_text('Release guide')
                resolve(dict(self.config, observability=False), root, root.parent)
            self.assertEqual(env['ROKORAG_WSLC_HELP'], '1')
            self.assertIn(dict(type='bind', source=str(help_dir.resolve()), target='/app/console/static/wslc-help',
                               read_only=True), stack['services']['console']['volumes'])
            dashboard.globals['request']['state']['wslc_help'] = True
            self.assertIn('/static/wslc-help/recover.html', dashboard.render())
            dashboard.globals['request']['state']['principal'] = {'is_pipeline_administrator': True}
            self.assertIn('/static/wslc-help/index.html', dashboard.render())
            self.assertIn('RokoRAG version: 1.2.3', dashboard.render(release_version=env['ROKORAG_RELEASE_VERSION']))
            self.assertIn('RokoRAG version: Unavailable', dashboard.render())

    def test_repository_override_preserves_digests_and_upstream_for_all_variants(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN operations.read_settings() runs.
        THEN repository override preserves digests and upstream for all variants.
        """
        from scripts.setup.image_repository import configure
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            config_path = root / 'settings.json'
            config_path.write_text(json.dumps(self.config))
            prefix = 'mirror.example.com:5001/team/rokorag'
            configure(config_path, prefix, root)
            config = operations.read_settings(config_path)
            self.assertEqual(config['image_repository_prefix'], prefix)
            for gpu in (False, True):
                config['settings']['FASTEMBED_GPU_UUID'] = 'GPU-test' if gpu else ''
                stack = {'services': {name: {} for name in self.catalog}}
                selected = artifacts.select_images(root, config, stack)
                for name, reference in selected.items():
                    choice = artifacts.variant(name, config['settings'])
                    recipe = self.catalog[name][choice]
                    original = self.manifest()['images'][name][choice]['reference']
                    expected = prefix + '/' + original.rsplit('/', 1)[-1] if recipe['build'] or recipe['secretAdapter'] else original
                    self.assertEqual(reference, expected)
                    self.assertEqual(reference.split('@')[1], original.split('@')[1])

    def test_repository_override_rejects_invalid_prefixes(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN artifacts.validate_repository_prefix() runs.
        THEN repository override rejects invalid prefixes.
        """
        for prefix in ('https://host/team', 'user:password@host/team', 'host/team:latest',
                       'host/team@sha256:abc', 'host/team/', 'host:99999/team', '', '../team'):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                artifacts.validate_repository_prefix(prefix)

    def test_repository_override_does_not_install_old_registry_certificate(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN artifacts.pull_images() runs.
        THEN repository override does not install old registry certificate.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            manifest = self.manifest()
            manifest['developmentRegistry'] = {'endpoint': 'old.example.com:5001'}
            (root / 'release-manifest.json').write_text(json.dumps(manifest))
            self.config['image_repository_prefix'] = 'new.example.com:5001/team'
            with patch('scripts.deployment.registry_trust.trust_bundle_registry') as trust:
                artifacts.pull_images(root, FakeDocker(), self.config, {'services': {'console': {}}})
                trust.assert_not_called()

    def test_selection_across_feature_and_gpu_combinations(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN artifacts.select_images() runs.
        THEN set() equals set() and selected['fastembed'] equals expected.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            for gpu, observability, native, mcp in itertools.product((False, True), repeat=4):
                config = copy.deepcopy(self.config)
                config['settings']['FASTEMBED_GPU_UUID'] = 'GPU-test' if gpu else ''
                names = [name for name in self.catalog
                         if (observability or name not in operations.OBSERVABILITY)
                         and (native or name not in operations.NATIVE)
                         and (mcp or not name.startswith('mcp'))]
                stack = {'services': {name: {} for name in names}}
                selected = artifacts.select_images(root, config, stack)
                self.assertEqual(set(selected), set(names))
                expected = self.manifest()['images']['fastembed']['gpu' if gpu else 'cpu']['reference']
                self.assertEqual(selected['fastembed'], expected)

    def test_installer_selects_only_requested_docling_audio_and_embedding_variants(self):
        """GIVEN a release with both device variants and optional audio,
        WHEN Setup resolves the services for each independent device and audio choice,
        THEN the pull plan contains exactly the matching parser and embedding digests
        and includes the matching audio digest only if requested.
        """
        from tests.test_swarm_deploy import configuration

        images = self.manifest()['images']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            for docling, embedding, audio in itertools.product(('cpu', 'gpu'), ('cpu', 'gpu'), (False, True)):
                with self.subTest(docling=docling, embedding=embedding, audio=audio):
                    config = configuration()
                    device = 'GPU-12345678-1234-1234-1234-123456789012'
                    config['settings'].update(DOCLING_GPU_UUID=device if docling == 'gpu' else '',
                                              FASTEMBED_GPU_UUID=device if embedding == 'gpu' else '',
                                              DOCLING_AUDIO_ENABLED=str(audio).lower())
                    stack, _, _ = operations.render(config)
                    selected = artifacts.select_images(root, config, stack)
                    expected = {'docling': images['docling'][docling]['reference'],
                                'fastembed': images['fastembed'][embedding]['reference']}
                    if audio:
                        expected['docling-audio'] = images['docling-audio'][docling]['reference']
                    self.assertEqual({k: v for k, v in selected.items() if k in
                                      ('docling', 'docling-audio', 'fastembed')}, expected)

    def test_release_commands_do_not_depend_on_ide_launcher(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN artifacts.select_images() runs.
        THEN service['command'] equals the expected value and any() is false.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            stack = {'services': copy.deepcopy(self.template['services'])}
            artifacts.select_images(root, self.config, stack)
            for name, module, port in [('console', 'console.main:app', '8010'), ('rokorag', 'app.main:app', '8000')]:
                service = stack['services'][name]
                self.assertEqual(service['command'], ['python', '-m', 'uvicorn', module, '--host', '0.0.0.0', '--port', port])
                self.assertFalse(any(key.startswith('PYCHARM_DEBUG_') for key in service['environment']))
                self.assertIn('scripts/pycharm_debug.py', self.template['services'][name]['command'])
            artifacts.select_images(root, self.config, stack)
            self.assertEqual(stack['services']['console']['command'][1:3], ['-m', 'uvicorn'])

    def test_incomplete_release_never_falls_back_to_build(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN operations.build_images() runs.
        THEN operations.DeploymentError is raised and docker.commands equals [].
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            data = self.manifest()
            del data['images']['fastembed']['cpu']
            (root / 'release-manifest.json').write_text(json.dumps(data))
            docker = FakeDocker()
            with patch.object(operations, 'ROOT', root), self.assertRaises(operations.DeploymentError):
                operations.build_images(docker, self.config, {'services': {'fastembed': {}}}, {})
            self.assertEqual(docker.commands, [])
            (root / 'release-manifest.json').unlink()
            with self.assertRaises(ValueError):
                artifacts.read_manifest(root)

    def test_custom_base_and_rebuild_rejected(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN self.fixture() runs.
        THEN the assertions verify custom base and rebuild rejected.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            self.config['settings']['DOCLING_CPU_IMAGE'] = 'custom:latest'
            with self.assertRaisesRegex(ValueError, 'custom'):
                artifacts.select_images(root, self.config, {'services': {'docling': {}}})
            with self.assertRaisesRegex(ValueError, 'rebuild'):
                artifacts.pull_images(root, FakeDocker(), self.config, {'services': {}}, rebuild=True)

    def test_release_branch_only_pulls_and_health_wrapper_is_idempotent(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN operations.build_images() runs.
        THEN release branch only pulls and health wrapper is idempotent.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            docker = FakeDocker()
            docker.inspect = lambda *args: None if len(docker.commands) == 0 else {'Os': 'linux', 'Architecture': 'amd64'}
            stack = {'services': {'rabbitmq': {'healthcheck': {'test': ['CMD-SHELL', 'check']}}}}
            with patch.object(operations, 'ROOT', root):
                operations.build_images(docker, self.config, stack, {})
                first = copy.deepcopy(stack)
                operations.build_images(docker, self.config, stack, {})
            self.assertEqual(first, stack)
            self.assertEqual([command[0] for command in docker.commands], ['pull'])

    def test_builder_deduplicates_and_publishes_adapters(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.build_images() runs.
        THEN result['indexing-worker'] equals result['scan-worker'] and
          result['fastembed']['cpu'] differs from result['fastembed']['gpu'].
        """
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory) / 'tree'
            tree.mkdir()
            copy_build_inputs(tree)
            launcher = tree / 'launcher'
            launcher.write_bytes(b'ELF')
            docker = FakeDocker()
            result = builder.build_images(tree, self.catalog, docker, 'example', 'v1', launcher)
            self.assertEqual(result['indexing-worker'], result['scan-worker'])
            self.assertNotEqual(result['fastembed']['cpu'], result['fastembed']['gpu'])
            self.assertTrue(any(command[0] == 'push' and command[1].endswith('-adapter') for command in docker.commands))
            for name, variants in result.items():
                self.assertEqual(set(variants), set(self.catalog[name]))
            wrapper = next((Path(directory) / 'wrappers').glob('*/Dockerfile')).read_text()
            self.assertIn('"original"', wrapper)
            self.assertIn('"serve"', wrapper)

    def test_zip_checksums_native_and_corruption(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN archive.getinfo() runs.
        THEN compress_type equals zipfile.ZIP_STORED and compress_type equals
          zipfile.ZIP_DEFLATED.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = root / 'payload'
            native = payload / 'native/win-x64/RokoRAG.Agent.Host.exe'
            native.parent.mkdir(parents=True)
            native.write_bytes(b'published native')
            manifest = self.manifest()
            manifest['native'] = {'runtime': 'win-x64', 'selfContained': True, 'executable': 'native/win-x64/RokoRAG.Agent.Host.exe'}
            images = payload / 'images/local-images.tar'
            images.parent.mkdir()
            images.write_bytes(b'image contents' * 100)
            manifest['imageArchive'] = {'path': 'images/local-images.tar', 'sha256': artifacts.file_checksum(images)}
            bundle = builder.package(payload, root / 'dist', 'v1', manifest)
            with zipfile.ZipFile(bundle) as archive:
                self.assertEqual(archive.getinfo('images/local-images.tar').compress_type, zipfile.ZIP_STORED)
                self.assertEqual(archive.getinfo(manifest['native']['executable']).compress_type, zipfile.ZIP_DEFLATED)
                self.assertEqual(archive.read('images/local-images.tar'), images.read_bytes())
                archive.extractall(root / 'installed')
            self.assertEqual(artifacts.native_path(root / 'installed').read_bytes(), b'published native')
            manifest['native']['selfContained'] = False
            (root / 'installed/release-manifest.json').write_text(json.dumps(manifest))
            self.assertEqual(artifacts.native_path(root / 'installed').read_bytes(), b'published native')
            native.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                artifacts.verify_files(payload)

    def test_config_path_is_relative_to_config_file(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN (ROOT.parent / 'win-native').resolve() runs.
        THEN config path is relative to config file.
        """
        config = builder.configuration(ROOT / 'build/build.json')
        self.assertEqual(config['nativeRepository'], (ROOT.parent / 'win-native').resolve())

    def test_registry_prefix_validation(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.image_repository_prefix() runs.
        THEN builder.image_repository_prefix() equals prefix and ValueError is raised.
        """
        for prefix in ('docker.io/my-org', 'registry.rokorag.test:5000/rokorag-dev',
                       'registry.example.com/team/modified_build', 'localhost:5000/dev',
                       '192.168.1.20:5000/team', 'examplehost:5000/dev'):
            with self.subTest(prefix=prefix):
                self.assertEqual(builder.image_repository_prefix(prefix), prefix)
        for prefix in (None, '', 'my-org', 'https://registry.test/team',
                       'registry.test/team:tag', 'registry.test/team@sha256:abc',
                       'user:password@registry.test/team', 'registry.test/',
                       'registry.test//team', 'registry.test/../team',
                       'registry.test/Team', 'registry.test:0/team',
                       'registry.test:65536/team', 'registry.test:abc/team',
                       'registry.test/team ', 'registry..test/team', 'examplehost/team'):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                builder.image_repository_prefix(prefix)

    def test_registry_destinations_preserved_through_publish_and_deploy(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN selected['fastembed'].startswith() runs.
        THEN selected['fastembed'].startswith() is true and len() equals 2.
        """
        for prefix in ('docker.io/my-org', 'registry.test:5000/dev', 'registry.example.com/team/product'):
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as directory:
                tree = Path(directory)
                self.fixture(tree)
                launcher = tree / 'launcher'
                launcher.write_bytes(b'ELF')
                docker = FakeDocker()
                recipes = {'fastembed': self.catalog['fastembed']}
                images = builder.build_images(tree, recipes, docker, prefix, 'v1', launcher)
                manifest = self.manifest()
                manifest['images'] = images
                (tree / 'release-manifest.json').write_text(json.dumps(manifest))
                for gpu in (False, True):
                    self.config['settings']['FASTEMBED_GPU_UUID'] = 'GPU-test' if gpu else ''
                    stack = {'services': {'fastembed': {}}}
                    selected = artifacts.select_images(tree, self.config, stack)
                    self.assertTrue(selected['fastembed'].startswith(prefix + '/rokorag-fastembed@sha256:'))
                pushes = [command[1] for command in docker.commands if command[0] == 'push']
                self.assertEqual(len(pushes), 2)
                self.assertTrue(all(tag.startswith(prefix + '/') for tag in pushes))

    def test_legacy_registry_config_has_migration_message(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN builder.configuration() runs.
        THEN legacy registry config has migration message.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'build.json'
            path.write_text(json.dumps({'nativeRepository': '../native', 'dockerHubNamespace': 'example'}))
            with self.assertRaisesRegex(ValueError, 'Replace dockerHubNamespace'):
                builder.configuration(path)

    def test_payload_has_native_and_setup_without_compiler_sources(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN is_file() runs.
        THEN payload has native and setup without compiler sources.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, native, payload = root / 'source', root / 'native', root / 'payload'
            for name in ('scripts', 'deployment', 'shared', 'app', 'rokorag', 'console'):
                (source / name).mkdir(parents=True)
            for name in ('pyproject.toml', 'uv.lock', 'rokorag.local.toml'):
                (source / name).write_text('fixture')
            (source / 'deployment/Dockerfile').write_text('FROM fixture')
            (source / 'deployment/launcher.go').write_text('compiler input')
            (source / 'scripts/helper.sh').write_bytes(b'#!/usr/bin/env bash\r\necho ready\r\n')
            (source / 'scripts/setup').mkdir()
            (source / 'scripts/setup/lifecycle_launchers.py').write_bytes(
                (ROOT / 'scripts/setup/lifecycle_launchers.py').read_bytes())
            native.mkdir()
            (native / 'RokoRAG.Agent.Host.exe').write_bytes(b'MZ')
            builder.stage_payload(source, native, payload)
            self.assertTrue((payload / 'native/win-x64/RokoRAG.Agent.Host.exe').is_file())
            self.assertIn('@PSBoundParameters', (payload / 'setup.ps1').read_text())
            self.assertTrue((payload / 'setup.sh').is_file())
            for action in ('start', 'stop', 'restart', 'reset'):
                self.assertTrue((payload / f'{action}.sh').is_file())
                self.assertTrue((payload / f'{action}.ps1').is_file())
            self.assertNotIn(b'\r', (payload / 'setup.sh').read_bytes())
            self.assertEqual((payload / 'scripts/helper.sh').read_bytes(), b'#!/usr/bin/env bash\necho ready\n')
            self.assertTrue((payload / 'restore.sh').is_file())
            if builder.os.name == 'posix':
                for script in payload.rglob('*.sh'):
                    self.assertEqual(script.stat().st_mode & 0o777, 0o755, str(script))
            self.assertFalse((payload / 'deployment/Dockerfile').exists())
            self.assertFalse((payload / 'deployment/launcher.go').exists())

    def test_split_keeps_image_archive_and_linux_runtime_out_of_native(self):
        """
        GIVEN the release bundle fixtures used by this case.
        WHEN (native / 'native/win-x64/agent.exe').exists() runs.
        THEN split keeps image archive and Linux runtime out of native.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload, native = root / 'docker', root / 'native'
            for name in ('native/win-x64/agent.exe', 'scripts/setup/windows.ps1',
                         'scripts/setup/runtime-security.cs', 'scripts/setup/unix-common.sh',
                         'shared/native_enrollment.py', 'images/local-images.tar',
                         'setup.ps1', 'setup.sh', '.release-bundle'):
                path = payload / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture')
            builder.split_native_payload(payload, native)
            self.assertTrue((native / 'native/win-x64/agent.exe').exists())
            self.assertTrue((native / 'scripts/setup/runtime-security.cs').exists())
            self.assertFalse((native / 'images').exists())
            self.assertFalse((native / 'shared').exists())
            self.assertFalse((payload / 'native').exists())
            self.assertFalse((payload / 'setup.ps1').exists())
            self.assertTrue((payload / 'images/local-images.tar').exists())
            self.assertTrue((payload / 'scripts/setup/unix-common.sh').exists())

    def test_push_failure_does_not_produce_image_catalog(self):
        """
        GIVEN the release bundle case configured with docker.
        WHEN builder.published_digest() runs.
        THEN push failure does not produce image catalog.
        """
        docker = FakeDocker()
        def fail(*args, **kwargs):
            raise RuntimeError('push failed')
        with patch.object(FakeDocker, '__call__', side_effect=fail), self.assertRaises(RuntimeError):
            builder.published_digest(docker, 'example/image:v1')

    def test_coordinator_builds_both_projects_and_packages_complete_catalog(self):
        """GIVEN matched sources WHEN building full and single-target releases
        THEN each archive carries the correct runtime, compatibility metadata
        and validation results, and a partial build preserves the other product.
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'build').mkdir()
            config = root / 'build/build.json'
            config.write_text(json.dumps({'nativeRepository': '../../native', 'imageRepositoryPrefix': 'registry.example.test:5000/team'}))
            commands = []
            def checkout(repository, commit, destination):
                destination.mkdir()
                if destination.name == 'desktop-source':
                    self.assertEqual(commit, 'a'*40)
                    (destination / 'VERSION').write_text('0.5.0')
                    return
                if destination.name == 'docs':
                    self.assertEqual(commit, 'a'*40)
                    (destination / 'reference').mkdir()
                    for name in ('START-HERE.md', 'how-can-i.md', 'reference/terms.md'):
                        (destination / name).write_text('# ' + name)
                    return
                if destination.name != 'app':
                    (destination / 'Directory.Build.props').write_text('<Project><PropertyGroup><Version>1.0.0</Version></PropertyGroup></Project>')
                    (destination / 'scripts').mkdir()
                    (destination / 'scripts/create-pairing-code.ps1').write_text('# recovery helper')
                    (destination / 'scripts/deregister-application.ps1').write_text('# de-registration helper')
                    return
                for name in ('scripts/deployment', 'deployment/swarm', 'shared', 'app', 'rokorag', 'console'):
                    (destination / name).mkdir(parents=True, exist_ok=True)
                copy_build_inputs(destination)
                (destination / 'scripts/deployment/release_artifacts.py').write_text('# release support')
                (destination / 'scripts/setup').mkdir()
                (destination / 'scripts/setup/lifecycle_launchers.py').write_bytes(
                    (ROOT / 'scripts/setup/lifecycle_launchers.py').read_bytes())
                migrations = destination / 'deployment/sql/migrations/admin'
                migrations.mkdir(parents=True)
                (migrations / '001_test.sql').write_text('-- migrate:up\nSELECT 1;\n-- migrate:down\n-- Forward-only.')
                (destination / 'scripts/deployment/registry_trust.py').write_text('# trust support')
                (destination / 'deployment/signoz').mkdir()
                (destination / 'deployment/swarm/stack.template.json').write_text(json.dumps(self.template))
                (destination / 'deployment/swarm/development.json').write_text(json.dumps(self.config))
                for name in ('pyproject.toml', 'uv.lock', 'rokorag.local.toml'):
                    (destination / name).write_text('fixture')
                (destination / 'pyproject.toml').write_text('[project]\nversion = "0.1.0"\n')
            def run(command, **kwargs):
                commands.append(command)
                if command[:2] == ['dotnet', 'publish']:
                    output = Path(command[command.index('-o') + 1])
                    output.mkdir()
                    for name in ('RokoRAG.Agent.Host.exe', 'RokoRAG.Agent.Host.dll',
                                 'RokoRAG.Agent.Host.deps.json', 'RokoRAG.Agent.Host.runtimeconfig.json'):
                        (output / name).write_bytes(b'published')
                if command[:2] in (['go', 'build'], ['go', 'test']):
                    Path(command[command.index('-o') + 1]).write_bytes(b'ELF')
            args = SimpleNamespace(config=config, version='v1', app_revision='HEAD', native_revision=None, plan=False, publish=True)
            archive = b'fixture monitoring archive'
            checksum = hashlib.sha256(archive).hexdigest()
            with patch('urllib.request.urlopen', return_value=io.BytesIO(archive)), \
                 patch.object(builder, 'HISTOGRAM_ARCHIVE_SHA256', checksum), \
                 patch.object(builder, 'ROOT', root), patch.object(builder, 'revision', side_effect=['a'*40, 'b'*40]), \
                 patch.object(builder, 'checkout', side_effect=checkout), patch.object(builder, 'run', side_effect=run), \
                 patch.object(builder, 'Docker', return_value=FakeDocker()), patch.object(builder, 'os', SimpleNamespace(name='nt', environ=builder.os.environ)):
                builder.build_release(args)
            with TarBundle(root / 'build/dist/rokorag-docker-v1-linux-amd64.tar') as bundle:
                self.assertTrue(bundle.read('setup.sh').startswith(b'#!/usr/bin/env bash\n'))
                self.assertNotIn(b'\r', bundle.read('setup.sh'))
                manifest = json.loads(bundle.read('release-manifest.json'))
                self.assertEqual(manifest['sources'], {'application': 'a'*40, 'native': 'b'*40})
                asset = 'deployment/signoz/histogram-quantile.tar.gz'
                self.assertEqual(bundle.read(asset), archive)
                self.assertEqual(manifest['files'][asset], checksum)
                self.assertEqual(manifest['compatibility'], {'nativeRelease': '1.0.0', 'deploymentProtocol': 3})
                self.assertEqual(manifest['sourceVersions'], {'application': '0.1.0', 'native': '1.0.0'})
                self.assertEqual(set(manifest['images']), set(self.catalog))
                self.assertNotIn('native/win-x64/coreclr.dll', bundle.namelist())
                self.assertNotIn('setup.ps1', bundle.namelist())
                self.assertEqual(manifest['artifact'], 'docker')
                self.assertIn(b'from commit ' + b'a' * 12, bundle.read('docs/rokorag-docs.md'))
            with zipfile.ZipFile(root / 'build/dist/rokorag-native-v1-win-x64.zip') as bundle:
                native_manifest = json.loads(bundle.read('release-manifest.json'))
                self.assertIs(native_manifest['native']['selfContained'], False)
                self.assertEqual(native_manifest['artifact'], 'native')
                self.assertEqual(native_manifest['compatibility'], manifest['compatibility'])
                self.assertEqual(native_manifest['images'], {})
                self.assertNotIn('imageArchive', native_manifest)
                self.assertNotIn('native/win-x64/coreclr.dll', bundle.namelist())
                self.assertIn('native/win-x64/RokoRAG.Agent.Host.dll', bundle.namelist())
                self.assertIn('setup.ps1', bundle.namelist())
                self.assertIn('uninstall.ps1', bundle.namelist())
                self.assertIn('clear-configuration-and-restart.ps1', bundle.namelist())
                self.assertIn('clear-configuration-and-restart.ps1', native_manifest['files'])
                self.assertNotIn('setup.sh', bundle.namelist())
                self.assertIn('scripts/create-pairing-code.ps1', bundle.namelist())
                self.assertIn('scripts/deregister-application.ps1', bundle.namelist())
            self.assertTrue(any(command[:2] == ['dotnet', 'test'] for command in commands))
            desktop_commands = [c for c in commands if c[:2] == ['go', 'build'] and c[-1] == './cmd/proxy']
            self.assertEqual(len(desktop_commands), 2)
            self.assertTrue(any(command[:2] == ['dotnet', 'publish'] and command[command.index('--self-contained') + 1] == 'false' for command in commands))
            self.assertFalse(any(str(arg).startswith('-p:InformationalVersion=') for command in commands for arg in command))
            config.write_text(json.dumps({'nativeRepository': '../../native', 'imageRepositoryPrefix': 'ghcr.io/context-b'}))
            args.version = 'v2'
            args.server_only = True
            commands.clear()
            certificate = '-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n'
            with patch.object(builder, 'ROOT', root), patch.object(builder, 'revision', side_effect=['a'*40, 'b'*40]), \
                 patch.object(builder, 'checkout', side_effect=checkout), patch.object(builder, 'run', side_effect=run), \
                 patch.object(builder, 'Docker', return_value=FakeDocker()), patch.object(builder, 'os', SimpleNamespace(name='nt', environ=builder.os.environ)), \
                 patch.dict(builder.os.environ, {'ROKORAG_IMAGE_REPOSITORY': 'images.test/dev'}):
                builder.build_release(args)
            with TarBundle(root / 'build/dist/rokorag-docker-v2-linux-amd64.tar') as bundle:
                server_manifest = json.loads(bundle.read('release-manifest.json'))
                self.assertEqual(server_manifest['compatibility']['nativeRelease'], '1.0.0')
                self.assertEqual(server_manifest['validation']['nativeTests'], 'not-run')
            self.assertFalse(any(command[0] == 'dotnet' for command in commands))
            self.assertTrue((root / 'build/dist/rokorag-native-v1-win-x64.zip').exists())
            self.assertFalse((root / 'build/dist/rokorag-native-v2-win-x64.zip').exists())
            self.assertEqual(server_manifest['imageDelivery'], 'registry-v1')
            self.assertNotIn('imageArchive', server_manifest)
            self.assertNotIn('images.test', json.dumps(server_manifest))
            docker_zip = root / 'build/dist/rokorag-docker-v2-linux-amd64.tar'
            previous_docker = docker_zip.read_bytes()
            config.write_text(json.dumps({'nativeRepository': '../../native', 'imageRepositoryPrefix': None, 'bundleImages': True}))
            args.version = 'native-test'
            args.server_only = False
            args.native_only = True
            commands.clear()
            with patch.object(builder, 'ROOT', root), patch.object(builder, 'revision', side_effect=['a'*40, 'b'*40]), \
                 patch.object(builder, 'checkout', side_effect=checkout), patch.object(builder, 'run', side_effect=run), \
                 patch.object(builder, 'Docker', side_effect=AssertionError('Native build must not use Docker')), \
                 patch.object(builder, 'catalog', side_effect=AssertionError('Native build must not read Docker recipes')), \
                 patch.object(builder, 'os', SimpleNamespace(name='nt', environ=builder.os.environ)):
                builder.build_release(args)
            self.assertTrue(any(command[:2] == ['dotnet', 'publish']
                                and command[command.index('--self-contained') + 1] == 'false' for command in commands))
            self.assertEqual(docker_zip.read_bytes(), previous_docker)
            self.assertTrue(docker_zip.with_suffix('.tar.sha256').exists())
            self.assertFalse((root / 'build/dist/rokorag-native-v2-win-x64.zip').exists())
            self.assertFalse(any(command[0] == 'go' for command in commands))
            self.assertTrue(any(command[:2] == ['dotnet', 'test'] for command in commands))
            with zipfile.ZipFile(root / 'build/dist/rokorag-native-native-test-win-x64.zip') as bundle:
                self.assertIn('setup.ps1', bundle.namelist())
                self.assertNotIn('native/win-x64/coreclr.dll', bundle.namelist())
                self.assertIn('native/win-x64/RokoRAG.Agent.Host.dll', bundle.namelist())
                native_manifest = json.loads(bundle.read('release-manifest.json'))
                self.assertIs(native_manifest['native']['selfContained'], False)
                self.assertEqual(native_manifest['validation']['launcherTests'], 'not-run')
                self.assertNotIn('imageArchive', native_manifest)
