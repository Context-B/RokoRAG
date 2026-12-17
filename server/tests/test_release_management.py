"""Exercise release publication and recovery through unittest and a simulated GitHub journal.

Tests create local temporary workspaces and mock external publication operations.
"""
import copy
from contextlib import contextmanager
import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

BUILD = Path(__file__).resolve().parents[1] / 'build/scripts'
sys.path.insert(0, str(BUILD))
spec = importlib.util.spec_from_file_location('release_management', BUILD / 'manage_release.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
REPO = 'Context-B/RokoRAG'
DIGEST = 'sha256:' + 'a' * 64
IMAGE = {'repository': 'ghcr.io/context-b/rokorag-console', 'digest': DIGEST,
         'managed': True, 'tag': 'content-abc', 'platform': 'linux/amd64'}


def manifest(tag='v0.1.0', images=None):
    return {'schemaVersion': 1, 'repository': REPO, 'tag': tag,
            'images': copy.deepcopy([IMAGE] if images is None else images),
            'assets': [{'name': 'installer.tar', 'sha256': 'b' * 64, 'size': 100}]}


class FakeGitHub:
    repository = REPO
    base = 'repos/' + REPO

    def __init__(self, manifests):
        self.documents = {v['tag']: v for v in manifests}
        self.journal = {}
        self.calls = []
        self.tags = ['content-abc']
        self.failure = False
        self.locked = False

    @contextmanager
    def lock(self):
        if self.locked:
            raise RuntimeError('locked')
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def releases(self):
        return [{'id': tag, 'tag_name': tag, 'assets': [], 'draft': False} for tag in self.documents]

    def check_tag(self, tag, commit):
        pass

    def asset(self, release):
        return m.validate_manifest(self.documents[release['tag_name']], REPO, release['tag_name'])

    def state(self):
        return copy.deepcopy(self.journal)

    def save(self, tag, value):
        self.journal[tag] = copy.deepcopy(value)

    def pages(self, endpoint):
        return [{'id': 42, 'name': DIGEST, 'metadata': {'container': {'tags': self.tags}}}]

    def api(self, endpoint, method='GET', body=None):
        self.calls.append((endpoint, method))
        if endpoint.startswith('users/'):
            return {'type': 'Organization'}
        if method == 'DELETE' and '/releases/' in endpoint:
            del self.documents[endpoint.rsplit('/', 1)[1]]
        if method == 'DELETE' and '/versions/' in endpoint and self.failure:
            raise RuntimeError('API unavailable')


class ReleaseManagementTests(unittest.TestCase):
    def test_default_release_notes_explain_downloads_and_private_testing(self):
        """
        GIVEN a release whose Windows Setup EXE may be attached separately.
        WHEN the publisher generates installation guidance.
        THEN each deployment lists its own files and only drafts carry the private notice.
        """
        args = self.tagged_args('.')
        args.private = True
        notes = m.release_notes(args)
        self.assertIn('Private testing draft', notes)
        windows, separate = notes.split('### WSLC + Win')[1].split('### Docker/Linux + Win')
        self.assertIn('only if the release includes', windows)
        self.assertIn('RokoRAG-Setup-<version>.exe.sha256', windows)
        self.assertNotIn('RokoRAG-Setup-', separate)
        for archive in ('rokorag-native-v0.1.0-win-x64.zip', 'rokorag-docker-v0.1.0-linux-amd64.tar'):
            self.assertNotIn(archive, windows)
            self.assertIn(f'`{archive}`', separate)
            self.assertIn(f'`{archive}.sha256`', separate)
        self.assertIn('not installation bundles', notes)
        self.assertIn('sudo bash ./setup.sh', notes)
        args.private = False
        self.assertNotIn('Private testing draft', m.release_notes(args))

    def test_custom_release_notes_are_preserved(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.release_notes() runs.
        THEN custom release notes are preserved.
        """
        with tempfile.TemporaryDirectory() as temp:
            args = self.tagged_args(temp)
            args.notes = Path(temp) / 'notes.txt'
            args.notes.write_text('Custom instructions\n', encoding='utf-8')
            self.assertEqual(m.release_notes(args), 'Custom instructions\n')

    def test_cleanup_removes_readonly_git_pack_files(self):
        """
        GIVEN the release management case configured with workspace and packed.
        WHEN m.cleanup_workspace() runs.
        THEN cleanup removes readonly git pack files.
        """
        workspace = Path(tempfile.mkdtemp(prefix='rokorag-tagged-release-')).resolve()
        packed = workspace / 'application/.git/objects/pack/test.idx'
        packed.parent.mkdir(parents=True)
        packed.write_bytes(b'pack index')
        packed.chmod(m.stat.S_IREAD)
        try:
            self.assertTrue(m.cleanup_workspace(workspace))
            self.assertFalse(workspace.exists())
        finally:
            if packed.exists():
                packed.chmod(m.stat.S_IWRITE)
            if workspace.exists():
                m.shutil.rmtree(workspace)

    def test_cleanup_failure_is_warning_not_publication_failure(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.cleanup_workspace() runs.
        THEN cleanup failure is warning not publication failure.
        """
        with tempfile.TemporaryDirectory(prefix='rokorag-tagged-release-') as temp:
            with patch.object(m.shutil, 'rmtree', side_effect=PermissionError('file in use')), \
                 patch('sys.stderr', new_callable=io.StringIO) as output:
                self.assertFalse(m.cleanup_workspace(Path(temp)))
            self.assertIn('No rebuild or upload retry is needed', output.getvalue())

    def test_cleanup_refuses_paths_outside_release_temp_directory(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.cleanup_workspace() runs.
        THEN remove receives no calls.
        """
        with patch.object(m.shutil, 'rmtree') as remove:
            with self.assertRaisesRegex(ValueError, 'unexpected temporary workspace'):
                m.cleanup_workspace(Path.cwd())
            remove.assert_not_called()

    def test_bifrost_package_uses_implementation_name_not_compatibility_alias(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.managed_package() runs.
        THEN bifrost package uses implementation name not compatibility alias.
        """
        self.assertEqual(m.managed_package('bifrost', {'build': {'dockerfile': 'deployment/Dockerfile.bifrost'}}),
                         'rokorag-bifrost')
        self.assertEqual(m.managed_package('litellm', {'build': {'dockerfile': 'deployment/Dockerfile.bifrost'}}),
                         'rokorag-bifrost')
        self.assertEqual(m.managed_package('litellm', {'build': None}), 'rokorag-litellm')
        self.assertEqual(m.managed_package('console', {'build': True}), 'rokorag-console')

    def test_bifrost_promotion_retains_service_alias_and_publishes_bifrost_package(self):
        """
        GIVEN the release management case configured with recipe and doc.
        WHEN m.promote() runs.
        THEN bifrost promotion retains service alias and publishes bifrost package.
        """
        recipe = {'build': {'dockerfile': 'deployment/Dockerfile.bifrost'}, 'secretAdapter': True}
        doc = {'images': {'litellm': {'default': {'reference': 'local/bifrost:test', 'imageId': DIGEST,
                                                'recipeHash': m.fingerprint(recipe)}}}}
        descriptor = {'Descriptor': {'digest': 'sha256:' + 'c' * 64},
                      'SchemaV2Manifest': {'config': {'digest': DIGEST}}}
        with patch.object(m, 'catalog', return_value={'litellm': {'default': recipe}}), \
             patch.object(m, 'image_info', return_value={'Id': DIGEST, 'Os': 'linux', 'Architecture': 'amd64'}), \
             patch.object(m, 'run', return_value=json.dumps(descriptor)), patch.object(m, 'push_image') as push:
            result = m.promote(Path('.'), doc, 'context-b', private=True)
        self.assertEqual(result[0]['service'], 'litellm')
        self.assertEqual(result[0]['repository'], 'ghcr.io/context-b/rokorag-bifrost')
        self.assertTrue(push.call_args.args[0].startswith('ghcr.io/context-b/rokorag-bifrost:'))

    def attested_index(self):
        return {'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.index.v1+json', 'manifests': [
            {'digest': 'sha256:' + 'a' * 64, 'platform': {'os': 'linux', 'architecture': 'amd64'}},
            {'digest': 'sha256:' + 'b' * 64, 'platform': {'os': 'unknown', 'architecture': 'unknown'},
             'annotations': {'vnd.docker.reference.type': 'attestation-manifest',
                             'vnd.docker.reference.digest': 'sha256:' + 'a' * 64}}]}

    def test_attested_single_platform_index_matches_tested_containerd_identity(self):
        """
        GIVEN the release management case configured with raw and digest.
        WHEN m.uploaded_digest() runs.
        THEN attested single platform index matches tested containerd identity.
        """
        raw = json.dumps(self.attested_index()).encode()
        digest = 'sha256:' + m.hashlib.sha256(raw).hexdigest()
        info = {'Id': digest, 'Descriptor': {'digest': digest, 'mediaType': 'application/vnd.oci.image.index.v1+json'}}
        with patch.object(m, 'launch', return_value=SimpleNamespace(returncode=0, stdout=raw)):
            self.assertEqual(m.uploaded_digest('ghcr.io/test/image:tag', info, []), digest)
            with self.assertRaisesRegex(ValueError, 'differs from the tested image'):
                m.uploaded_digest('ghcr.io/test/image:tag', {**info, 'Id': DIGEST}, [])

    def test_index_rejects_additional_platforms_or_unrelated_attestations(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN self.attested_index() runs.
        THEN index rejects additional platforms or unrelated attestations.
        """
        for kind in ('second-platform', 'wrong-subject', 'empty'):
            index = self.attested_index()
            if kind == 'second-platform':
                index['manifests'].append({'digest': DIGEST, 'platform': {'os': 'linux', 'architecture': 'arm64'}})
            elif kind == 'wrong-subject':
                index['manifests'][1]['annotations']['vnd.docker.reference.digest'] = 'sha256:' + 'c' * 64
            else:
                index['manifests'] = []
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                m.single_platform_index(index)

    def test_containerd_single_manifest_identity_is_not_compared_to_config_digest(self):
        """
        GIVEN the release management case configured with info and details.
        WHEN m.uploaded_digest() runs.
        THEN containerd single manifest identity is not compared to config digest.
        """
        info = {'Id': DIGEST, 'Descriptor': {'digest': DIGEST}}
        details = {'Descriptor': {'digest': DIGEST}, 'OCIManifest': {'config': {'digest': 'sha256:' + 'b' * 64}}}
        self.assertEqual(m.uploaded_digest('image', info, details), DIGEST)

    def test_removal_accepts_recorded_single_platform_index_with_attestations(self):
        """
        GIVEN release management with attestations.
        WHEN any() runs.
        THEN removal accepts recorded single platform index with attestations.
        """
        with patch.object(m, 'run', return_value=json.dumps(self.attested_index())):
            github = FakeGitHub([manifest()])
            m.remove(self.args(), github)
            self.assertTrue(any('/versions/42' in endpoint and method == 'DELETE' for endpoint, method in github.calls))

    def test_push_retries_timeout_then_succeeds(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.push_image() runs.
        THEN push retries timeout then succeeds.
        """
        with patch.object(m, 'run', side_effect=[RuntimeError('timeout awaiting response headers'), '']) as run, \
             patch.object(m.time, 'sleep') as sleep:
            m.push_image('ghcr.io/context-b/rokorag-test:content-abc')
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_push_retry_is_bounded_and_does_not_retry_denials(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.push_image() runs.
        THEN push retry is bounded and does not retry denials.
        """
        for message, attempts in [('connection reset', 4), ('denied', 1), ('unknown failure', 1),
                                  ('unauthorized: authentication required', 1), ('forbidden', 1),
                                  ('docker failed: error from registry: denied\ndenied', 2)]:
            with self.subTest(message=message), \
                 patch.object(m, 'run', side_effect=RuntimeError(message)) as run, patch.object(m.time, 'sleep'):
                with self.assertRaisesRegex(RuntimeError, 'Image upload failed for'):
                    m.push_image('ghcr.io/context-b/rokorag-test:content-abc')
                self.assertEqual(run.call_count, attempts)

    def test_bare_registry_denial_retries_once_and_recovers(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.push_image() runs.
        THEN bare registry denial retries once and recovers.
        """
        with patch.object(m, 'run', side_effect=[RuntimeError('docker failed: error from registry: denied\ndenied'), '']) as run, \
             patch.object(m.time, 'sleep') as sleep:
            m.push_image('ghcr.io/context-b/rokorag-test:content-abc')
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_resume_uses_journal_workspace_without_building(self):
        """
        GIVEN an older journal containing an absolute build path.
        WHEN publication resumes and saves the workspace again.
        THEN the folder name alone supports another retry without exposing the user profile.
        """
        with tempfile.TemporaryDirectory(prefix='rokorag-tagged-release-') as temp:
            workspace = Path(temp).resolve()
            (workspace / 'application/server/build/dist').mkdir(parents=True)
            args = self.tagged_args('.')
            args.resume = True
            tags = {name: self.remote(REPO, args.tag) for name in ('application', 'native')}
            github = FakeGitHub([])
            github.journal[args.tag] = {'tag': args.tag, 'operation': 'publish', 'remoteTags': tags,
                'sources': {name: value['commit'] for name, value in tags.items()},
                'preparedChecksums': {'native': 'a', 'docker': 'b'}, 'workspace': str(workspace)}
            with patch.object(m, 'resolve_tag', side_effect=self.remote), patch.object(m, 'preflight'), \
                 patch.object(m, 'build_tagged') as build, patch.object(m, 'publish_built') as publish, \
                 patch.object(m.shutil, 'rmtree'):
                m.publish(args, github)
            build.assert_not_called()
            publish.assert_called_once()
            self.assertEqual(args.directory, workspace / 'application/server/build/dist')
            self.assertEqual(github.journal[args.tag]['preparedChecksums'], {'native': 'a', 'docker': 'b'})
            self.assertEqual(github.journal[args.tag]['workspace'], workspace.name)
            self.assertEqual(m.resume_workspace(github.journal[args.tag], args), workspace)

    def test_resume_rejects_missing_unrecorded_or_wrong_workspace(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.resume_workspace() runs.
        THEN resume rejects missing unrecorded or wrong workspace.
        """
        args = self.tagged_args('.')
        args.remote_tags, args.sources = {}, {}
        for previous in [None, {}, {'operation': 'publish', 'remoteTags': {}, 'sources': {},
                                    'preparedChecksums': {'native': 'a', 'docker': 'b'}, 'workspace': str(Path.cwd())}]:
            with self.subTest(previous=previous), self.assertRaises(ValueError):
                m.resume_workspace(previous, args)

    def test_resume_rejects_changed_archive_checksums_before_promotion(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN self.tagged_args() runs.
        THEN resume rejects changed archive checksums before promotion.
        """
        args = self.tagged_args('.')
        args.resume = True
        args.directory = Path('.')
        args.sources = {'application': 'abc'}
        pair = {'docker': (Path('.'), {'sourceMode': 'committed', 'sources': args.sources}, 'changed'),
                'native': (Path('.'), {}, 'native')}
        github = FakeGitHub([])
        github.journal[args.tag] = {'tag': args.tag, 'preparedChecksums': {'docker': 'original', 'native': 'native'}}
        with patch.object(m, 'prepared', return_value=pair), patch.object(m, 'promote') as promote:
            with self.assertRaisesRegex(ValueError, 'checksums differ'):
                m.publish_built(args, github)
            promote.assert_not_called()

    def test_missing_tools_are_reported_with_installation_help(self):
        """
        GIVEN release management with installation help.
        WHEN str() runs.
        THEN missing tools are reported with installation help.
        """
        with patch.object(m.shutil, 'which', side_effect=lambda tool: None if tool in {'gh', 'docker'} else tool):
            with self.assertRaises(RuntimeError) as error:
                m.check_prerequisites('publish')
        self.assertIn("'gh'", str(error.exception))
        self.assertIn('winget install --id GitHub.cli --exact', str(error.exception))
        self.assertIn('gh auth login', str(error.exception))
        self.assertIn("'docker'", str(error.exception))

    def test_preview_and_audit_do_not_require_build_tools(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.check_prerequisites() runs.
        THEN the assertions verify preview and audit do not require build tools.
        """
        with patch.object(m.shutil, 'which', side_effect=lambda tool: tool if tool == 'gh' else None):
            m.check_prerequisites('publish', True)
            m.check_prerequisites('remove', True)
            m.check_prerequisites('audit')

    def test_launch_failure_names_executable_without_exposing_arguments(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.run() runs.
        THEN RuntimeError is raised and "'gh'" appears in str().
        """
        with patch.object(m.subprocess, 'run', side_effect=FileNotFoundError(2, 'not found')):
            with self.assertRaises(RuntimeError) as error:
                m.run('gh', 'sensitive-argument')
        self.assertIn("'gh'", str(error.exception))
        self.assertNotIn('sensitive-argument', str(error.exception))

    def test_missing_working_directory_is_not_reported_as_missing_tool(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.run() runs.
        THEN missing working directory is not reported as missing tool.
        """
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, 'working directory does not exist'):
                m.run('git', cwd=Path(temp) / 'missing')

    def test_other_launch_error_identifies_executable(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.launch() runs.
        THEN the assertions verify other launch error identifies executable.
        """
        with patch.object(m.subprocess, 'run', side_effect=PermissionError('access denied')):
            with self.assertRaisesRegex(RuntimeError, "Could not launch executable 'uv'"):
                m.launch(['uv', 'run'])

    def args(self, preview=False):
        return SimpleNamespace(tag='v0.1.0', repository=REPO, preview=preview)

    def test_shared_digest_is_retained(self):
        """
        GIVEN the release management case configured with target and other.
        WHEN m.exclusive_images() runs.
        THEN shared digest is retained.
        """
        target = manifest()
        other = manifest('v0.2.0')
        self.assertEqual(m.exclusive_images(target, [other]), {})

    def test_upstream_is_never_deleted(self):
        """
        GIVEN the release management case configured with image.
        WHEN m.exclusive_images() runs.
        THEN upstream is never deleted.
        """
        image = {**IMAGE, 'repository': 'docker.io/library/postgres', 'managed': False}
        self.assertEqual(m.exclusive_images(manifest(images=[image]), []), {})

    def test_manifest_rejects_unowned_registry_and_wrong_release(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN manifest() runs.
        THEN manifest rejects unowned registry and wrong release.
        """
        for value in [manifest(images=[{**IMAGE, 'repository': 'ghcr.io/elsewhere/rokorag-console'}]),
                      manifest('different'), manifest(images=[{**IMAGE, 'digest': 'latest'}])]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                m.validate_manifest(value, REPO, 'v0.1.0')

    @patch.object(m, 'run', return_value='{"schemaVersion": 2}')
    def test_remove_retires_release_then_exclusive_version(self, _):
        """
        GIVEN the release management case configured with github.
        WHEN self.args() runs.
        THEN '/releases/' appears in deletes[0] and '/versions/' appears in deletes[1].
        """
        github = FakeGitHub([manifest()])
        m.remove(self.args(), github)
        deletes = [p for p, method in github.calls if method == 'DELETE']
        self.assertIn('/releases/', deletes[0])
        self.assertIn('/versions/', deletes[1])
        self.assertEqual(github.journal['v0.1.0']['status'], 'complete')
        self.assertFalse(github.locked)

    def test_remove_preserves_shared_and_upstream_images(self):
        """
        GIVEN the release management case configured with github.
        WHEN any() runs.
        THEN remove preserves shared and upstream images.
        """
        github = FakeGitHub([manifest(), manifest('v0.2.0')])
        m.remove(self.args(), github)
        self.assertFalse(any('/versions/' in p for p, method in github.calls if method == 'DELETE'))

    def test_preview_does_not_mutate(self):
        """
        GIVEN the release management case configured with github.
        WHEN self.args() runs.
        THEN preview does not mutate.
        """
        github = FakeGitHub([manifest()])
        m.remove(self.args(True), github)
        self.assertEqual(github.calls, [])
        self.assertEqual(github.journal, {})

    def test_bad_retained_manifest_blocks_release_deletion(self):
        """
        GIVEN the release management case configured with invalid.
        WHEN manifest() runs.
        THEN bad retained manifest blocks release deletion.
        """
        invalid = manifest('v0.2.0')
        invalid['schemaVersion'] = 99
        github = FakeGitHub([manifest(), invalid])
        with self.assertRaises(ValueError):
            m.remove(self.args(), github)
        self.assertEqual(github.calls, [])

    def test_pending_publish_blocks_removal(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN manifest() runs.
        THEN pending publish blocks removal.
        """
        github = FakeGitHub([manifest()])
        github.journal['other'] = {'tag': 'other', 'operation': 'publish', 'status': 'pending'}
        with self.assertRaises(ValueError):
            m.remove(self.args(), github)
        self.assertEqual(github.calls, [])

    @patch.object(m, 'run', return_value='{"schemaVersion": 2}')
    def test_failed_cleanup_resumes_from_journal_after_release_gone(self, _):
        """
        GIVEN the release management fixtures used by this case.
        WHEN manifest() runs.
        THEN RuntimeError is raised and github.documents is false.
        """
        github = FakeGitHub([manifest()])
        github.failure = True
        with self.assertRaises(RuntimeError):
            m.remove(self.args(), github)
        self.assertFalse(github.documents)
        self.assertEqual(github.journal['v0.1.0']['status'], 'pending')
        github.failure = False
        m.remove(self.args(), github)
        self.assertEqual(github.journal['v0.1.0']['status'], 'complete')

    def test_extra_tags_preserve_version(self):
        """
        GIVEN the release management case configured with github.
        WHEN any() runs.
        THEN any() is false.
        """
        github = FakeGitHub([manifest()])
        github.tags.append('another-consumer')
        m.remove(self.args(), github)
        self.assertFalse(any('/versions/' in p for p, method in github.calls if method == 'DELETE'))

    @patch.object(m, 'run', return_value='{"manifests": []}')
    def test_unexpected_index_blocks_package_deletion(self, _):
        """
        GIVEN the release management fixtures used by this case.
        WHEN manifest() runs.
        THEN unexpected index blocks package deletion.
        """
        github = FakeGitHub([manifest()])
        with self.assertRaises(ValueError):
            m.remove(self.args(), github)
        self.assertEqual(github.journal['v0.1.0']['status'], 'pending')

    def test_paginated_api_is_flattened(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.GitHub(REPO).pages() runs.
        THEN paginated API is flattened.
        """
        with patch.object(m, 'run', return_value='[[{"id":1}],[{"id":2}]]') as run:
            self.assertEqual(m.GitHub(REPO).pages('endpoint'), [{'id': 1}, {'id': 2}])
            self.assertIn('--paginate', run.call_args.args)

    def test_archive_traversal_and_links_rejected(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN tar.addfile() runs.
        THEN ValueError is raised.
        """
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, link in [('../outside', False), ('link', True)]:
                archive = root / 'bad.tar'
                with tarfile.open(archive, 'w') as tar:
                    entry = tarfile.TarInfo(name)
                    if link:
                        entry.type = tarfile.SYMTYPE
                        entry.linkname = '/etc/passwd'
                    tar.addfile(entry)
                with self.assertRaises(ValueError):
                    m.extract(archive, root / 'payload')

    def test_prepared_pair_checks_sources_and_archive_checksums(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.prepared() runs.
        THEN pair['docker'][1]['sources'] equals {'application': 'abc'}.
        """
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / 'dist'
            for kind in ('native', 'docker'):
                payload = root / kind
                payload.mkdir()
                (payload / 'test.txt').write_text('tested bytes')
                doc = {'schemaVersion': 1, 'artifact': kind, 'version': 'test', 'sources': {'application': 'abc'},
                       'platform': 'linux/amd64', 'images': {}}
                m.package(payload, output, 'test', doc)
            work = root / 'work'
            work.mkdir()
            pair = m.prepared(output, work)
            self.assertEqual(pair['docker'][1]['sources'], {'application': 'abc'})
            archive = next(output.glob('*.zip'))
            archive.write_bytes(archive.read_bytes() + b'changed')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                m.prepared(output, root / 'work2')

    @patch.object(m, 'catalog')
    def test_missing_variant_is_rejected_before_pushing(self, catalog):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.promote() runs.
        THEN missing variant is rejected before pushing.
        """
        catalog.return_value = {'console': {'default': {}}}
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            m.promote(Path('.'), {'images': {}}, 'context-b')

    def test_lock_ref_is_atomic_and_released_on_error(self):
        """
        GIVEN the release management case configured with github and responses.
        WHEN github.lock() runs.
        THEN lock ref is atomic and released on error.
        """
        github = m.GitHub(REPO)
        responses = [{'default_branch': 'main'}, {'object': {'sha': 'head'}}, {'tree': {'sha': 'tree'}},
                     {'sha': 'lock'}, {}, {'object': {'sha': 'lock'}}, None]
        with patch.object(github, 'api', side_effect=responses) as api:
            with self.assertRaisesRegex(RuntimeError, 'test failure'):
                with github.lock():
                    raise RuntimeError('test failure')
            self.assertEqual(api.call_args.args[1], 'DELETE')

    def test_publication_upload_failure_leaves_draft_and_retry_publishes(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN kwargs.get() runs.
        THEN github.release['draft'] is true and github.journal[args.tag]['status']
          equals 'pending'.
        """
        class Publisher(FakeGitHub):
            def __init__(self):
                super().__init__([])
                self.release = None
                self.uploads = {}
                self.fail_upload = True

            def releases(self):
                return [self.release] if self.release else []

            def upload(self, tag, path):
                if self.fail_upload:
                    raise RuntimeError('upload interrupted')
                self.uploads[path.name] = path.read_bytes()

            def asset(self, release):
                return json.loads(self.uploads[m.ASSET])

            def api(self, endpoint, method='GET', body=None):
                if endpoint.endswith('/releases') and method == 'POST':
                    self.release = {'id': 1, 'tag_name': body['tag_name'], 'draft': True, 'assets': []}
                elif method == 'PATCH':
                    self.release.update(body)
                elif method == 'GET':
                    self.release['assets'] = [{'name': name, 'size': len(data),
                        'digest': 'sha256:' + m.hashlib.sha256(data).hexdigest()} for name, data in self.uploads.items()]
                return self.release

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'rokorag-native-tested.zip').write_bytes(b'tested native zip')
            payload = root / 'docker'
            payload.mkdir()
            doc = {'schemaVersion': 1, 'artifact': 'docker', 'version': 'tested', 'sources': {'application': 'abc'},
                   'sourceMode': 'committed', 'platform': 'linux/amd64', 'images': {}, 'files': {}}
            pair = {'docker': (payload, doc, 'd' * 64), 'native': (root, {}, 'e' * 64)}
            args = SimpleNamespace(directory=root, tag='v0.1.0', repository=REPO, preview=False,
                                   notes=None, stable=False, output=root / 'published', sources={'application': 'abc'},
                                   remote_tags={}, verify_tags=lambda: None)
            github = Publisher()
            def promote(*args, **kwargs):
                if kwargs.get('progress'):
                    kwargs['progress']([IMAGE])
                return [IMAGE]
            with patch.object(m, 'prepared', return_value=pair), patch.object(m, 'promote', side_effect=promote):
                (payload / 'release-manifest.json').write_text('{}')
                with self.assertRaisesRegex(RuntimeError, 'upload interrupted'):
                    m.publish_built(args, github)
                self.assertTrue(github.release['draft'])
                self.assertEqual(github.journal[args.tag]['status'], 'pending')
                github.fail_upload = False
                args.verify_tags = lambda: (_ for _ in ()).throw(ValueError('tag moved before publication'))
                (payload / 'release-manifest.json').write_text('{}')
                with self.assertRaisesRegex(ValueError, 'tag moved'):
                    m.publish_built(args, github)
                self.assertTrue(github.release['draft'])
                args.verify_tags = lambda: None
                args.private = True
                (payload / 'release-manifest.json').write_text('{}')
                m.publish_built(args, github)
                self.assertTrue(github.release['draft'])
                self.assertEqual(github.journal[args.tag]['status'], 'complete')
                args.private = False
                (payload / 'release-manifest.json').write_text('{}')
                m.publish_built(args, github)
                self.assertFalse(github.release['draft'])
                self.assertEqual(github.journal[args.tag]['status'], 'complete')
                self.assertEqual(github.uploads['rokorag-native-v0.1.0-win-x64.zip'], b'tested native zip')
                m.publish_built(args, github)  # Same prepared build is idempotent.
                changed = copy.deepcopy(pair)
                changed['native'] = (root, {}, 'f' * 64)
                with patch.object(m, 'prepared', return_value=changed), self.assertRaisesRegex(ValueError, 'Published release differs'):
                    m.publish_built(args, github)

    def test_promotion_keeps_image_identity_and_checks_anonymous_access(self):
        """
        GIVEN the release management case configured with recipe and doc.
        WHEN m.promote() runs.
        THEN promotion keeps image identity and checks anonymous access.
        """
        recipe = {'build': {'dockerfile': 'example'}, 'secretAdapter': False}
        doc = {'images': {'console': {'default': {'reference': 'local/image:test', 'imageId': DIGEST,
                                                  'recipeHash': m.fingerprint(recipe)}}}}
        descriptor = {'Descriptor': {'digest': 'sha256:' + 'c' * 64}, 'SchemaV2Manifest': {'config': {'digest': DIGEST}}}
        with patch.object(m, 'catalog', return_value={'console': {'default': recipe}}), \
             patch.object(m, 'image_info', return_value={'Id': DIGEST, 'Os': 'linux', 'Architecture': 'amd64'}), \
             patch.object(m, 'run', return_value=json.dumps(descriptor)) as run, \
             patch.object(m, 'public_manifest') as public:
            result = m.promote(Path('.'), doc, 'context-b')
        self.assertEqual(result[0]['digest'], 'sha256:' + 'c' * 64)
        self.assertIn(DIGEST, run.call_args_list[0].args)
        public.assert_called_once_with(doc['images']['console']['default']['reference'])

    def test_wrong_local_image_is_rejected_before_push(self):
        """
        GIVEN the release management case configured with recipe and doc.
        WHEN m.fingerprint() runs.
        THEN wrong local image is rejected before push.
        """
        recipe = {'build': {}, 'secretAdapter': True}
        doc = {'images': {'console': {'default': {'reference': 'local/image:test', 'imageId': 'sha256:' + 'f' * 64,
                                                  'recipeHash': m.fingerprint(recipe)}}}}
        with patch.object(m, 'catalog', return_value={'console': {'default': recipe}}), \
             patch.object(m, 'image_info', return_value={'Id': DIGEST, 'Os': 'linux', 'Architecture': 'amd64'}), \
             patch.object(m, 'run') as run, self.assertRaisesRegex(ValueError, 'tested build'):
            m.promote(Path('.'), doc, 'context-b')
        run.assert_not_called()

    def test_private_promotion_verifies_uploaded_image_without_anonymous_check(self):
        """
        GIVEN the release management case configured with recipe and doc.
        WHEN m.promote() runs.
        THEN result[0]['digest'] equals descriptor['Descriptor']['digest'] and
          run.call_args.args[:5] equals the expected value.
        """
        recipe = {'build': True, 'secretAdapter': False}
        doc = {'images': {'console': {'default': {'reference': 'local/image:test', 'imageId': DIGEST,
                                                  'recipeHash': m.fingerprint(recipe)}}}}
        descriptor = {'Descriptor': {'digest': 'sha256:' + 'c' * 64},
                      'SchemaV2Manifest': {'config': {'digest': DIGEST}}}
        with patch.object(m, 'catalog', return_value={'console': {'default': recipe}}), \
             patch.object(m, 'image_info', return_value={'Id': DIGEST, 'Os': 'linux', 'Architecture': 'amd64'}), \
             patch.object(m, 'run', return_value=json.dumps(descriptor)) as run, \
             patch.object(m, 'public_manifest') as public:
            result = m.promote(Path('.'), doc, 'context-b', private=True)
            self.assertEqual(result[0]['digest'], descriptor['Descriptor']['digest'])
            self.assertEqual(run.call_args.args[:5], ('docker', 'manifest', 'inspect', '--verbose',
                             'ghcr.io/context-b/rokorag-console:content-' + 'a' * 64))
            public.assert_not_called()
            descriptor['SchemaV2Manifest']['config']['digest'] = 'wrong'
            run.return_value = json.dumps(descriptor)
            with self.assertRaisesRegex(ValueError, 'differs from the tested image'):
                m.promote(Path('.'), doc, 'context-b', private=True)

    def test_existing_tag_must_point_to_prepared_source(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.GitHub() runs.
        THEN existing tag must point to prepared source.
        """
        github = m.GitHub(REPO)
        refs = [{'ref': 'refs/tags/v0.1.0', 'object': {'type': 'tag', 'sha': 'annotated'}}]
        with patch.object(github, 'api', side_effect=[refs, {'object': {'type': 'commit', 'sha': 'other'}}]):
            with self.assertRaisesRegex(ValueError, 'different source'):
                github.check_tag('v0.1.0', 'tested')

    def test_abandon_incomplete_managed_draft(self):
        """
        GIVEN the release management case configured with github and original.
        WHEN self.args() runs.
        THEN github.documents is false and github.journal['v0.1.0']['status'] equals
          'complete'.
        """
        github = FakeGitHub([manifest()])
        github.journal['v0.1.0'] = {'tag': 'v0.1.0', 'operation': 'publish', 'status': 'pending',
                                  'preparedChecksums': {}, 'images': []}
        original = github.releases
        github.releases = lambda: [{**r, 'draft': True} for r in original()]
        m.remove(self.args(), github)
        self.assertFalse(github.documents)
        self.assertEqual(github.journal['v0.1.0']['status'], 'complete')

    def test_journal_listing_truncation_blocks_cleanup(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.GitHub() runs.
        THEN journal listing truncation blocks cleanup.
        """
        github = m.GitHub(REPO)
        with patch.object(github, 'api', side_effect=[
                [{'ref': 'refs/heads/' + m.STATE}], {'truncated': True, 'tree': []}]):
            with self.assertRaisesRegex(ValueError, 'truncated'):
                github.state()

    def test_empty_management_branch_has_no_operations(self):
        """
        GIVEN the release management case configured with github.
        WHEN github.state() runs.
        THEN empty management branch has no operations.
        """
        github = m.GitHub(REPO)
        with patch.object(github, 'api', side_effect=[
                [{'ref': 'refs/heads/' + m.STATE}], {'tree': [{'path': 'README.md', 'type': 'blob'}]}]):
            self.assertEqual(github.state(), {})

    def test_remote_lock_conflict_does_not_delete_other_lock(self):
        """
        GIVEN the release management case configured with github.
        WHEN github.lock() runs.
        THEN remote lock conflict does not delete other lock.
        """
        github = m.GitHub(REPO)
        with patch.object(github, 'api', side_effect=[{'default_branch': 'main'}, {'object': {'sha': 'head'}},
                {'tree': {'sha': 'tree'}}, {'sha': 'new-lock'}, RuntimeError('422 already exists')]) as api:
            with self.assertRaisesRegex(RuntimeError, 'Cannot acquire'):
                with github.lock():
                    self.fail('must not acquire the lock')
            self.assertFalse(any(len(c.args) > 1 and c.args[1] == 'DELETE' for c in api.call_args_list))

    def tagged_args(self, root, preview=False):
        return SimpleNamespace(tag='v0.1.0', repository=REPO, config=None, preview=preview,
                               output=Path(root) / 'published', stable=False, notes=None)

    def remote(self, repository, tag):
        return {'repository': repository, 'object': 'a' * 40, 'commit': 'b' * 40}

    def test_preview_resolves_monorepo_tag_once_without_build_or_lock(self):
        """
        GIVEN the release management case configured with github.
        WHEN m.publish() runs.
        THEN resolve receives the expected call and args.remote_tags['application']
          equals args.remote_tags['native'].
        """
        github = FakeGitHub([])
        with patch.object(m, 'resolve_tag', side_effect=self.remote) as resolve, \
             patch.object(m, 'build_tagged') as build, patch.object(github, 'lock') as lock:
            args = self.tagged_args('.', True)
            m.publish(args, github)
        resolve.assert_called_once_with(REPO, args.tag)
        self.assertEqual(args.remote_tags['application'], args.remote_tags['native'])
        build.assert_not_called()
        lock.assert_not_called()

    def test_missing_remote_tag_fails_before_workspace_creation(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.publish() runs.
        THEN missing remote tag fails before workspace creation.
        """
        with patch.object(m, 'resolve_tag', side_effect=RuntimeError('404 tag missing')), \
             patch.object(m.tempfile, 'mkdtemp') as temporary:
            with self.assertRaisesRegex(RuntimeError, 'tag missing'):
                m.publish(self.tagged_args('.'), FakeGitHub([]))
            temporary.assert_not_called()

    def test_explicit_external_native_repository_resolves_separate_tag(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.publish() runs.
        THEN resolve.call_count equals 2 and args.remote_tags['native']['repository']
          equals 'example/native'.
        """
        with tempfile.TemporaryDirectory() as temp:
            args = self.tagged_args(temp, True)
            args.config = Path(temp) / 'config.json'
            args.config.write_text(json.dumps({'nativeRemoteRepository': 'example/native'}))
            with patch.object(m, 'resolve_tag', side_effect=self.remote) as resolve:
                m.publish(args, FakeGitHub([]))
            self.assertEqual(resolve.call_count, 2)
            self.assertEqual(args.remote_tags['native']['repository'], 'example/native')

    def test_monorepo_tag_without_native_directory_stops_before_build(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.build_tagged() runs.
        THEN monorepo tag without native directory stops before build.
        """
        with tempfile.TemporaryDirectory() as temp:
            args = self.tagged_args(temp)
            args.remote_tags = {name: self.remote(REPO, args.tag) for name in ('application', 'native')}
            with patch.object(m, 'fetch_checkout'), patch.object(m, 'launch') as launch:
                with self.assertRaisesRegex(ValueError, 'win-native source directory'):
                    m.build_tagged(Path(temp), args, {})
            launch.assert_not_called()

    def test_tag_resolution_peels_annotated_tags(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.resolve_tag() runs.
        THEN m.resolve_tag() equals the expected value.
        """
        with patch.object(m.GitHub, 'api', side_effect=[
                {'object': {'type': 'tag', 'sha': 'tag-object'}},
                {'object': {'type': 'commit', 'sha': 'source-commit'}}]):
            self.assertEqual(m.resolve_tag(REPO, 'v0.1.0'),
                             {'repository': REPO, 'object': 'tag-object', 'commit': 'source-commit'})

    def test_api_failure_identifies_request_without_body(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN str() runs.
        THEN RuntimeError is raised and 'POST repos/' + REPO + '/git/refs' appears in
          str().
        """
        with patch.object(m, 'run', side_effect=RuntimeError('gh: Not Found (HTTP 404)')):
            with self.assertRaises(RuntimeError) as error:
                m.GitHub(REPO).api('repos/' + REPO + '/git/refs', 'POST', {'secret': 'private-body'})
        self.assertIn('POST repos/' + REPO + '/git/refs', str(error.exception))
        self.assertNotIn('private-body', str(error.exception))

    def test_missing_tag_reports_repository_and_push_instruction(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN str() runs.
        THEN missing tag reports repository and push instruction.
        """
        with patch.object(m.GitHub, 'api', side_effect=[RuntimeError('gh: Not Found (HTTP 404)'), {}]):
            with self.assertRaises(RuntimeError) as error:
                m.resolve_tag(REPO, 'v0.1.0')
        self.assertIn("Remote tag 'v0.1.0' was not found in " + REPO, str(error.exception))
        self.assertIn('git push origin refs/tags/v0.1.0', str(error.exception))

    def test_inaccessible_repository_is_not_reported_as_missing_tag(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.resolve_tag() runs.
        THEN inaccessible repository is not reported as missing tag.
        """
        with patch.object(m.GitHub, 'api', side_effect=RuntimeError('gh: Not Found (HTTP 404)')):
            with self.assertRaisesRegex(RuntimeError, 'Cannot access repository ' + REPO):
                m.resolve_tag(REPO, 'v0.1.0')

    def test_non_404_tag_failure_is_preserved(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.resolve_tag() runs.
        THEN non 404 tag failure is preserved.
        """
        with patch.object(m.GitHub, 'api', side_effect=RuntimeError('HTTP 503')) as api:
            with self.assertRaisesRegex(RuntimeError, 'HTTP 503'):
                m.resolve_tag(REPO, 'v0.1.0')
        api.assert_called_once()

    def test_fetch_checks_tag_identity_and_uses_only_new_checkout(self):
        """
        GIVEN the release management case configured with remote.
        WHEN m.fetch_checkout() runs.
        THEN fetch checks tag identity and uses only new checkout.
        """
        remote = self.remote(REPO, 'v0.1.0')
        with patch.object(m, 'run', side_effect=['', '', '', remote['object'], remote['commit'], '']) as run:
            m.fetch_checkout(remote, 'v0.1.0', Path('temporary-checkout'))
        for call in run.call_args_list[1:]:
            self.assertEqual(call.kwargs['cwd'], Path('temporary-checkout'))
        self.assertIn('--detach', run.call_args.args)
        with patch.object(m, 'run', side_effect=['', '', '', 'moved', remote['commit']]):
            with self.assertRaisesRegex(ValueError, 'changed while fetching'):
                m.fetch_checkout(remote, 'v0.1.0', Path('temporary-checkout'))

    def test_tagged_builder_forces_committed_local_image_mode(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.build_tagged() runs.
        THEN '--prepare-release' appears in invocation and '--working-tree' is absent
          from invocation.
        """
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = self.tagged_args(root)
            args.sources = {'application': 'app-commit', 'native': 'native-commit'}
            args.remote_tags = {name: self.remote(REPO, args.tag) for name in args.sources}
            def checkout(remote, tag, path):
                (path / 'server/build/scripts').mkdir(parents=True)
                (path / 'win-native').mkdir()
                (path / 'server/build/scripts/build_release.py').write_text('# --prepare-release')
            with patch.object(m, 'fetch_checkout', side_effect=checkout) as fetch, \
                 patch.object(m.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as build:
                output = m.build_tagged(root, args, {'bundleImages': True, 'nativeRevision': 'wrong',
                                                   'imageRepositoryPrefix': 'unwanted.example/images'})
            invocation = build.call_args.args[0]
            self.assertIn('--prepare-release', invocation)
            self.assertNotIn('--working-tree', invocation)
            self.assertIn('app-commit', invocation)
            self.assertIn('native-commit', invocation)
            self.assertEqual(output, root / 'application/server/build/dist')
            config_path = root / 'application/server/build/publish-machine.json'
            config = json.loads(config_path.read_text())
            self.assertFalse(config['bundleImages'])
            self.assertEqual((config_path.parent / config['nativeRepository']).resolve(), (root / 'application/win-native').resolve())
            fetch.assert_called_once_with(args.remote_tags['application'], args.tag, root / 'application')

    def test_failed_tagged_build_is_retained_and_never_published(self):
        """
        GIVEN the release management case configured with github and workspaces.
        WHEN self.tagged_args() runs.
        THEN failed tagged build is retained and never published.
        """
        github = FakeGitHub([])
        workspaces = []
        def fail(workspace, args, config):
            workspaces.append(workspace)
            raise RuntimeError('build failed')
        try:
            with patch.object(m, 'resolve_tag', side_effect=self.remote), \
                 patch.object(m, 'preflight'), \
                 patch.object(m, 'build_tagged', side_effect=fail), patch.object(m, 'publish_built') as publish:
                with self.assertRaisesRegex(RuntimeError, 'build failed'):
                    m.publish(self.tagged_args('.'), github)
                publish.assert_not_called()
            self.assertTrue(workspaces[0].is_dir())
            self.assertFalse(github.locked)
            self.assertEqual(github.journal['v0.1.0']['status'], 'pending')
        finally:
            for workspace in workspaces:
                m.shutil.rmtree(workspace)

    def test_successful_tagged_build_removes_temporary_checkouts(self):
        """
        GIVEN the release management case configured with workspaces.
        WHEN self.tagged_args() runs.
        THEN successful tagged build removes temporary checkouts.
        """
        workspaces = []
        def build(workspace, args, config):
            workspaces.append(workspace)
            return workspace / 'output'
        with patch.object(m, 'resolve_tag', side_effect=self.remote), \
             patch.object(m, 'preflight'), \
             patch.object(m, 'build_tagged', side_effect=build), patch.object(m, 'publish_built') as publish:
            m.publish(self.tagged_args('.'), FakeGitHub([]))
            publish.assert_called_once()
        self.assertFalse(workspaces[0].exists())

    def test_moved_remote_tag_stops_publication_after_build(self):
        """
        GIVEN the release management case configured with github and workspaces.
        WHEN self.remote() runs.
        THEN moved remote tag stops publication after build.
        """
        github = FakeGitHub([])
        workspaces = []
        def build(workspace, args, config):
            workspaces.append(workspace)
            return workspace / 'output'
        count = 0
        def resolve(repository, tag):
            nonlocal count
            count += 1
            result = self.remote(repository, tag)
            if count > 1:
                result['object'] = 'moved'
            return result
        try:
            with patch.object(m, 'resolve_tag', side_effect=resolve), patch.object(m, 'preflight'), \
                 patch.object(m, 'build_tagged', side_effect=build), \
                 patch.object(m, 'publish_built') as publish:
                with self.assertRaisesRegex(ValueError, 'tag moved'):
                    m.publish(self.tagged_args('.'), github)
                publish.assert_not_called()
        finally:
            for workspace in workspaces:
                m.shutil.rmtree(workspace)

    def test_real_git_fetch_excludes_dirty_files_and_preserves_original_checkout(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.run() runs.
        THEN real git fetch excludes dirty files and preserves original checkout.
        """
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, destination = root / 'source', root / 'isolated'
            m.run('git', 'init', source)
            (source / 'tracked.txt').write_text('committed content')
            m.run('git', 'add', 'tracked.txt', cwd=source)
            m.run('git', '-c', 'user.name=Release Test', '-c', 'user.email=release@example.com',
                  'commit', '-m', 'test source', cwd=source)
            m.run('git', 'tag', 'v0.1.0', cwd=source)
            commit = m.run('git', 'rev-parse', 'HEAD', cwd=source).strip()
            (source / 'tracked.txt').write_text('uncommitted change')
            (source / 'untracked.txt').write_text('not in release')
            before = m.run('git', 'status', '--porcelain', cwd=source)
            original_run = m.run
            def run(*args, **kwargs):
                if args[:4] == ('git', 'remote', 'add', 'origin'):
                    args = (*args[:4], str(source))
                return original_run(*args, **kwargs)
            with patch.object(m, 'run', side_effect=run):
                m.fetch_checkout({'repository': REPO, 'object': commit, 'commit': commit}, 'v0.1.0', destination)
            self.assertEqual((destination / 'tracked.txt').read_text(), 'committed content')
            self.assertFalse((destination / 'untracked.txt').exists())
            self.assertEqual((source / 'tracked.txt').read_text(), 'uncommitted change')
            self.assertEqual(m.run('git', 'status', '--porcelain', cwd=source), before)

    def test_matching_published_tags_skip_build(self):
        """
        GIVEN the release management case configured with github and tags.
        WHEN m.publish() runs.
        THEN build receives no calls.
        """
        github = FakeGitHub([manifest()])
        tags = {'application': self.remote(REPO, 'v0.1.0'),
                'native': self.remote(REPO, 'v0.1.0')}
        github.documents['v0.1.0'].update(sourceMode='committed', remoteTags=tags)
        with patch.object(m, 'resolve_tag', side_effect=self.remote), patch.object(m, 'preflight'), \
             patch.object(m, 'build_tagged') as build:
            m.publish(self.tagged_args('.'), github)
            build.assert_not_called()

    def test_preflight_failure_stops_before_lock_workspace_or_build(self):
        """
        GIVEN the release management case configured with github.
        WHEN m.publish() runs.
        THEN preflight failure stops before lock workspace or build.
        """
        github = FakeGitHub([])
        with patch.object(m, 'resolve_tag', side_effect=self.remote), \
             patch.object(m, 'preflight', side_effect=RuntimeError('private package')), \
             patch.object(github, 'lock') as lock, patch.object(m.tempfile, 'mkdtemp') as workspace, \
             patch.object(m, 'build_tagged') as build:
            with self.assertRaisesRegex(RuntimeError, 'private package'):
                m.publish(self.tagged_args('.'), github)
            lock.assert_not_called()
            workspace.assert_not_called()
            build.assert_not_called()

    def test_preflight_action_never_builds_or_locks(self):
        """
        GIVEN the release management case configured with github.
        WHEN m.publish() runs.
        THEN check receives the expected call and lock receives no calls.
        """
        github = FakeGitHub([])
        args = self.tagged_args('.')
        args.action = 'preflight'
        with patch.object(m, 'resolve_tag', side_effect=self.remote), patch.object(m, 'preflight') as check, \
             patch.object(github, 'lock') as lock, patch.object(m, 'build_tagged') as build:
            m.publish(args, github)
            check.assert_called_once_with(github, args.remote_tags['application'])
            lock.assert_not_called()
            build.assert_not_called()

    def test_private_package_fails_before_docker_credentials_or_upload(self):
        """
        GIVEN the release management case configured with github and recipe.
        WHEN m.base64.b64encode() runs.
        THEN private package fails before docker credentials or upload.
        """
        github = m.GitHub(REPO)
        recipe = {'keycloak': {'default': {'build': True, 'secretAdapter': False}}}
        repo = {'permissions': {'push': True}, 'owner': {'type': 'Organization'}}
        content = {'content': m.base64.b64encode(b'{}').decode()}
        with patch.object(github, 'api', side_effect=[repo, content, content]) as api, \
             patch.object(github, 'pages', return_value=[{'name': 'rokorag-keycloak', 'visibility': 'private'}]), \
             patch.object(m, 'catalog', return_value=recipe), patch.object(m, 'credentials') as credentials, \
             patch.object(m, 'check_push') as push:
            with self.assertRaisesRegex(RuntimeError, 'visibility problem, not a PAT'):
                m.preflight(github, {'commit': 'tagged-commit'})
            self.assertIn('?ref=tagged-commit', api.call_args.args[0])
            credentials.assert_not_called()
            push.assert_not_called()

    def test_private_preflight_allows_private_packages_and_requests_interactive_login(self):
        """
        GIVEN the release management case configured with github and repo.
        WHEN m.preflight() runs.
        THEN private preflight allows private packages and requests interactive login.
        """
        github = m.GitHub(REPO)
        repo = {'permissions': {'push': True}, 'owner': {'type': 'Organization'}}
        content = {'content': m.base64.b64encode(b'{}').decode()}
        with patch.object(github, 'api', side_effect=[repo, content, content]), \
             patch.object(github, 'pages', return_value=[{'name': 'rokorag-keycloak', 'visibility': 'private'}]), \
             patch.object(m, 'catalog', return_value={'keycloak': {'default': {'build': True}}}), \
             patch.object(m, 'credentials', return_value='auth') as credentials, patch.object(m, 'check_push') as push:
            m.preflight(github, {'commit': 'tagged'}, private=True)
            credentials.assert_called_once_with(interactive=True)
            push.assert_called_once_with('context-b/rokorag-keycloak', 'auth')

    def test_anonymous_failure_names_image_and_visibility(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.public_manifest() runs.
        THEN the assertions verify anonymous failure names image and visibility.
        """
        with patch.object(m, 'launch', side_effect=RuntimeError('denied')):
            with self.assertRaisesRegex(RuntimeError, 'Anonymous image access failed for ghcr.io/test/image'):
                m.public_manifest('ghcr.io/test/image')

    def test_anonymous_inspection_verifies_exact_oci_bytes_with_empty_credentials(self):
        """
        GIVEN release management with empty credentials.
        WHEN m.hashlib.sha256(raw).hexdigest() runs.
        THEN command[3:7] equals ['buildx', 'imagetools', 'inspect', '--raw'] and list()
          equals [].
        """
        raw = b'{\n  "schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json", "manifests": []\n}\n'
        digest = 'sha256:' + m.hashlib.sha256(raw).hexdigest()
        seen = []
        def inspect(command, **kwargs):
            self.assertEqual(command[3:7], ['buildx', 'imagetools', 'inspect', '--raw'])
            config = Path(command[2])
            self.assertEqual(list(config.iterdir()), [])
            self.assertNotIn('text', kwargs)
            seen.append(config)
            return SimpleNamespace(returncode=0, stdout=raw, stderr=b'')
        with patch.object(m, 'launch', side_effect=inspect):
            self.assertEqual(m.public_manifest('rabbitmq@' + digest)['manifests'], [])
            with self.assertRaisesRegex(RuntimeError, 'Manifest digest mismatch'):
                m.public_manifest('rabbitmq@sha256:' + '0' * 64)
        self.assertTrue(all(not path.exists() for path in seen))

    def test_anonymous_inspection_timeout_identifies_image(self):
        """
        GIVEN the release management fixtures used by this case.
        WHEN m.subprocess.TimeoutExpired() runs.
        THEN the assertions verify anonymous inspection timeout identifies image.
        """
        with patch.object(m, 'launch', side_effect=m.subprocess.TimeoutExpired('docker', 90)):
            with self.assertRaisesRegex(RuntimeError, 'timed out after 90 seconds for rabbitmq'):
                m.public_manifest('rabbitmq')

    def test_preflight_checks_each_managed_repository_and_upstream(self):
        """
        GIVEN the release management case configured with github and recipe.
        WHEN m.preflight() runs.
        THEN [call.args for call in push.call_args_list] equals the expected value and
          public receives the expected call.
        """
        github = m.GitHub(REPO)
        recipe = {'keycloak': {'default': {'build': True, 'secretAdapter': False}},
                  'search': {v: {'build': True, 'secretAdapter': False} for v in ('cpu', 'gpu')},
                  'postgres': {'default': {'build': False, 'secretAdapter': False, 'upstream': 'postgres@sha256:abc'}}}
        repo = {'permissions': {'push': True}, 'owner': {'type': 'Organization'}}
        content = {'content': m.base64.b64encode(b'{}').decode()}
        with patch.object(github, 'api', side_effect=[repo, content, content]), \
             patch.object(github, 'pages', return_value=[{'name': 'unrelated', 'visibility': 'private'}]), \
             patch.object(m, 'catalog', return_value=recipe), patch.object(m, 'credentials', return_value='credential'), \
             patch.object(m, 'check_push') as push, patch.object(m, 'public_manifest') as public:
            m.preflight(github, {'commit': 'tagged-commit'})
            self.assertEqual([call.args for call in push.call_args_list],
                             [('context-b/rokorag-keycloak', 'credential'), ('context-b/rokorag-search', 'credential')])
            public.assert_called_once_with('postgres@sha256:abc')


if __name__ == '__main__':
    unittest.main()
