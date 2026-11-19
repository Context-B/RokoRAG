# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch
from uuid import uuid4

from app.dataservices.crawl_scope_service import CrawlFolder, CrawlScope
from app.services.native_file_service import NativeFileService, source_path, split_native_path
from app.services.native_storage_service import NativeStorageError
from app.services.crawl_authorization_service import CrawlAuthorizationService, CrawlAuthorizationError
from app.api.routes import crawl
from app.schemas.crawl import MountIdentityRequest


class NativeWatchedFolderTests(unittest.TestCase):
    def setUp(self):
        self.source_id, self.folder_id = uuid4(), uuid4()
        self.folder = CrawlFolder(folder_id=self.folder_id, source_id=self.source_id, source_type='native_agent',
            source_root=source_path(str(self.source_id)), root_path=source_path(str(self.source_id)),
            relative_path='.', is_active=True, include_patterns=('*.txt',), exclude_patterns=('secret*',))
        self.scope = CrawlScope(roots=[self.folder.root_path], glob_patterns=['*'], folders=[self.folder])


    def test_native_mount_inspection_enrolls_reference_and_preserves_root(self):
        """
        GIVEN the native watched folders fixtures used by this case.
        WHEN str() runs.
        THEN native mount inspection enrolls reference and preserves root.
        """
        with patch.object(crawl,'is_native_source',return_value=True), patch.object(crawl,'NativeFileService') as client, \
                patch.object(crawl,'enroll_source_reference') as enroll:
            client.return_value.inspect.return_value = {'generation':'g', 'identity':'i', 'relativePath':'.'}
            result = crawl.inspect_mount_identity(MountIdentityRequest(source_id=self.source_id, relative_path='.'))
        enroll.assert_called_once_with(str(self.source_id))
        self.assertEqual(result.runtime_path, self.folder.root_path)
        self.assertEqual(result.relative_path, '.')

    def test_listing_rejects_out_of_scope_paths(self):
        """
        GIVEN the native watched folders case configured with remote.
        WHEN NativeFileService(remote).children() runs.
        THEN listing rejects out of scope paths.
        """
        remote = Mock()
        remote.request.return_value = {'generation':'g', 'identity':'i', 'entries':[{'relativePath':'../outside', 'directory':True}]}
        with self.assertRaises(Exception):
            NativeFileService(remote).children(str(self.source_id))

    def test_is_file_uses_native_stat_and_validates_presence_metadata(self):
        """
        GIVEN the native watched folders case configured with path and remote.
        WHEN service.is_file() runs.
        THEN is file uses native stat and validates presence metadata.
        """
        path = source_path(str(self.source_id), 'hello.txt')
        remote = Mock()
        remote.request.return_value = {
            'generation': 'g', 'identity': 'i', 'exists': True, 'directory': False
        }
        service = NativeFileService(remote)

        self.assertTrue(service.is_file(path))
        remote.request.return_value = {
            'generation': 'g', 'identity': 'i', 'exists': False, 'confirmedMissing': True
        }
        self.assertFalse(service.is_file(path))
        remote.request.return_value = {'generation': 'g', 'identity': 'i'}
        with self.assertRaisesRegex(NativeStorageError, 'invalid file metadata'):
            service.is_file(path)

    def test_materialization_uses_temporary_content_and_checks_hash(self):
        """
        GIVEN the native watched folders case configured with remote and metadata.
        WHEN service.materialize() runs.
        THEN materialization uses temporary content and checks hash.
        """
        remote = Mock()
        metadata = {'generation':'g', 'identity':'i', 'etag':'a' * 64,
                    'modifiedNs':1700000000000000000, 'size':5, 'exists':True, 'directory':False}
        remote.request.return_value = metadata
        def download(source, path, etag, output, **kwargs):
            output.write(b'hello')
            return {'offset':0, 'next_offset':5, 'size':5, 'etag':etag, 'bytes_written':5}
        remote.download_content.side_effect = download
        service = NativeFileService(remote)
        with service.materialize(source_path(str(self.source_id),'hello.txt')) as filename:
            self.assertEqual(Path(filename).read_bytes(), b'hello')
            self.assertEqual(Path(filename).suffix, '.txt')
        self.assertFalse(Path(filename).exists())
        with self.assertRaisesRegex(NativeStorageError, 'after hashing'):
            with service.materialize(source_path(str(self.source_id),'hello.txt'), expected_hash='incorrect'):
                self.fail('Changed content must never reach the parser')

    def test_materialization_streams_binary_response_with_progress(self):
        """
        GIVEN native watched folders with progress.
        WHEN progress() runs.
        THEN Path(filename).read_bytes() equals b'hello' and remote.download_content
          receives the expected call.
        """
        remote = Mock()
        metadata = {'generation':'g', 'identity':'i', 'etag':'b' * 64,
                    'modifiedNs':1700000000000000000, 'size':5, 'exists':True, 'directory':False}
        remote.request.return_value = metadata
        def download(source, path, etag, output, *, offset, progress):
            output.write(b'hel')
            progress(3)
            output.write(b'lo')
            progress(5)
            return {'offset':0, 'next_offset':5, 'size':5, 'etag':etag, 'bytes_written':5}
        remote.download_content.side_effect = download
        service = NativeFileService(remote)
        progress = Mock()

        with service.materialize(source_path(str(self.source_id), 'large.pdf'), progress=progress) as filename:
            self.assertEqual(Path(filename).read_bytes(), b'hello')

        remote.download_content.assert_called_once()
        self.assertEqual(progress.call_args_list, [call(3), call(5)])

    def test_materialization_resumes_an_interrupted_binary_response(self):
        """
        GIVEN the native watched folders case configured with remote and attempts.
        WHEN progress() runs.
        THEN offset equals 3 and Path(filename).read_bytes() equals b'hello'.
        """
        remote = Mock()
        remote.request.return_value = {'generation':'g', 'identity':'i', 'etag':'c' * 64,
            'modifiedNs':1700000000000000000, 'size':5, 'exists':True, 'directory':False}
        attempts = 0
        def download(source, path, etag, output, *, offset, progress):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                output.write(b'hel')
                progress(3)
                raise NativeStorageError('connection interrupted')
            self.assertEqual(offset, 3)
            output.write(b'lo')
            progress(5)
            return {'offset':3, 'next_offset':5, 'size':5, 'etag':etag, 'bytes_written':2}
        remote.download_content.side_effect = download

        progress = Mock()
        with NativeFileService(remote).materialize(
                source_path(str(self.source_id), 'large.pdf'), progress=progress) as filename:
            self.assertEqual(Path(filename).read_bytes(), b'hello')

        self.assertEqual(remote.download_content.call_count, 2)
        self.assertEqual(progress.call_args_list, [call(3), call(5)])

    def test_authorization_rejects_disabled_child_even_when_parent_is_active(self):
        """
        GIVEN the native watched folders scenario where parent is active.
        WHEN source_path() runs.
        THEN authorization rejects disabled child even when parent is active.
        """
        nested = CrawlFolder(folder_id=uuid4(), source_id=self.source_id, source_type='native_agent',
            source_root=self.folder.source_root, root_path=source_path(str(self.source_id), 'private'),
            relative_path='private', is_active=False)
        self.scope.folders.append(nested)
        scope_service = Mock()
        scope_service.get_scope.return_value = self.scope
        with patch('app.services.native_file_service.NativeFileService'):
            with self.assertRaises(CrawlAuthorizationError):
                CrawlAuthorizationService(scope_service).authorize(self.folder_id, source_path(str(self.source_id), 'private/test.txt'))

    def test_delete_rechecks_presence_and_preserves_recreated_file(self):
        """
        GIVEN the native watched folders case configured with event.
        WHEN activities._normalize_file_change() runs.
        THEN delete rechecks presence and preserves recreated file.
        """
        from app.services import pipeline_steps as activities
        event = {'file_path':source_path(str(self.source_id), 'hello.txt'), 'operation':'delete'}
        with patch.object(activities,'CrawlScopeService') as scope, \
                patch('app.services.native_file_service.NativeFileService') as client, \
                patch.object(activities.CrawlAuthorizationService,'authorize'):
            scope.return_value.get_scope.return_value = self.scope
            client.return_value.stat.return_value = {'exists':True,'directory':False,'modifiedNs':123,'size':5}
            self.assertEqual(activities._normalize_file_change(event)['operation'], 'update')
            client.return_value.stat.return_value = {'exists':False,'confirmedMissing':True}
            self.assertEqual(activities._normalize_file_change(event)['operation'], 'delete')

    def test_delete_preserves_now_excluded_existing_file_and_requires_source_access(self):
        """
        GIVEN the native watched folders fixtures used by this case.
        WHEN source_path() runs.
        THEN delete preserves now excluded existing file and requires source access.
        """
        from app.services import pipeline_steps as activities
        event = {'file_path':source_path(str(self.source_id), 'hello.txt'), 'operation':'delete'}
        with patch.object(activities,'CrawlScopeService') as scope, \
                patch('app.services.native_file_service.NativeFileService') as client, \
                patch.object(activities.CrawlAuthorizationService,'authorize',side_effect=CrawlAuthorizationError('excluded')):
            scope.return_value.get_scope.return_value = self.scope
            client.return_value.stat.return_value = {'exists':True,'directory':False}
            with self.assertRaisesRegex(RuntimeError,'still exists'):
                activities._normalize_file_change(event)
            client.return_value.inspect.side_effect = NativeStorageError('source unavailable')
            with self.assertRaises(NativeStorageError):
                activities._normalize_file_change(event)

    def test_virtual_path_preserves_unicode_and_does_not_accept_traversal(self):
        """
        GIVEN the native watched folders case configured with path.
        WHEN split_native_path() runs.
        THEN virtual path preserves unicode and does not accept traversal.
        """
        path = source_path(str(self.source_id), 'Straße/hello.txt')
        self.assertEqual(split_native_path(path), (str(self.source_id), 'Straße/hello.txt'))
        with self.assertRaises(Exception):
            source_path(str(self.source_id), '../outside')


if __name__ == '__main__':
    unittest.main()
