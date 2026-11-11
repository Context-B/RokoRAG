"""Single-use login records scoped to their configured issuer and callback."""
import hashlib

import psycopg

from console.services.oidc_auth_service import LoginTransaction, OidcAuthError
from console.services.personal_authorization import APPROVAL_ROLE, PersonalGrant


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class PersonalLoginRepository:
    def __init__(self, database_url, *, client_id, issuer, callback_uri):
        self.database_url = database_url
        self.binding = (client_id, issuer, callback_uri)
        self.pending_grant = None
        self.grant = None

    def create_login(self, transaction_token, state, nonce, pkce_verifier, return_to,
                     *, require_fresh=False, required_role=None):
        grant = self.pending_grant
        if (not isinstance(grant, PersonalGrant) or required_role != APPROVAL_ROLE
                or require_fresh != (grant.purpose == 'connector') or return_to != grant.return_to):
            raise OidcAuthError('Invalid Personal authorization request.')
        try:
            with psycopg.connect(self.database_url) as connection:
                connection.execute('DELETE FROM admin.personal_login_transactions WHERE expires_at <= now()')
                connection.execute('''INSERT INTO admin.personal_login_transactions
                    (transaction_hash,state_hash,client_id,issuer,callback_uri,nonce,pkce_verifier,
                     purpose,provider,pending,return_to,expires_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now()+interval '5 minutes')''',
                    (digest(transaction_token), digest(state), *self.binding, nonce, pkce_verifier,
                     grant.purpose, grant.provider, grant.pending, return_to))
        except psycopg.Error as error:
            raise OidcAuthError('Unable to start sign-in. Try again later.') from error
        finally:
            self.pending_grant = None

    def consume_login(self, transaction_token, state):
        self.grant = None
        try:
            with psycopg.connect(self.database_url) as connection:
                row = connection.execute('''DELETE FROM admin.personal_login_transactions
                    WHERE transaction_hash=%s AND state_hash=%s AND client_id=%s AND issuer=%s
                      AND callback_uri=%s AND expires_at>now()
                    RETURNING nonce,pkce_verifier,purpose,provider,pending,return_to,
                              extract(epoch from created_at)::bigint''',
                    (digest(transaction_token), digest(state), *self.binding)).fetchone()
        except psycopg.Error as error:
            raise OidcAuthError('Unable to verify sign-in. Try again later.') from error
        if row is None:
            raise OidcAuthError('The sign-in transaction is invalid, expired, or already used.')
        self.grant = PersonalGrant(row[2], row[3], row[4], row[5])
        return LoginTransaction(row[0], row[1], row[5], row[2] == 'connector', APPROVAL_ROLE, int(row[6]))
