"""Private Databasus access and PostgreSQL backup-user provisioning."""
import argparse
import getpass
import ipaddress
import json
import socket
import socketserver
import subprocess
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path

from scripts.deployment import docker_operations as operations

SETUP_CHECKS = ('scheduled', 'wal_streaming', 'encrypted', 'key_recovery_verified', 'notification_test_passed')


def valid_setup(value):
    return (isinstance(value, dict) and value.get('storage') in ('s3', 'sftp')
            and all(value.get(key) is True for key in SETUP_CHECKS)
            and isinstance(value.get('backup_reference'), str) and bool(value['backup_reference'].strip()))


def readiness_path(settings):
    return operations.state_path(settings).with_suffix('.backups.json')


def read_readiness(settings):
    path = readiness_path(settings)
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict) or value.get('version') != 1 or not valid_setup(value.get('setup')):
            return {}
        return value
    except (OSError, ValueError):
        return {}


def record_evidence(settings, operation, evidence):
    """Record operator verification; never infer protection from container health."""
    raw = evidence.read_bytes()
    report = json.loads(raw)
    if not isinstance(report, dict):
        raise ValueError('Verification evidence must be a JSON object. See docs/records/decisions/backup-design.md.')
    try:
        verified_at = datetime.fromisoformat(report['verified_at'])
        now = datetime.now(timezone.utc)
        if not now - timedelta(days=7) <= verified_at <= now:
            raise ValueError('Verification must have been performed in the last seven days.')
    except (KeyError, TypeError, ValueError):
        raise ValueError('Provide verified_at as a UTC timestamp within the last seven days.') from None
    if operation == 'record-setup':
        checks = SETUP_CHECKS
        if report.get('storage') not in ('s3', 'sftp') or any(report.get(key) is not True for key in checks):
            raise ValueError('Storage, schedule, WAL, encryption, key recovery and notifications must all be verified.')
        if not isinstance(report.get('backup_reference'), str) or not report['backup_reference'].strip():
            raise ValueError('Record the successful initial backup reference.')
        # Store only the known fields; never copy arbitrary credentials from evidence.
        record = {key: report[key] for key in (*checks, 'storage', 'backup_reference')}
        document = {'version': 1, 'setup': record}
    else:
        document = read_readiness(settings)
        if not document.get('setup'):
            raise ValueError('Record backup setup before recording a restore drill.')
        for key, limit in (('data_loss_seconds', 300), ('restore_seconds', 14400)):
            value = report.get(key)
            if type(value) not in (int, float) or not 0 <= value <= limit:
                raise ValueError('The drill must meet five-minute data loss and four-hour recovery targets.')
        if report.get('application_checks_passed') is not True or not isinstance(report.get('backup_reference'), str) or not report['backup_reference'].strip():
            raise ValueError('Record passing application checks and the restored backup reference.')
        record = {key: report[key] for key in ('data_loss_seconds', 'restore_seconds', 'application_checks_passed', 'backup_reference')}
        document['drill'] = record
    record['recorded_at'] = datetime.now(timezone.utc).isoformat()
    record['verified_at'] = verified_at.isoformat()
    record['evidence_sha256'] = operations.digest(raw)
    operations.write_json(readiness_path(settings), document)


def report_readiness(settings):
    try:
        from shared.ingress_client import call
        from scripts.deployment.installation_paths import installation_directory
        config = operations.load_configuration(settings)
        status = call('status', path=installation_directory(config['stack']) / 'backups/control/control.sock')
    except Exception:
        print('INSTALLATION INCOMPLETE: Backup monitoring is unavailable; recovery readiness is UNVERIFIED.')
        print('Open Dashboard > Backups. Operator-recorded JSON is not proof of protection.')
        return False
    print('Database backup status: ' + status['state'])
    for reason in status.get('reasons', []):
        print('  ' + reason)
    if status.get('protected') is not True:
        print('INSTALLATION INCOMPLETE: Complete the checks in Dashboard > Backups.')
        return False
    return True


def container(docker, stack, service):
    ids = docker.run('ps', '--filter', f'label=com.docker.swarm.service.name={stack}_{service}',
                     '--filter', 'status=running', '--format', '{{.ID}}').split()
    if len(ids) != 1:
        raise operations.DeploymentError(f'Expected one running {service} task on the selected Docker node; found {len(ids)}.')
    return ids[0]


def role_sql(password):
    if len(password) < 20 or any(ord(c) < 32 for c in password):
        raise ValueError('Use a backup password of at least 20 characters without control characters.')
    # Never place credentials on the command line or in deployment settings.
    literal = "'" + password.replace("'", "''") + "'"
    return f"""SET standard_conforming_strings = on;
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET password_encryption = 'scram-sha-256';
BEGIN;
CREATE ROLE rokorag_backup LOGIN REPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD {literal};
GRANT CONNECT ON DATABASE postgres TO rokorag_backup;
GRANT EXECUTE ON FUNCTION pg_switch_wal() TO rokorag_backup;
COMMIT;
"""


