"""Explicit audit attribution. This data is never an authorization credential."""
from dataclasses import dataclass, asdict
from uuid import UUID, uuid4
import json
import unicodedata


@dataclass(frozen=True, slots=True)
class AuditContext:
    issuer: str
    subject: str
    username: str
    session_id: str
    operation_id: str
    kind: str = 'user'

    def __post_init__(self):
        for value in (self.issuer, self.subject, self.username):
            if not isinstance(value, str) or len(value) > 512 or any(unicodedata.category(c) == 'Cc' for c in value):
                raise ValueError('Invalid audit identity')
        if self.kind not in {'user', 'system', 'unknown'}:
            raise ValueError('Invalid audit identity kind')
        if not UUID(self.operation_id).int or str(UUID(self.operation_id)) != self.operation_id:
            raise ValueError('Invalid audit operation reference')
        if self.session_id:
            if not UUID(self.session_id).int:
                raise ValueError('Invalid audit session reference')
        if self.kind == 'user' and not all((self.issuer, self.subject, self.session_id)):
            raise ValueError('Verified user and session required')

    @classmethod
    def from_principal(cls, principal, *, operation_id=None):
        return cls(principal.issuer, principal.subject, principal.username,
                   principal.audit_session_id, operation_id or str(uuid4()))

    @classmethod
    def system(cls):
        return cls('', '', '', '', str(uuid4()), 'system')

    @classmethod
    def unavailable(cls):
        return cls('', '', '', '', str(uuid4()), 'unknown')

    def snapshot(self):
        return asdict(self)

    def metadata(self):
        # Binary metadata avoids lossy ASCII conversions for international usernames.
        return (('rokorag-audit-context-bin', json.dumps(self.snapshot(), ensure_ascii=False).encode('utf-8')),)
