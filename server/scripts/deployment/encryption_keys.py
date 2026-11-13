"""Host access to Native encryption keys using the saved application mTLS identity."""
from urllib.parse import urlsplit
from uuid import UUID

import grpc

from deployment.swarm.native_credentials import identity_directory
from rokorag.native.v1 import encryption_key_pb2 as messages
from rokorag.native.v1 import encryption_key_pb2_grpc as services


class EncryptionKeyError(ValueError):
    def __init__(self, message, category='unknown', operation='unknown'):
        super().__init__(message)
        self.category, self.operation = category, operation


class EncryptionKeys:
    def __init__(self, config, installation_id, *, audit_context=None):
        self.config = config
        from shared.audit_context import AuditContext
        self.audit_context = audit_context or AuditContext.system()
        identity = UUID(str(installation_id))
        if not identity.int:
            raise ValueError('Invalid installation identity.')
        self.installation_id = str(identity)

    def store_once(self, purpose, secret):
        if not isinstance(secret, bytes) or not 1 <= len(secret) <= 2560:
            raise ValueError('An encryption key of 1–2560 bytes is required.')
        return self._request('StoreOnce', purpose, secret)

    def status(self, purpose):
        return self.describe(purpose).available

    def describe(self, purpose):
        return self._request('Status', purpose)

    def resolve(self, purpose):
        return self._request('Resolve', purpose)

    def _request(self, operation, purpose, secret=None):
        if purpose not in (messages.DATABASE_TDE_KEYRING, messages.BACKUP_REPOSITORY_PASSPHRASE):
            raise ValueError('Invalid encryption key purpose.')
        values = dict(installation_id=self.installation_id, purpose=purpose)
        request = (messages.StoreEncryptionKeyRequest(**values, secret=secret) if operation == 'StoreOnce'
                   else messages.EncryptionKeyRequest(**values))
        try:
            identity = self.config['native_pairing']['identity']
            directory = identity_directory(self.config)
            hostname = urlsplit(identity['endpoint']).hostname
            if not hostname:
                raise ValueError('Missing Native host.')
            address = f'[{hostname}]:7444' if ':' in hostname else hostname + ':7444'
            tls = grpc.ssl_channel_credentials(identity['root'].encode(),
                (directory / 'key.pem').read_bytes(), (directory / 'client.pem').read_bytes())
            with grpc.secure_channel(address, tls, options=(
                    ('grpc.ssl_target_name_override', identity['server_name']),)) as channel:
                response = getattr(services.EncryptionKeyStub(channel), operation)(request, timeout=15,
                    metadata=self.audit_context.metadata())
            if operation == 'Resolve':
                result = bytes(response.secret)
                response.ClearField('secret')
                if not 1 <= len(result) <= 2560:
                    raise EncryptionKeyError('Native returned invalid encryption key material.')
                return result
            return response.available if operation == 'StoreOnce' else response
        except grpc.RpcError as error:
            reason = {
                grpc.StatusCode.NOT_FOUND: 'The encryption key is missing; recover it rather than replacing it.',
                grpc.StatusCode.ALREADY_EXISTS: 'A different encryption key exists; it was not replaced.',
                grpc.StatusCode.UNIMPLEMENTED: 'Update Native to support encryption key access.',
                grpc.StatusCode.PERMISSION_DENIED: 'Native key access denied.',
                grpc.StatusCode.UNAUTHENTICATED: 'Native key access denied; check pairing.',
                grpc.StatusCode.FAILED_PRECONDITION: 'Native key association conflict; recover the original association.',
            }.get(error.code(), 'Native encryption key access failed. Check pairing and connectivity.')
            category = {grpc.StatusCode.NOT_FOUND: 'key not found',
                grpc.StatusCode.PERMISSION_DENIED: 'access denied', grpc.StatusCode.UNAUTHENTICATED: 'access denied',
                grpc.StatusCode.UNAVAILABLE: 'Native unreachable',
                grpc.StatusCode.DEADLINE_EXCEEDED: 'Native unreachable',
                grpc.StatusCode.FAILED_PRECONDITION: 'association conflict',
                grpc.StatusCode.UNIMPLEMENTED: 'Native upgrade required'}.get(error.code(), 'unknown')
            trailers = error.trailing_metadata() if hasattr(error, 'trailing_metadata') else None
            if trailers and ('key-failure-category', 'credential storage unavailable') in trailers:
                category = 'credential storage unavailable'
            raise EncryptionKeyError(reason, category, operation) from None
        except (KeyError, OSError, ValueError) as error:
            if isinstance(error, EncryptionKeyError):
                raise
            raise EncryptionKeyError('Native encryption key identity is unavailable. Check pairing.') from None
        finally:
            if operation == 'StoreOnce':
                request.ClearField('secret')