def managed_role_sql(password, owner):
    """Retry only roles created by this installation, including interrupted setup."""
    sql = role_sql(password)
    if not isinstance(owner, str) or not owner or any(c not in '0123456789abcdef' for c in owner):
        raise ValueError('Invalid backup role ownership identifier.')
    marker = 'rokorag-backup:' + owner
    # Dollar delimiters must not occur inside the generated PL/pgSQL body.
    delimiter = '$rokorag$'
    while delimiter in sql:
        delimiter = delimiter[:-1] + '_$'
    create = sql[sql.index('CREATE ROLE'):sql.index('GRANT CONNECT')].strip()
    return sql[:sql.index('CREATE ROLE')] + f"""SELECT pg_advisory_xact_lock(741503219);
DO {delimiter}
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rokorag_backup') THEN
    {create}
    COMMENT ON ROLE rokorag_backup IS '{marker}';
  ELSIF (SELECT shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = 'rokorag_backup') IS DISTINCT FROM '{marker}' THEN
    RAISE EXCEPTION 'Existing backup role requires explicit adoption; credentials were not changed';
  END IF;
END
{delimiter};
""" + sql[sql.index('GRANT CONNECT'):]


def prepare(docker, config, password, *, owner=None):
    """Create a dedicated role; deliberately refuse to overwrite an existing role."""
    sql = managed_role_sql(password, owner) if owner else role_sql(password)
    pg = container(docker, config['stack'], 'postgres')
    network = json.loads(docker.run('network', 'inspect', config['stack'] + '_swarm'))[0]
    subnets = [str(ipaddress.ip_network(item['Subnet'])) for item in network['IPAM']['Config'] if item.get('Subnet')]
    if not subnets:
        raise operations.DeploymentError('Cannot determine the private Swarm subnet for replication access.')
    user = config['settings'].get('POSTGRES_USER', 'rokorag')
    docker.run('exec', '-i', pg, 'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-U', user, '-d', 'postgres', input=sql)
    # Existing PGDATA volumes need the replication rule too; initdb scripts alone
    # would silently leave upgrades without working physical backups.
    rules = '\n'.join(f'host replication rokorag_backup {subnet} scram-sha-256' for subnet in subnets)
    hba = docker.run('exec', pg, 'psql', '-X', '-At', '-U', user, '-d', 'postgres', '-c', 'SHOW hba_file').strip()
    docker.run('exec', '-i', pg, 'sh', '-c',
               'set -eu; while IFS= read -r rule; do grep -qxF "$rule" "$1" || printf "%s\\n" "$rule" >> "$1"; done',
               'sh', hba, input=rules + '\n')
    docker.run('exec', pg, 'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-U', user, '-d', 'postgres',
               '-c', 'SELECT pg_reload_conf();')


def serve_ui(docker, task, port):
    """Forward only localhost via the operator's authenticated Docker connection.

    No Swarm port, ingress route, Docker socket mount or additional image is used.
    The byte stream also supports WebSockets and streamed backup downloads.
    """
    command = docker.command(['exec', '-i', task, 'bash', '-c',
        'exec 3<>/dev/tcp/127.0.0.1/4005; cat <&3 & reader=$!; '
        'trap \'kill "$reader" 2>/dev/null || true\' EXIT; cat >&3'])

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(120)
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL)

            def upload():
                try:
                    while data := self.request.recv(65536):
                        process.stdin.write(data)
                        process.stdin.flush()
                except (OSError, ValueError):
                    pass
                finally:
                    process.stdin.close()

            worker = threading.Thread(target=upload, daemon=True)
            worker.start()
            try:
                while data := process.stdout.read1(65536):
                    self.request.sendall(data)
            except OSError:
                pass
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                process.stdout.close()
                try:
                    self.request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                worker.join(timeout=5)

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    with Server(('127.0.0.1', port), Handler) as server:
        print(f'Databasus: http://127.0.0.1:{port} — keep this command open; Ctrl+C closes access.', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['prepare', 'ui', 'status', 'record-setup', 'record-drill'])
    parser.add_argument('--evidence', type=Path, help='Operator verification JSON for record-setup or record-drill; see docs/records/decisions/backup-design.md.')
    parser.add_argument('--config', type=operations.Path,
                        default=operations.WSL_CONFIG if operations.WSL_CONFIG.exists() else operations.DEFAULT_CONFIG)
    parser.add_argument('--port', type=int, default=14005, help='Local-only UI port (default 14005).')
    args = parser.parse_args(argv)
    try:
        if not 1024 <= args.port <= 65535:
            raise ValueError('Choose a local UI port between 1024 and 65535.')
        config = operations.load_configuration(args.config)
        docker = operations.Docker(config)
        operations.verify_installation_engine(docker, config, args.config)
        if args.operation in {'record-setup', 'record-drill'}:
            if args.evidence is None:
                raise ValueError('--evidence is required; see docs/records/decisions/backup-design.md for the verification report format.')
            task = container(docker, config['stack'], 'databasus')
            docker.run('exec', task, 'databasus', 'healthcheck')
            record_evidence(args.config, args.operation, args.evidence)
            report_readiness(args.config)
        elif args.operation == 'prepare':
            password = getpass.getpass('New rokorag_backup password (save in your password manager): ')
            if getpass.getpass('Repeat password: ') != password:
                raise ValueError('Passwords do not match; nothing changed.')
            prepare(docker, config, password)
            print('Backup role created. Configure postgres:5432, user rokorag_backup in Databasus. See docs/records/decisions/backup-design.md.')
        elif args.operation == 'ui':
            serve_ui(docker, container(docker, config['stack'], 'databasus'), args.port)
        else:
            task = container(docker, config['stack'], 'databasus')
            docker.run('exec', task, 'databasus', 'healthcheck')
            print('Databasus is serving.')
            return 0 if report_readiness(args.config) else 2
        return 0
    except (operations.DeploymentError, ValueError, OSError) as error:
        print(str(error))
        return 1
