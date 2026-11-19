from unittest.mock import MagicMock

import grpc
import pytest

from scripts.deployment import encryption_keys as keys

ID = '05231597-cd81-4aae-b0cb-97e19fe7207b'


@pytest.fixture
def client(tmp_path, monkeypatch):
    (tmp_path / 'key.pem').write_bytes(b'private-key')
    (tmp_path / 'client.pem').write_bytes(b'certificate')
    monkeypatch.setattr(keys, 'identity_directory', lambda config: tmp_path)
    tls, channel, stub = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(keys.grpc, 'ssl_channel_credentials', tls)
    monkeypatch.setattr(keys.grpc, 'secure_channel', channel)
    factory = MagicMock(return_value=stub)
    monkeypatch.setattr(keys.services, 'EncryptionKeyStub', factory)
    config = {'native_pairing': {'identity': {
        'endpoint': 'https://native.example:7446', 'root': 'root-cert', 'server_name': 'pinned-native'}}}
    return keys.EncryptionKeys(config, ID), stub, tls, channel, factory


@pytest.mark.parametrize('purpose', [keys.messages.DATABASE_TDE_KEYRING, keys.messages.BACKUP_REPOSITORY_PASSPHRASE])
def test_mtls_requests_and_responses(client, purpose):
    """
    GIVEN encryption keys with the supplied purpose cases.
    WHEN bytes() runs.
    THEN the expected value is truthy and timeout equals 15.
    """
    api, stub, tls, channel, factory = client
    submitted = []

    def store(request, timeout, metadata):
        submitted.append(bytes(request.secret))
        assert request.installation_id == ID and request.purpose == purpose
        assert timeout == 15
        assert metadata == api.audit_context.metadata()
        return keys.messages.EncryptionKeyStatus(available=True)

    stub.StoreOnce.side_effect = store
    assert api.store_once(purpose, b'secret') is True
    assert submitted == [b'secret']
    assert stub.StoreOnce.call_args.args[0].secret == b''
    stub.Status.return_value = keys.messages.EncryptionKeyStatus(available=False)
    assert api.status(purpose) is False
    stub.Status.assert_called_once()
    assert stub.Status.call_args.kwargs == {'timeout': 15, 'metadata': api.audit_context.metadata()}
    response = keys.messages.EncryptionKeySecret(secret=b'secret')
    stub.Resolve.return_value = response
    assert api.resolve(purpose) == b'secret'
    assert response.secret == b''
    tls.assert_called_with(b'root-cert', b'private-key', b'certificate')
    channel.assert_called_with('native.example:7444', tls.return_value,
        options=(('grpc.ssl_target_name_override', 'pinned-native'),))
    factory.assert_called_with(channel.return_value.__enter__.return_value)


@pytest.mark.parametrize('code,text', [
    (grpc.StatusCode.NOT_FOUND, 'missing'), (grpc.StatusCode.ALREADY_EXISTS, 'different'),
    (grpc.StatusCode.UNIMPLEMENTED, 'Update Native'), (grpc.StatusCode.UNAVAILABLE, 'connectivity'),
    (grpc.StatusCode.DEADLINE_EXCEEDED, 'connectivity')])
def test_rpc_errors_are_sanitized_without_retry(client, code, text):
    """
    GIVEN encryption keys with the supplied code, text cases.
    WHEN pytest.raises() runs.
    THEN rpc errors are sanitized without retry.
    """
    api, stub, *_ = client

    class Failure(grpc.RpcError):
        def code(self):
            return code

    stub.StoreOnce.side_effect = Failure('private-secret')
    with pytest.raises(keys.EncryptionKeyError, match=text) as error:
        api.store_once(keys.messages.DATABASE_TDE_KEYRING, b'private-secret')
    assert 'private-secret' not in str(error.value)
    stub.StoreOnce.assert_called_once()
    assert stub.StoreOnce.call_args.args[0].secret == b''


def test_invalid_input_and_response(client):
    """
    GIVEN the encryption keys fixtures used by this case.
    WHEN pytest.raises() runs.
    THEN ValueError is raised and stub.StoreOnce receives no calls.
    """
    api, stub, *_ = client
    for secret in (b'', b'x' * 2561, 'text'):
        with pytest.raises(ValueError):
            api.store_once(keys.messages.DATABASE_TDE_KEYRING, secret)
    for purpose in (0, 99, 'unknown'):
        with pytest.raises(ValueError):
            api.status(purpose)
    stub.StoreOnce.assert_not_called()
    for identity in ('invalid', '00000000-0000-0000-0000-000000000000'):
        with pytest.raises(ValueError):
            keys.EncryptionKeys({}, identity)
    stub.Resolve.return_value = keys.messages.EncryptionKeySecret()
    with pytest.raises(keys.EncryptionKeyError, match='invalid encryption key material'):
        api.resolve(keys.messages.DATABASE_TDE_KEYRING)


def test_ipv6_and_missing_identity(client, tmp_path):
    """
    GIVEN the encryption keys fixtures used by this case.
    WHEN api.status() runs.
    THEN api.status() is truthy and channel.call_args.args[0] equals '[::1]:7444'.
    """
    api, stub, tls, channel, _ = client
    api.config['native_pairing']['identity']['endpoint'] = 'https://[::1]:7446'
    stub.Status.return_value = keys.messages.EncryptionKeyStatus(available=True)
    assert api.status(keys.messages.DATABASE_TDE_KEYRING)
    assert channel.call_args.args[0] == '[::1]:7444'
    channel.reset_mock()
    (tmp_path / 'key.pem').unlink()
    with pytest.raises(keys.EncryptionKeyError, match='Check pairing'):
        api.status(keys.messages.DATABASE_TDE_KEYRING)
    channel.assert_not_called()


def test_generated_contract_exposes_only_approved_operations():
    """
    GIVEN the encryption keys fixtures used by this case.
    WHEN keys.messages.EncryptionKeyPurpose.keys() runs.
    THEN [method.name for method in service.methods] equals ['StoreOnce', 'Status',
      'Resolve'] and keys.messages.EncryptionKeyPurpose.keys() equals the expected
      value.
    """
    service = keys.messages.DESCRIPTOR.services_by_name['EncryptionKey']
    assert [method.name for method in service.methods] == ['StoreOnce', 'Status', 'Resolve']
    assert keys.messages.EncryptionKeyPurpose.keys() == [
        'ENCRYPTION_KEY_UNSPECIFIED', 'DATABASE_TDE_KEYRING', 'BACKUP_REPOSITORY_PASSPHRASE']
