"""Preparation drift must be measured per document, without writing audit state."""
from unittest.mock import MagicMock, patch

from app.services.embedding_audit import audit


def test_audit_reports_matching_stale_and_missing_document_revisions():
    """
    GIVEN the embedding audit case configured with connection and cursor.
    WHEN audit() runs.
    THEN audit reports matching stale and missing document revisions.
    """
    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = ('active-index', {})
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.__iter__.return_value = iter([
        ('current', '/current', 'expected', None, None),
        ('old', '/old', 'previous', None, None),
        ('unknown', '/unknown', None, None, None),
    ])
    profile = {'preparation': {}, 'generation_preparation_id': 'expected'}
    with patch('app.services.embedding_audit.psycopg.connect') as connect, \
            patch('app.services.embedding_audit.validate_profile', return_value=profile):
        connect.return_value.__enter__.return_value = connection
        reports = list(audit())
    assert [(r['document_id'], r['outdated_preparation']) for r in reports] == [
        ('current', False), ('old', True), ('unknown', True)]
    # The SQL must return document metadata, not the identical active-profile
    # value for every document (the original defect).
    query = cursor.execute.call_args.args[0]
    assert 'd.preparation_id' in query
    assert "v.profile->>'generation_preparation_id'" not in query
    assert 'READ ONLY' in connection.execute.call_args_list[0].args[0]
