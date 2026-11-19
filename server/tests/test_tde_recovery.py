"""Native failures stop setup without replacing keys or invoking reset."""
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4
import pytest
from scripts.deployment import tde
from scripts.deployment.encryption_keys import EncryptionKeyError

@pytest.mark.parametrize('category', ['key not found', 'access denied', 'Native unreachable', 'association unknown'])
def test_failure_preserves_association_and_never_prompts_or_deletes(category):
    """
    GIVEN tde recovery with the supplied category cases.
    WHEN pytest.raises() runs.
    THEN failure preserves association and never prompts or deletes.
    """
    config = {'stack': 'test', 'tde': {'installation_id': str(uuid4())}}
    flow = SimpleNamespace(choices=SimpleNamespace(config=config), request=SimpleNamespace(config='settings'),
                           docker=Mock(), stack={}, ops=Mock(), saved='state')
    with patch.object(tde, 'install_mount'), patch.object(tde, 'provision', side_effect=EncryptionKeyError('safe', category, 'Resolve')), \
         patch.object(tde, 'install_loader') as loader, patch('builtins.input') as prompt, \
         patch('scripts.deployment.factory_reset.reset') as reset:
        with pytest.raises(ValueError) as error:
            tde.prepare(flow)
    assert config['tde']['installation_id'] in str(error.value)
    assert category in str(error.value)
    loader.assert_not_called()
    prompt.assert_not_called()
    reset.assert_not_called()


def test_publish_reuses_same_bytes_and_rejects_different_key(tmp_path):
    """
    GIVEN the tde recovery fixtures used by this case.
    WHEN (tmp_path / 'tde.keyring').stat() runs.
    THEN publish reuses same bytes and rejects different key.
    """
    with patch.object(tde, 'directory', return_value=tmp_path), patch.object(tde, 'verify_mount'), \
         patch.object(tde.os, 'fchown', create=True):
        tde.publish({}, b'original')
        before = (tmp_path / 'tde.keyring').stat().st_mtime_ns
        tde.publish({}, b'original')
        assert (tmp_path / 'tde.keyring').stat().st_mtime_ns == before
        with pytest.raises(EncryptionKeyError, match='differs'):
            tde.publish({}, b'replacement')
        assert (tmp_path / 'tde.keyring').read_bytes() == b'original'


def test_generation_reads_binary_file_and_removes_temporary_database(tmp_path):
    """
    GIVEN the tde recovery case configured with secret.
    WHEN str() runs.
    THEN generation reads binary file and removes temporary database.
    """
    secret = bytes(range(256))
    def run(*args, **kwargs):
        assert 'base64' not in str(args)
        mount = next(arg for arg in args if str(arg).startswith('type=bind,'))
        from pathlib import Path
        root = Path(mount.split('source=')[1].split(',')[0])
        (root / 'tde.keyring').write_bytes(secret)
        return 'not the key'
    with patch.object(tde, 'verify_mount'), patch.object(tde.os, 'chown', create=True):
        assert tde.generate(Mock(run=Mock(side_effect=run)), 'pinned-image', tmp_path) == secret
    assert not list(tmp_path.iterdir())
