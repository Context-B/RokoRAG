"""Read-only database diagnostics. Run from server with DATABASE_URL configured."""
import argparse
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from shared.search_indexes import SearchIndexes, vector_spec
from app.services.search_candidates import candidate_query


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--analyze', action='store_true', help='Execute representative read-only exact and ANN queries (15 second statement limit).')
    args = parser.parse_args()
    url = os.environ['DATABASE_URL']
    result = {'status': SearchIndexes(url).overview()}
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        conn.execute("SET LOCAL statement_timeout='15s'")
        result['settings'] = conn.execute("SELECT name,setting,unit,source,pending_restart FROM pg_settings WHERE name=ANY(%s)",
            (['shared_buffers','work_mem','maintenance_work_mem','effective_cache_size','max_connections','max_parallel_workers_per_gather'],)).fetchall()
        result['relations'] = conn.execute("SELECT c.relname,pg_total_relation_size(c.oid) AS bytes FROM pg_class c "
            "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='indexing' AND c.relname IN ('index_vectors','index_text_chunks','documents')").fetchall()
        result['indexes'] = conn.execute("SELECT c.relname,i.indisvalid,i.indisready,pg_relation_size(c.oid) AS bytes,pg_get_indexdef(c.oid) AS definition "
            "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_index i ON i.indexrelid=c.oid WHERE n.nspname='indexing'").fetchall()
        version = conn.execute("SELECT id,profile FROM indexing.index_versions WHERE role='active'").fetchone()
        if version:
            spec = vector_spec(version['id'], version['profile'])
            row = conn.execute(sql.SQL('SELECT embedding::text AS vector FROM indexing.index_vectors WHERE {} LIMIT 1').format(spec['predicate'])).fetchone()
            if row:
                result['plans'] = {}
                conn.execute("SET LOCAL hnsw.ef_search=200; SET LOCAL hnsw.iterative_scan='strict_order'; SET LOCAL hnsw.max_scan_tuples=20000")
                for approximate in ([False, True] if spec['supported'] else [False]):
                    prefix = 'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ' if args.analyze else 'EXPLAIN (FORMAT JSON) '
                    plan = conn.execute(sql.SQL(prefix) + candidate_query(spec, approximate), (row['vector'], row['vector']), prepare=False).fetchone()
                    # EXPLAIN can include the sampled vector in conditions; remove it.
                    serialized = json.dumps(plan, default=str).replace(row['vector'], '[sample vector omitted]')
                    result['plans']['hnsw' if approximate else 'exact'] = json.loads(serialized)
    print(json.dumps(result, default=str, indent=2))


if __name__ == '__main__':
    main()
