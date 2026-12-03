"""Run PostgreSQL integration tests in an owned, disposable Docker container.

main starts Runner, which creates the isolated databases, runs the registered
pytest modules, writes test evidence, and removes its container.
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from uuid import uuid4
import xml.etree.ElementTree as ET

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
MODULES = tuple('tests/test_' + name + '.py' for name in (
    'chat_clients_postgres', 'chat_wizard', 'bulk_stream_postgres', 'collections', 'search_flexibility',
    'corpus_reconciliation', 'direct_mcp', 'embedding_overflow_postgres',
    'document_retrieval_postgres', 'document_extensions', 'document_listing_postgres',
    'first_index_setup', 'folder_jobs_postgres', 'index_versions', 'model_source_store',
    'rabbitmq_pipeline', 'search_acceleration', 'search_postgres'))
DATABASES = {
    'PIPELINE_TEST_DATABASE_URL': 'rokorag_pipeline_test_runner',
    'DIRECT_MCP_TEST_DATABASE_URL': 'rokorag_pipeline_test_direct',
    'BULK_STREAM_TEST_DATABASE_URL': 'rokorag_bulk_stream_test_runner',
    'INDEX_VERSION_TEST_DATABASE_URL': 'rokorag_index_test',
    'MODEL_SOURCE_TEST_DATABASE_URL': 'rokorag_source_test',
    'OVERFLOW_TEST_DATABASE_URL': 'rokorag_overflow_test',
}


def image_reference():
    compose = (ROOT / 'deployment/docker-compose.yml').read_text()
    section = re.split(r'\n  [^\s]', compose.split('\n  postgres:\n', 1)[1], maxsplit=1)[0]
    match = re.search(r'(?m)^    image: ([^\s]+@sha256:[a-f0-9]{64})', section)
    if not match:
        raise RuntimeError('Missing digest-pinned PostgreSQL image')
    return match.group(1)


def check_selection(output):
    nodes = [line.strip() for line in output.splitlines() if line.startswith('tests/') and '::' in line]
    found = {node.split('::')[0] for node in nodes}
    if found != set(MODULES):
        raise RuntimeError(f'PostgreSQL registry mismatch: missing={set(MODULES)-found}, unregistered={found-set(MODULES)}')
    return len(nodes)


def report_counts(path):
    cases = ET.parse(path).getroot().findall('.//testcase')
    return dict(tests=len(cases), failures=sum(len(c.findall('failure')) + len(c.findall('error')) for c in cases),
                skipped=sum(c.find('skipped') is not None for c in cases))


class Runner:
    def __init__(self, output, deadline_seconds=900):
        self.output = Path(output)
        self.name = 'rokorag-postgres-test-' + uuid4().hex
        self.password = secrets.token_hex(24)
        self.deadline = time.monotonic() + deadline_seconds
        self.created = False
        self.admin_url = None
        self.env = os.environ.copy()
        for key in DATABASES:
            self.env.pop(key, None)
        self.env.update(PGCONNECT_TIMEOUT='3', POSTGRES_PASSWORD=self.password)

    def command(self, args, timeout=60, cleanup=False):
        remaining = timeout if cleanup else min(timeout, self.deadline-time.monotonic())
        if remaining <= 0:
            raise TimeoutError('Integration run deadline exceeded')
        return subprocess.run(args, cwd=ROOT, env=self.env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=remaining)

    def save(self, name, value):
        self.output.mkdir(parents=True, exist_ok=True)
        (self.output/name).write_text(value.replace(self.password, '[redacted]'), encoding='utf-8')

    def provision(self):
        """Start a disposable PostgreSQL container and verify UTF-8 before use.

        Populate the runner's localhost database URLs once Docker publishes the
        port. Raise if startup fails or the server reports a different encoding.
        """
        result = self.command(['docker', 'version', '--format', '{{.Server.Version}}'])
        if result.returncode:
            raise RuntimeError('Docker engine unavailable: ' + result.stdout)
        self.created = True  # Also clean up if create succeeds but the command is interrupted.
        # The pinned image can default to SQL_ASCII under the C locale, causing
        # psycopg to return text columns as bytes.
        result = self.command(['docker', 'run', '-d', '--name', self.name,
            '-e', 'POSTGRES_PASSWORD', '-e', 'POSTGRES_INITDB_ARGS=--encoding=UTF8',
            '-p', '127.0.0.1::5432', image_reference()], timeout=180)
        if result.returncode:
            raise RuntimeError('PostgreSQL startup failed: ' + result.stdout)
        result = self.command(['docker', 'port', self.name, '5432/tcp'])
        if result.returncode or not re.fullmatch(r'127\.0\.0\.1:\d+\s*', result.stdout):
            raise RuntimeError('Missing localhost PostgreSQL binding')
        port = int(result.stdout.strip().rsplit(':', 1)[1])
        base = f'postgresql://postgres:{self.password}@127.0.0.1:{port}/'
        self.admin_url = base + 'postgres'
        self.env.update({key: base+name for key, name in DATABASES.items()})
        self.env.update(DATABASE_URL=self.env['PIPELINE_TEST_DATABASE_URL'],
                        ROKORAG_DATABASE_URL=self.env['PIPELINE_TEST_DATABASE_URL'])
        ready_deadline = min(self.deadline, time.monotonic()+90)
        while time.monotonic() < ready_deadline:
            try:
                with psycopg.connect(self.admin_url, connect_timeout=3) as connection:
                    encoding, = connection.execute('SHOW server_encoding').fetchone()
                    if encoding != 'UTF8':
                        raise RuntimeError(f'Integration PostgreSQL requires UTF8 server encoding, got {encoding!r}')
                return
            except psycopg.OperationalError:
                time.sleep(1)
        raise TimeoutError('PostgreSQL readiness deadline exceeded')

    def reset_databases(self):
        with psycopg.connect(self.admin_url, autocommit=True, connect_timeout=3,
                             options='-c statement_timeout=10000') as connection:
            for name in DATABASES.values():
                connection.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))
                connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))

    def cleanup(self):
        if not self.created:
            return
        try:
            result = self.command(['docker', 'logs', self.name], cleanup=True)
            self.save('postgres.log', result.stdout)
        finally:
            result = self.command(['docker', 'rm', '-f', '-v', self.name], cleanup=True)
            if result.returncode:
                raise RuntimeError('Could not remove owned container ' + self.name + ': ' + result.stdout)

    def run(self):
        summary = {'modules': [], 'selected': 0}
        status = 1
        try:
            self.provision()
            result = self.command([sys.executable, '-m', 'pytest', 'tests', '-m', 'postgres',
                                   '--collect-only', '-q'], timeout=120)
            self.save('collection.log', result.stdout)
            if result.returncode:
                raise RuntimeError('PostgreSQL collection failed; see collection.log')
            summary['selected'] = check_selection(result.stdout)
            failed = False
            for module in MODULES:
                self.reset_databases()
                stem = Path(module).stem
                report = self.output.resolve() / (stem + '.xml')
                try:
                    result = self.command([sys.executable, '-m', 'pytest', module, '-m', 'postgres',
                        '-q', '-ra', '--tb=short', '--maxfail=0', '--junitxml='+str(report)], timeout=180)
                    self.save(stem+'.log', result.stdout)
                    self.save(report.name, report.read_text(encoding='utf-8'))
                    counts = report_counts(report)
                except (subprocess.TimeoutExpired, OSError, ET.ParseError) as error:
                    self.save(stem+'.log', str(error))
                    summary['modules'].append({'module': module, 'error': str(error), 'exit_code': 1})
                    failed = True
                    continue
                bad = result.returncode != 0 or counts['tests'] == 0 or counts['skipped'] > 0 or counts['failures'] > 0
                failed |= bad
                summary['modules'].append({'module': module, **counts, 'exit_code': result.returncode})
                print(f'{module}: {counts}', flush=True)
            if sum(item.get('tests', 0) for item in summary['modules']) != summary['selected']:
                summary['error'] = 'Executed test count does not match collection'
                failed = True
            status = int(failed)
        except (Exception, KeyboardInterrupt) as error:
            summary['error'] = str(error).replace(self.password, '[redacted]')
            print(summary['error'], file=sys.stderr)
        finally:
            try:
                self.cleanup()
            except Exception as error:
                summary['cleanup_error'] = str(error).replace(self.password, '[redacted]')
                print(summary['cleanup_error'], file=sys.stderr)
                status = 1
            summary['exit_code'] = status
            self.save('summary.json', json.dumps(summary, indent=2))
        return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT/'.local/postgres-tests'/uuid4().hex)
    args = parser.parse_args()
    print('Reports: ' + str(args.output.resolve()), flush=True)
    return Runner(args.output).run()


if __name__ == '__main__':
    raise SystemExit(main())
