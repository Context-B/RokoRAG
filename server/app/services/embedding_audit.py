# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Read-only audit: python -m app.services.embedding_audit [--limit N]."""
import argparse
import json

import psycopg

from app.core.config import settings
from app.services.embedding_preparation import local_request
from app.services.index_version_service import validate_profile
from shared.cloud_embedding_policy import cloud_preparation
from shared.embedding_space import embedding_space


def audit(limit=None):
    with psycopg.connect(settings.database_url) as connection:
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        version = connection.execute("SELECT id,profile FROM indexing.index_versions WHERE role='active'").fetchone()
        if not version:
            return
        profile = validate_profile(version[1])
        policy = profile['preparation']
        connection.execute("SET LOCAL statement_timeout = '60s'")
        with connection.cursor(name='embedding_audit') as cursor:
            cursor.execute("""SELECT d.id,d.file_path,d.preparation_id,t.chunk_text,c.embedding_space
                FROM indexing.index_versions v JOIN indexing.index_documents m ON m.index_id=v.id
                JOIN indexing.documents d ON d.id=m.document_id JOIN crawl.folders f ON f.id=d.folder_id
                LEFT JOIN indexing.index_vectors c ON c.index_id=v.id AND c.document_id=d.id AND c.generation_id=m.generation_id
                LEFT JOIN indexing.index_text_chunks t ON t.document_id=c.document_id AND t.generation_id=c.generation_id AND t.chunk_index=c.chunk_index
                WHERE v.id=%s AND f.is_active=true ORDER BY d.id,c.chunk_index""", (version[0],))
            current, report, documents = None, None, 0
            for doc, path, revision, text, space in cursor:
                if doc != current:
                    if report:
                        yield report
                    if limit is not None and documents >= limit:
                        return
                    current, documents = doc, documents + 1
                    report = dict(document_id=str(doc), path=path, outdated_preparation=revision != profile['generation_preparation_id'],
                                  incompatible_chunks=0, oversized_chunks=0, chunks=0)
                if text is None:
                    continue
                report['chunks'] += 1
                report['incompatible_chunks'] += space != embedding_space(profile)
                if profile['route_type'] == 'local_fastembed':
                    counts = local_request('/preparation/count', {'model_name': profile['model_reference'],
                        'texts': [text], 'preparation_id': policy['preparation_id']})['token_counts']
                    count = counts[0]
                else:
                    count = cloud_preparation(policy['model'], profile.get('chunk_chars'), profile.get('chunk_target_tokens', 400)).token_count(text)
                report['oversized_chunks'] += count > policy['max_tokens']
            if report:
                yield report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', type=int, help='Maximum documents to inspect (default: all)')
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be positive')
    for row in audit(args.limit):
        print(json.dumps(row), flush=True)


if __name__ == '__main__':
    main()
