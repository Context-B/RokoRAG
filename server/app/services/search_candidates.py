"""Select bounded candidates before fetching text. ANN and exact share filters."""
import json
from psycopg import sql
from shared.document_filters import EXTENSION_SQL


def candidates(conn, spec, vector, approximate, extensions=(), exclude_document_ids=(), collection_ids=()):
    if approximate:
        conn.execute('SET LOCAL hnsw.ef_search=200')
        conn.execute("SET LOCAL hnsw.iterative_scan='strict_order'")
        conn.execute('SET LOCAL hnsw.max_scan_tuples=20000')
    query = candidate_query(spec, approximate, extensions, exclude_document_ids, collection_ids)
    parameters = ([list(exclude_document_ids)] if exclude_document_ids else []) + ([list(extensions)] if extensions else []) + ([list(collection_ids)] if collection_ids else []) + [json.dumps(vector), json.dumps(vector)]
    return conn.execute(query, tuple(parameters), prepare=False).fetchall()


def candidate_query(spec, approximate, extensions=(), exclude_document_ids=(), collection_ids=()):
    expression = spec['expression'] if approximate else sql.SQL('embedding')
    # MATERIALIZED prevents text projection from being pushed ahead of selection.
    # Exact mode adds +0 to the distance to explicitly avoid ANN index ordering.
    order = sql.SQL('({} <=> %s::{}){}').format(expression,
        sql.SQL('halfvec' if approximate and 'halfvec' in spec['expression'].as_string() else 'vector'),
        sql.SQL('' if approximate else ' + 0'))
    query = sql.SQL('''WITH selected AS MATERIALIZED (
        SELECT c.id,c.document_id,c.generation_id,c.chunk_index,c.embedding
        FROM indexing.index_vectors c WHERE {predicate}
        {exclusion_filter}
        AND EXISTS (SELECT 1 FROM indexing.index_documents m
            JOIN indexing.documents d ON d.id=m.document_id
            JOIN crawl.folders f ON f.id=d.folder_id
            WHERE m.index_id=c.index_id AND m.document_id=c.document_id
              AND m.generation_id=c.generation_id AND f.is_active=true {extension_filter} {collection_filter})
        AND EXISTS (SELECT 1 FROM indexing.index_text_chunks t WHERE t.document_id=c.document_id
            AND t.generation_id=c.generation_id AND t.chunk_index=c.chunk_index AND t.chunk_text<>'')
        ORDER BY {order} LIMIT 1001)
        SELECT d.id,c.id,c.chunk_index,t.chunk_text,d.file_name,d.file_path,
            c.embedding <=> %s::vector AS distance,d.folder_id
        FROM selected c JOIN indexing.documents d ON d.id=c.document_id
        JOIN indexing.index_text_chunks t ON t.document_id=c.document_id
            AND t.generation_id=c.generation_id AND t.chunk_index=c.chunk_index
        ORDER BY distance,c.id''').format(predicate=spec['predicate'], order=order,
            collection_filter=sql.SQL('AND d.folder_id=ANY(%s::uuid[])') if collection_ids else sql.SQL(''),
            exclusion_filter=sql.SQL('AND NOT (c.document_id = ANY(%s::uuid[]))') if exclude_document_ids else sql.SQL(''),
            extension_filter=sql.SQL('AND ' + EXTENSION_SQL + ' = ANY(%s::text[])') if extensions else sql.SQL(''))
    return query
