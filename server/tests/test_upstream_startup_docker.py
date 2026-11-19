"""Opt-in checks against pinned images: ROKORAG_TEST_DOCKER=1 pytest this file."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from uuid import uuid4
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = json.loads((ROOT / 'deployment/swarm/stack.template.json').read_text())


@unittest.skipUnless(os.environ.get('ROKORAG_TEST_DOCKER') == '1', 'Requires local pinned Docker images')
class UpstreamStartupDockerTests(unittest.TestCase):
    def docker(self, *args, check=True, timeout=90):
        result = subprocess.run(['docker', *args], capture_output=True, timeout=timeout)
        if check and result.returncode:
            self.fail(f'Docker test command failed: {args}\n{result.stdout.decode(errors="replace")}\n{result.stderr.decode(errors="replace")}')
        return result

    def remove(self, name):
        self.docker('rm', '--force', '--volumes', name, check=False)

    def stage(self, name, service, directory, values, *, stub=False):
        script = directory / 'start.sh'
        script.write_bytes((ROOT / 'deployment/swarm' / f'{service}-start.sh').read_bytes().replace(b'\r\n', b'\n'))
        self.docker('cp', str(script), name + ':/start.sh')
        secrets = directory / 'secrets'
        secrets.mkdir()
        for key, value in values.items():
            (secrets / key).write_bytes(value)
        self.docker('cp', str(secrets), name + ':/run/secrets')
        if stub:
            target = '/usr/local/bin/docker-entrypoint.sh' if service == 'rabbitmq' else '/root/signoz-community'
            variables = TEMPLATE['services'][service]['x-rokorag-secret-script']
            body = '#!/bin/sh\nprintf "%s\\0" ' + ' '.join('"$' + key + '"' for key in variables) + ' "$@" "$$"\n'
            executable = directory / 'probe.sh'
            executable.write_text(body, encoding='utf-8', newline='\n')
            self.docker('cp', str(executable), name + ':' + target)

    def test_scripts_preserve_secret_bytes_arguments_and_exec_pid(self):
        """
        GIVEN the upstream startup docker case configured with arguments.
        WHEN self.docker() runs.
        THEN code equals b'1' and result.stdout equals b''.
        """
        value = b" space ' \" $HOME $(touch /tmp/injected) `id` ; \\ .\nline two\n\n"
        arguments = ['argument with spaces', '$(literal)', '']
        for service in ('rabbitmq', 'signoz'):
            variables = TEMPLATE['services'][service]['x-rokorag-secret-script']
            for missing in (None, *variables.values()):
                with self.subTest(service=service, missing=missing), tempfile.TemporaryDirectory() as temp:
                    name = 'rr-startup-test-' + uuid4().hex[:12]
                    self.addCleanup(self.remove, name)
                    target = '/usr/local/bin/docker-entrypoint.sh' if service == 'rabbitmq' else '/root/signoz-community'
                    self.docker('create', '--name', name, '--pull', 'never', '--network', 'none',
                                '--entrypoint', '/bin/sh', TEMPLATE['services'][service]['image'], '-c',
                                f'chmod 755 {target}; exec /bin/sh /start.sh "$@"', '--', *arguments)
                    values = {key: value for key in variables.values() if key != missing}
                    self.stage(name, service, Path(temp), values, stub=True)
                    result = self.docker('start', '--attach', name, check=False)
                    code = self.docker('inspect', '--format', '{{.State.ExitCode}}', name).stdout.strip()
                    if missing:
                        self.assertEqual(code, b'1')
                        self.assertEqual(result.stdout, b'')
                        self.assertIn(missing.encode(), result.stderr)
                        self.assertNotIn(value, result.stderr)
                    else:
                        self.assertEqual(code, b'0', result.stderr)
                        self.assertEqual(result.stdout.split(b'\0')[:-1],
                                         [value] * len(variables) + [arg.encode() for arg in arguments] + [b'1'])
                    self.remove(name)

    def test_rabbitmq_starts_and_restarts_with_existing_data(self):
        """
        GIVEN upstream startup docker with existing data.
        WHEN self.fail() runs.
        THEN RabbitMQ starts and restarts with existing data.
        """
        with tempfile.TemporaryDirectory() as temp:
            name = 'rr-rabbit-test-' + uuid4().hex[:12]
            self.addCleanup(self.remove, name)
            self.docker('create', '--name', name, '--hostname', name, '--pull', 'never', '--network', 'none',
                        '-e', 'RABBITMQ_DEFAULT_USER=smoke', '-e', 'RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS=+S 2:2',
                        '--entrypoint', '/bin/sh', TEMPLATE['services']['rabbitmq']['image'],
                        '/start.sh', 'rabbitmq-server')
            self.stage(name, 'rabbitmq', Path(temp), {'POSTGRES_PASSWORD': b'smoke-only-password'})
            for attempt in range(2):
                self.docker('start' if attempt == 0 else 'restart', name)
                deadline = time.monotonic() + 90
                while True:
                    result = self.docker('exec', name, 'rabbitmq-diagnostics', '-q', 'ping', check=False)
                    if result.returncode == 0:
                        break
                    if time.monotonic() >= deadline:
                        self.fail('Disposable RabbitMQ did not become ready')
                    time.sleep(2)
                # Authentication checks the initialized database, not just process liveness.
                self.docker('exec', name, 'rabbitmqctl', 'await_startup')
                self.docker('exec', name, 'rabbitmqctl', 'authenticate_user', 'smoke', 'smoke-only-password')

    def test_signoz_starts_and_restarts_with_isolated_dependencies(self):
        """
        GIVEN upstream startup docker with isolated dependencies.
        WHEN self.fail() runs.
        THEN signoz starts and restarts with isolated dependencies.
        """
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            base = ROOT / 'deployment/signoz'
            source = yaml.safe_load((base / 'compose.yaml').read_text())
            names = ('keeper', 'clickhouse-user-scripts', 'clickhouse', 'schema-migrator', 'signoz')
            services = {name: source['services'][name] for name in names}
            volume_names = set()
            for name, service in services.items():
                for key in ('container_name', 'ports', 'labels'):
                    service.pop(key, None)
                service['networks'] = ['smoke']
                service['restart'] = 'no'
                mounts = []
                for mount in service.get('volumes', []):
                    path, target, *flags = mount.split(':')
                    if not path.startswith('.'):
                        volume_names.add(path)
                        mounts.append(mount)
                mounts.append('fixtures:/smoke:ro')
                service['volumes'] = mounts
            services['keeper']['entrypoint'] = ['/usr/bin/clickhouse-keeper', '--config-file=/smoke/keeper.yaml']
            services['clickhouse']['environment']['CLICKHOUSE_CONFIG'] = '/smoke/config.yaml'
            signoz = services['signoz']
            signoz['entrypoint'] = ['/bin/sh', '/smoke/startup.sh']
            signoz['command'] = ['server']
            signoz['volumes'].append('fixtures:/run/secrets:ro')
            environment = signoz['environment']
            environment.update(SIGNOZ_GLOBAL_EXTERNAL__URL='http://localhost',
                               SIGNOZ_USER_ROOT_EMAIL='smoke@example.com', SIGNOZ_USER_ROOT_ORG_NAME='smoke')
            secret_names = TEMPLATE['services']['signoz']['x-rokorag-secret-script']
            for key in secret_names:
                environment.pop(key)
                (directory / key).write_text('Smoke-only-credential-123!-' + key)
            script = directory / 'startup.sh'
            script.write_bytes((ROOT / 'deployment/swarm/signoz-start.sh').read_bytes().replace(b'\r\n', b'\n'))
            for source_path in ('keeper/keeper.yaml', 'clickhouse/config.yaml', 'clickhouse/functions.yaml'):
                (directory / Path(source_path).name).write_bytes((base / source_path).read_bytes())
            fixture_volume = 'rr-signoz-fixtures-' + uuid4().hex[:12]
            fixture = {'services': services, 'networks': {'smoke': {}},
                       'volumes': {**{name: {} for name in volume_names},
                                   'fixtures': {'external': True, 'name': fixture_volume}}}
            path = directory / 'compose.yaml'
            path.write_text(yaml.safe_dump(fixture), encoding='utf-8')
            command = ('compose', '--project-name', 'rr-signoz-test-' + uuid4().hex[:12], '--file', str(path))
            seed = 'rr-signoz-seed-' + uuid4().hex[:12]
            try:
                self.docker('volume', 'create', fixture_volume)
                self.docker('create', '--name', seed, '--network', 'none', '--pull', 'never',
                            '--mount', f'type=volume,source={fixture_volume},target=/smoke',
                            '--entrypoint', '/bin/sh', TEMPLATE['services']['signoz']['image'], '-c', 'true')
                self.docker('cp', str(directory) + '/.', seed + ':/smoke')
                self.remove(seed)
                self.docker(*command, 'up', '--detach', '--wait', '--wait-timeout', '240', '--pull', 'never', timeout=300)
                self.docker(*command, 'exec', '-T', 'signoz', 'wget', '--spider', '-q', 'http://localhost:8080/api/v1/health')
                self.docker(*command, 'restart', 'signoz')
                deadline = time.monotonic() + 90
                while True:
                    result = self.docker(*command, 'exec', '-T', 'signoz', 'wget', '--spider', '-q',
                                         'http://localhost:8080/api/v1/health', check=False)
                    if result.returncode == 0:
                        break
                    if time.monotonic() >= deadline:
                        self.fail('Disposable SigNoz did not become ready after restart')
                    time.sleep(2)
            except Exception as error:
                logs = self.docker(*command, 'logs', '--no-color', '--tail', '60', 'signoz', check=False)
                raise AssertionError(logs.stdout.decode(errors='replace')) from error
            finally:
                self.docker(*command, 'down', '--volumes', '--remove-orphans', timeout=120)
                self.remove(seed)
                self.docker('volume', 'rm', fixture_volume, check=False)
