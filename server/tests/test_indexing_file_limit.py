"""Exercise source reads and validation for the global indexing size policy.

These pytest cases use temporary local files and a simulated Native transport.
"""
import hashlib
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from app.services.file_identity_service import FileIdentityService
from app.services.native_file_service import NativeFileService, source_path
from shared.file_size_policy import FileTooLarge, save_limit_mb


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("size", [9, 10, 11])
def test_materialization_boundary(tmp_path, native, size):
    """GIVEN a source around the inclusive cap WHEN materialized THEN only eligible bytes reach a parser."""
    data = b'x' * size
    remote = Mock()
    remote.request.return_value = dict(generation='g', identity='i', size=size, modifiedNs=10,
                                       etag='a' * 64, exists=True, directory=False)

    def download(source, relative, etag, destination, *, offset, progress):
        """Stream the fixture once and report cumulative progress as the Native client does."""
        destination.write(data)
        progress(size)
        return dict(size=size, next_offset=size)

    remote.download_content.side_effect = download
    local = tmp_path / 'example.txt'
    local.write_bytes(data)
    path = source_path(str(uuid4()), 'example.txt') if native else str(local)
    read = NativeFileService(remote).materialize(path, max_bytes=10, expected_hash=hashlib.sha256(data).hexdigest())
    if size > 10:
        with pytest.raises(FileTooLarge), read:
            pytest.fail('Oversized content reached the parser')
        remote.download_content.assert_not_called()
    else:
        with read as snapshot:
            assert Path(snapshot).read_bytes() == data
        assert not Path(snapshot).exists()
    assert local.read_bytes() == data


def test_growth_during_native_copy(tmp_path):
    """GIVEN stale Native metadata WHEN the transfer crosses the cap THEN abort before parsing and clean the partial copy."""
    remote = Mock()
    remote.request.return_value = dict(generation='g', identity='i', size=4, modifiedNs=10,
                                       etag='b' * 64, exists=True, directory=False)
    def grow(source, relative, etag, destination, *, offset, progress):
        """Model growth between metadata lookup and a body read."""
        destination.write(b'abcde')
        progress(5)
        pytest.fail('The oversized transfer continued')

    remote.download_content.side_effect = grow
    with patch('tempfile.tempdir', str(tmp_path)), pytest.raises(FileTooLarge), NativeFileService(remote).materialize(
            source_path(str(uuid4()), 'example.txt'), max_bytes=4):
        pytest.fail('Partial Native download reached the parser')
    assert not list(tmp_path.iterdir())


def test_growth_during_local_hash(tmp_path):
    """GIVEN a file at the cap WHEN it grows during hashing THEN hashing stops with a policy skip."""
    source = tmp_path / 'example.txt'
    source.write_bytes(b'abcd')
    def append_after_read(_):
        """Append a byte after the first successful read."""
        with source.open('ab') as out:
            out.write(b'e')
    with pytest.raises(FileTooLarge):
        FileIdentityService(Mock(), max_bytes=4, heartbeat=append_after_read).calculate(source)
    assert source.read_bytes() == b'abcde'


def test_growth_while_parser_uses_snapshot(tmp_path):
    """GIVEN a stable parse snapshot WHEN the source grows too large THEN the snapshot remains bounded and its work is discarded."""
    source = tmp_path / 'report.txt'
    source.write_bytes(b'abcd')
    with pytest.raises(FileTooLarge):
        with NativeFileService(Mock()).materialize(str(source), max_bytes=4) as snapshot:
            source.write_bytes(b'abcde')
            assert Path(snapshot).read_bytes() == b'abcd'
    assert not Path(snapshot).exists()
    assert source.read_bytes() == b'abcde'


@pytest.mark.parametrize("value", ["", "0", "-1", "1.5", "2147483648", "1e2"])
def test_invalid_setting(value):
    """GIVEN invalid administrator input WHEN saved THEN validation prevents any database write."""
    connection = Mock()
    with pytest.raises(ValueError):
        save_limit_mb(connection, value)
    connection.execute.assert_not_called()
