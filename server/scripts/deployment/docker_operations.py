# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Saved-configuration Swarm deployments; no Compose or dotenv at update time."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from shared.crawl_rules import parse_exclude_patterns
from shared.indexing_config import validate_scan_settings
from shared.docling_config import load_docling_overrides
from deployment.swarm.docker_target import label as docker_target_label
from scripts.deployment.workflow import ConsoleUI
from scripts.deployment.requests import DeploymentRequest
from scripts.deployment.installation_paths import installed_release, installation_directory, runtime_directory, settings_path

DEFAULT_CONFIG = settings_path(ROOT)
WSL_CONFIG = DEFAULT_CONFIG if installed_release(ROOT) else ROOT / '.local/swarm/rokorag-wsl-development.json'
DEFAULT_STATE = ROOT / '.local/swarm/rokorag-development.state.json'
SCHEMA = ROOT / 'deployment/swarm/development.schema.json'
TEMPLATE = ROOT / 'deployment/swarm/stack.template.json'
EDITABLE_FIELDS = ('version','stack','docker_context','observability','native_agent','insecure_local_development','settings')
STATE_FIELDS = ('secrets','images','image_inputs','completed_jobs','volumes','service_fingerprints','native_pairing','tde')
SECRET_KEYS = {
    'POSTGRES_PASSWORD', 'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD',
    'BIFROST_MASTER_KEY', 'BIFROST_SALT_KEY', 'CONSOLE_OIDC_CLIENT_SECRET',
    'OAUTH2_PROXY_CLIENT_SECRET', 'OAUTH2_PROXY_COOKIE_SECRET',
    'BIFROST_OIDC_CLIENT_SECRET', 'BIFROST_OIDC_STATE_SECRET',
    'SIGNOZ_TOKENIZER_JWT_SECRET', 'SIGNOZ_USER_ROOT_PASSWORD',
}
VARIABLE = re.compile(r'\$\{([A-Z][A-Z0-9_]*)(?:(:-|:\?)([^}]*))?\}')
SECRET = re.compile(r'@@SECRET:([A-Z0-9_]+)@@')
JOBS = {'one-time-db-migrate', 'one-time-clickhouse-user-scripts', 'one-time-signoz-schema-migrator'}
OBSERVABILITY = {'keeper', 'one-time-clickhouse-user-scripts', 'clickhouse', 'one-time-signoz-schema-migrator', 'signoz', 'otel-collector'}
NATIVE = {'native-gateway', 'native-configuration-worker', 'keycloak-audit-worker'}


class DeploymentError(RuntimeError):
    pass


def digest(value: bytes | str) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def write_json(path: Path, value: object) -> None:
    from shared.native_enrollment import atomic_write
    from shared.public_urls import persistent_configuration
    value = persistent_configuration(value)
    atomic_write(path, json.dumps(value, indent=2, sort_keys=True) + '\n')


def state_path(settings_path: Path) -> Path:
    document = json.loads(settings_path.read_text(encoding='utf-8')) if settings_path.is_file() else {}
    if document.get('stack') and settings_path.resolve().parent == installation_directory(document['stack']).resolve():
        return settings_path.parent / 'state.json'
    if installed_release(ROOT):
        document = json.loads(settings_path.read_text(encoding='utf-8'))
        return installation_directory(document['stack']) / 'state.json'
    if settings_path.resolve() == DEFAULT_CONFIG.resolve():
        return DEFAULT_STATE
    return DEFAULT_STATE.with_name(settings_path.stem+'-'+digest(str(settings_path.resolve()))[:12]+'.state.json')


def save_state(path: Path, config: dict) -> None:
    write_json(path, {'state_version':1,
                     'installation':{key:config[key] for key in ('stack','docker_context','wsl_distribution') if key in config},
                     **({'engine_id': config['_engine_id']} if config.get('_engine_id') else {}),
                     **{key:config.get(key,{}) for key in STATE_FIELDS}})


def verify_installation_engine(docker, config, settings):
    saved = state_path(settings)
    recorded = json.loads(saved.read_text()).get('engine_id') if saved.exists() else None
    if not installed_release(ROOT) and not recorded:
        return
    engine = json.loads(docker.run('info', '--format', '{{json .}}')).get('ID')
    if not engine or (recorded and recorded != engine):
        raise DeploymentError('Docker engine identity differs from the saved installation; no deployment changes were made.')
    config['_engine_id'] = engine


def setting_help(key: str) -> str:
    schema = json.loads(SCHEMA.read_text(encoding='utf-8'))
    key = key.removeprefix('settings.')
    entry = schema['properties']['settings']['properties'].get(key) or schema['properties'].get(key)
    if not entry:
        raise DeploymentError(f'Unknown setting {key}. See docs/reference/settings.md for the setting list.')
    return entry['description']


def read_settings(path: Path, *, identity_mode: str | None = None) -> dict:
    """Read a Swarm profile and reject profiles owned by a different runtime."""
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except json.JSONDecodeError as error:
        raise DeploymentError(f'{path}: invalid JSON at line {error.lineno}, column {error.colno}. Check commas and double quotes; JSON does not allow comments. See docs/reference/settings.md.') from None
    if not isinstance(document,dict): raise DeploymentError(f'{path}: expected a JSON object')
    runtime = document.pop('runtime', 'linux-swarm')
    if runtime == 'wsl-containers':
        raise DeploymentError('Use rokorag-deploy apply --config on Windows for this WSL Containers profile.')
    if runtime != 'linux-swarm':
        raise DeploymentError(f'{path}: unrecognized deployment runtime')
    unknown = set(document) - set(EDITABLE_FIELDS) - {'$schema','_instructions','wsl_distribution','wsl_runtime_sid','image_repository_prefix','ingress','backup_storage'}
    if unknown: raise DeploymentError(f'{path}: unexpected fields {", ".join(sorted(unknown))}; deployment bookkeeping belongs in the state file')
    missing = set(EDITABLE_FIELDS) - set(document)
    if missing: raise DeploymentError(f'{path}: missing fields {", ".join(sorted(missing))}; see docs/reference/settings.md')
    config = {key:document[key] for key in EDITABLE_FIELDS}
    if 'backup_storage' in document:
        from .export_storage import validate_paths
        config['backup_storage'] = validate_paths(document['backup_storage'])
    if document.get('ingress'):
        if isinstance(document['ingress'], dict) and 'port' in document['ingress']:
            raise DeploymentError('A custom HTTPS port is supported only by the Windows deployment.')
        from shared.ingress import validate
        config['ingress'] = validate(document['ingress'])
    if 'image_repository_prefix' in document:
        from scripts.deployment.release_artifacts import validate_repository_prefix
        try:
            config['image_repository_prefix'] = validate_repository_prefix(document['image_repository_prefix'])
        except ValueError as error:
            raise DeploymentError(str(error)) from error
    if 'wsl_runtime_sid' in document:
        from scripts.setup.runtime_wsl import validate_sid
        config['wsl_runtime_sid'] = validate_sid(document['wsl_runtime_sid'])
        if not document.get('wsl_distribution'):
            raise DeploymentError('wsl_runtime_sid requires a WSL distribution.')
    if 'wsl_distribution' in document:
        distribution = document['wsl_distribution']
        if not isinstance(distribution, str) or not distribution.strip() or any(ord(c) < 32 for c in distribution):
            raise DeploymentError('wsl_distribution must be a non-empty distribution name.')
        config['wsl_distribution'] = distribution
    if not isinstance(config['settings'],dict):
        raise DeploymentError(f'{path}: settings must be an object containing setting names and literal values')
    from shared.public_urls import settings_for
    try:
        config['settings'] = settings_for(config)
    except ValueError as error:
        raise DeploymentError(str(error)) from error
    # Previous releases stored OpenAI tunnel settings in the installation file.
    # They cannot configure the Cloudflare connection and are removed on upgrade.
    for key in ('ROKORAG_CHAT_ISSUER', 'ROKORAG_CHAT_TUNNEL_ID', 'ROKORAG_CHAT_REDIRECT_URI'):
        config['settings'].pop(key, None)
    if identity_mode is not None:
        config['settings']['MCP_IDENTITY_MODE'] = identity_mode
    for key in ('stack','docker_context'):
        if not isinstance(config[key],str) or not config[key].strip():
            raise DeploymentError(f'{path}: {key} must be a non-empty string. {setting_help(key)}')
    validate_profile_settings(config, path)
    return config


def validate_profile_settings(config: dict, path: Path) -> None:
    """Check normalized application settings and derive consistent Native and stack defaults.

    Both executors pass their common service configuration here before rendering.
    Invalid literal values or contradictory feature selections stop the deployment.
    """
    validate_config(config)
    schema = json.loads(SCHEMA.read_text(encoding='utf-8'))
    for key, value in config['settings'].items():
        entry = schema['properties']['settings']['properties'].get(key)
        if not entry:
            raise DeploymentError(f'{path}: unknown setting settings.{key}; see docs/reference/settings.md')
        if not isinstance(value,str) or '${' in value:
            raise DeploymentError(f'{path}: settings.{key} must contain a literal string value, not a reference. {setting_help(key)}')
        if entry.get('pattern') and not re.fullmatch(entry['pattern'],value):
            raise DeploymentError(f'{path}: invalid settings.{key}. {setting_help(key)}')
        if 'enum' in entry and value not in entry['enum']:
            raise DeploymentError(f'{path}: invalid settings.{key}. {setting_help(key)}')
    for key in ('observability','native_agent','insecure_local_development'):
        if type(config[key]) is not bool:
            raise DeploymentError(f'{path}: {key} must be true or false. {setting_help(key)}')
    for key in ('STACK_NAME','NATIVE_AGENT_CLIENT_MODE'):
        expected = config['stack'] if key == 'STACK_NAME' else ('grpc' if config['native_agent'] else 'logging')
        if config['settings'].get(key,expected) != expected:
            raise DeploymentError(f'{path}: {key} conflicts with the installation options. {setting_help(key)}')
        config['settings'][key] = expected


def load_configuration(path: Path, *, identity_mode: str | None = None) -> dict:
    config = read_settings(path, identity_mode=identity_mode)
    saved = state_path(path)
    if saved.exists():
        state = json.loads(saved.read_text(encoding='utf-8'))
        if state.get('state_version') != 1: raise DeploymentError(f'{saved}: unsupported state version')
        if state['installation'] != {key:config[key] for key in ('stack','docker_context','wsl_distribution') if key in config}:
            raise DeploymentError(f'{path}: stack or docker_context differs from this installation. Restore its previous value; use a separate settings file for a new installation.')
    else:
        state = {}
    config.update({key:state.get(key,{}) for key in STATE_FIELDS})
    from shared.bifrost_settings import canonical_settings
    # Reuse the original Docker secret name and fingerprint without rotating it.
    config['secrets'] = canonical_settings(config['secrets'])
    if state.get('engine_id'):
        config['_engine_id'] = state['engine_id']
    return config


def interpolate(value: object, settings: dict[str, str]) -> object:
    if isinstance(value, dict):
        return {k: interpolate(v, settings) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, settings) for v in value]
    if not isinstance(value, str):
        return value
    def replace(match: re.Match[str]) -> str:
        key, operation, default = match.groups()
        if key in SECRET_KEYS:
            return f'@@SECRET:{key}@@'
        if settings.get(key):
            return str(settings[key])
        if operation == ':-':
            return default
        raise DeploymentError(f'Missing configuration setting: {key}. Set settings.{key} in your settings JSON; run scripts/deploy.py explain {key} for guidance.')
    return VARIABLE.sub(replace, value).replace('$$', '$')


def validate_config(config: dict) -> None:
    settings = config['settings']
    from shared.backup_access import backup_port
    try:
        backups_port = backup_port(settings.get('BACKUPS_HTTPS_PORT', '8445'))
    except ValueError as error:
        raise DeploymentError(str(error)) from error
    if config.get('ingress') and any(str(backups_port) == value for key, value in settings.items()
                                   if key.endswith('_HOST_PORT') or key == 'TRAEFIK_DASHBOARD_PORT'):
        raise DeploymentError('BACKUPS_HTTPS_PORT conflicts with another configured service port.')
    if settings.get('BACKUPS_ENABLED', 'true') not in {'true', 'false'}:
        raise DeploymentError('BACKUPS_ENABLED must be true or false')
    if not re.fullmatch(r'[1-9][0-9]{0,6}', settings.get('BACKUPS_WAL_LIMIT_MB', '10240')):
        raise DeploymentError('BACKUPS_WAL_LIMIT_MB must be a positive number of MB (at most 7 digits)')
    mode = settings.get('MCP_AUTH_MODE', 'native_single_user')
    if mode in {'local_ad', 'entra'}:
        raise DeploymentError('Local AD and Entra chat authentication: To Be Implemented')
    if mode != 'native_single_user':
        raise DeploymentError('MCP_AUTH_MODE must be native_single_user; unauthenticated development search was removed')
    identity_mode = settings.get('MCP_IDENTITY_MODE')
    if identity_mode not in {'native_single_user', 'entra', 'okta'}:
        raise DeploymentError('MCP_IDENTITY_MODE must explicitly select native_single_user or entra (legacy okta is Claude-only)')
    if settings.get('MCP_DOCUMENT_AUTHZ_STUB', 'false') == 'true':
        raise DeploymentError('MCP_DOCUMENT_AUTHZ_STUB must be false. Every installation requires Native file authorization.')
    if identity_mode == 'okta' and settings.get('MCP_OPENAI_ENABLED', 'true') == 'true':
        raise DeploymentError('Legacy Okta chat identity requires MCP_OPENAI_ENABLED=false')
    if settings.get('MCP_ENABLED', 'false') not in {'true', 'false'}:
        raise DeploymentError('MCP_ENABLED must be true or false')
    if settings.get('MCP_ENABLED') == 'true' and mode == 'native_single_user':
        from shared.chat_configuration import chat_configuration
        try:
            desired_chat = chat_configuration(config)
        except ValueError as error:
            raise DeploymentError(str(error)) from None
        if not config.get('native_agent'):
            raise DeploymentError('Native chat authentication requires the Native Agent')
    from deployment.swarm.concurrency import validate
    validate(config['settings'])
    if 'INDEXING_EXCLUDE_PATTERNS' in config['settings']:
        try:
            parse_exclude_patterns(config['settings']['INDEXING_EXCLUDE_PATTERNS'])
        except (ValueError, TypeError) as error:
            raise DeploymentError(f'Invalid INDEXING_EXCLUDE_PATTERNS: {error}') from None
    if config.get('version') != 1:
        raise DeploymentError('Unsupported deployment configuration version')
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,30}', config['stack']):
        raise DeploymentError('Invalid stack name')
    forbidden = SECRET_KEYS | {'DATABASE_URL', 'ROKORAG_DATABASE_URL', 'IDENTITY_SETUP_TOKEN'}
    if forbidden.intersection(config['settings']) or any(key.endswith('_API_KEY') for key in settings):
        raise DeploymentError('Deployment configuration must not contain credentials')
    if config['settings'].get('APP_ENV') != 'development':
        raise DeploymentError('This migration profile currently supports development only')
    if not config.get('insecure_local_development') and not config.get('ingress'):
        raise DeploymentError('The current HTTP development profile must be explicitly selected')
    if config.get('ingress'):
        from shared.ingress import validate
        validate(config['ingress'])


class Docker:
    """Build and run Docker CLI commands for local or saved deployment targets.

    Pass a context name, a saved deployment mapping, or None to use the Docker
    CLI's engine selection. Commands run only when requested through the wrapper.
    """

    def __init__(self, context: str | dict | None):
        """Select the command prefix without contacting the Docker engine."""
        config = context if isinstance(context, dict) else {'docker_context': context}
        self.distribution = config.get('wsl_distribution')
        self.runtime_sid = config.get('wsl_runtime_sid')
        from scripts.setup.runtime_wsl import prefix
        self.wsl_prefix = prefix(self.runtime_sid)
        if self.distribution:
            if sys.platform != 'win32':
                raise DeploymentError('The saved WSL Docker target requires a Windows host. Select a Docker context on this host.')
            self.prefix = self.wsl_prefix + ['--distribution', self.distribution, '--exec',
                           'env', '-u', 'DOCKER_CONTEXT', '-u', 'DOCKER_HOST', '-u', 'DOCKER_TLS_VERIFY',
                           '-u', 'DOCKER_CERT_PATH', 'docker', '--host', 'unix:///var/run/docker.sock']
        elif context is None:
            self.prefix = ['docker']
        else:
            self.prefix = ['docker', '--context', config['docker_context']]

    def command(self, args):
        converted = []
        for argument in args:
            # Build/copy inputs are local Windows paths; container paths and command
            # payloads remain untouched. Ask WSL for its actual drive mount mapping.
            if self.distribution and re.match(r'^[A-Za-z]:[\\/]', argument):
                mapped = subprocess.run(self.wsl_prefix + ['-d', self.distribution, '--exec', 'wslpath', '-a', '-u', argument],
                                        capture_output=True, text=True, timeout=10)
                if mapped.returncode:
                    raise DeploymentError('Cannot translate a local file path for the selected WSL distribution.')
                argument = mapped.stdout.strip()
            converted.append(argument)
        return self.prefix + converted

    def run(self, *args: str, input: str | bytes | None = None, check: bool = True, stream: bool = False,
            show_stderr: bool = False) -> str:
        try:
            result = subprocess.run(self.command(args), input=input,
                                    capture_output=not stream, text=not isinstance(input, bytes), cwd=ROOT,
                                    timeout=15 if args and args[0] == 'info' else None)
        except subprocess.TimeoutExpired:
            if not self.distribution or not args or args[0] != 'info':
                raise DeploymentError('Docker engine connection timed out. Check the saved Docker target; the engine state could not be determined.') from None
            print(f'WSL Docker has not responded after 15 seconds. It may still be starting; '
                  f'retrying the same target ({self.distribution}) for up to 45 more seconds...', flush=True)
            try:
                result = subprocess.run(self.command(args), input=input,
                                        capture_output=not stream, text=not isinstance(input, bytes), cwd=ROOT,
                                        timeout=45)
            except subprocess.TimeoutExpired:
                from deployment.swarm.docker_target import wsl_connection_diagnostic
                raise DeploymentError('Docker engine connection timed out after the WSL startup retry. '
                                      + wsl_connection_diagnostic(self.distribution, self.runtime_sid)) from None
        if check and result.returncode:
            if self.distribution and args and args[0] == 'info':
                from deployment.swarm.docker_target import wsl_connection_diagnostic
                raise DeploymentError(wsl_connection_diagnostic(self.distribution, self.runtime_sid))
            # Opt in only for commands whose stderr contains no credentials.
            # Never include stdout: TDE key generation returns key bytes there.
            message = f'Docker {args[0]} {args[1] if len(args)>1 else ""} failed (exit {result.returncode})'
            if show_stderr and result.stderr:
                detail = result.stderr.decode(errors='replace') if isinstance(result.stderr, bytes) else result.stderr
                message += '\n' + detail.strip()
            raise DeploymentError(message)
        output = result.stdout or ''
        if args[:2] == ('image', 'load') and not stream:
            diagnostic = getattr(result, 'stderr', '') or ''
            combined = (output.decode() if isinstance(output, bytes) else output) + (diagnostic.decode() if isinstance(diagnostic, bytes) else diagnostic if isinstance(diagnostic, str) else '')
            if any(marker in combined.lower() for marker in ('error unpacking', 'failed to extract', 'no space left', 'apply layer error')):
                raise DeploymentError('Docker could not unpack bundled images. Check free space under /var/lib/docker and /var/lib/containerd, then retry.')
        if check and args and args[0] == 'info' and output:
            try:
                metadata = json.loads(output)
            except (ValueError, TypeError):
                metadata = None
            if isinstance(metadata, dict) and (metadata.get('ServerErrors') or
                    ('OSType' in metadata and not metadata.get('OSType')) or
                    ('LocalNodeState' in metadata and not metadata.get('LocalNodeState'))):
                raise DeploymentError('Cannot reach the saved Docker engine. Docker returned no valid server information; check its connection.')
        return output.decode() if isinstance(output, bytes) else output

    def inspect(self, kind: str, name: str) -> dict | None:
        result = self.run(kind, 'inspect', name, check=False)
        objects = json.loads(result) if result.strip() else []
        return objects[0] if objects else None

    def services(self, names: list[str]) -> dict:
        objects = json.loads(self.run('service','inspect',*names,check=False) or '[]')
        return {service['Spec']['Name']:service for service in objects}


def linux_bind(path: str, distribution: str | None = None, runtime_sid: str | None = None) -> str:
    path = path.replace('\\', '/')
    if re.match(r'^[A-Za-z]:/', path):
        if distribution:
            from scripts.setup.runtime_wsl import prefix
            mapped = subprocess.run(prefix(runtime_sid) + ['-d', distribution, '--exec', 'wslpath', '-a', '-u', path],
                                    capture_output=True, text=True, timeout=10)
            if mapped.returncode or not mapped.stdout.strip().startswith('/'):
                raise DeploymentError('Cannot translate bind mount into the selected WSL distribution.')
            return mapped.stdout.strip()
        return '/run/desktop/mnt/host/' + path[0].lower() + path[2:]
    return path


def render(config: dict, *, defer_native_credentials: bool = False, release_root: Path | None = None,
           include_direct_mcp: bool = True) -> tuple[dict, dict, dict[str, bytes]]:
    """Resolve a saved installation into services, builds and mounted config bytes.

    Windows can validate the service graph before enrollment by deferring the
    gateway identity. The executor must attach that identity before deployment.
    Runtimes that do not publish the local extension can omit its MCP service.
    """
    root = release_root or ROOT
    from shared.ingress import settings_for
    config = dict(config, settings=settings_for(config))
    validate_config(config)
    from deployment.swarm.concurrency import replica_layout
    parsing_replicas, parsing_workers = replica_layout(config['settings'].get('PARSING_CONCURRENCY', '1'))
    parsing_gpu = config['settings'].get('DOCLING_GPU_UUID', '')
    try:
        load_docling_overrides(root / 'deployment/docling.toml')
    except ValueError as error:
        raise DeploymentError(f'deployment/docling.toml: {error}') from None
    template = root / 'deployment/swarm/stack.template.json' if release_root else TEMPLATE
    stack = interpolate(json.loads(template.read_text(encoding='utf-8')), config['settings'])
    from scripts.deployment.identity_maintenance import directory, read
    identity_state = read(directory(config))
    # Console never receives administrator credentials, including during setup.
    for key in ('KEYCLOAK_BOOTSTRAP_ADMIN_USERNAME', 'KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD'):
        stack['services']['console']['environment'].pop(key, None)
    if identity_state.get('account_deleted') or identity_state.get('retired'):
        for key in ('KC_BOOTSTRAP_ADMIN_USERNAME', 'KC_BOOTSTRAP_ADMIN_PASSWORD'):
            stack['services']['keycloak']['environment'].pop(key, None)
    # Databasus is retired: backups are RokoRAG's own encrypted exports, run by the
    # host export service. The template keeps the old service definition, so drop it.
    stack['services'].pop('databasus', None)
    stack['volumes'].pop('databasus_data', None)
    builds, assets = {}, {}
    stack['configs'], stack['secrets'] = {}, {}
    stack['networks']['rokorag']['name'] = config['stack'] + '_swarm'
    stack['networks']['native-access']['name'] = config['stack'] + '_native_access'
    for name in list(stack['services']):
        if name == 'mcp-direct' and not (include_direct_mcp and config.get('ingress') and config['native_agent']
                                        and config['settings'].get('MCP_ENABLED') == 'true'):
            del stack['services'][name]
            continue
        if name == 'docling-audio' and config['settings'].get('DOCLING_AUDIO_ENABLED', 'false') != 'true':
            del stack['services'][name]
            continue
        if name in {'mcp', 'mcp-claude', 'mcp-tunnel-manager'} and config['settings'].get('MCP_ENABLED', 'false') != 'true':
            del stack['services'][name]
            continue
        if (name in OBSERVABILITY and not config['observability']) or (name in NATIVE and not config['native_agent']):
            del stack['services'][name]
            continue
        if name == 'mcp-tunnel-manager' and not config['native_agent']:
            del stack['services'][name]
            continue
        if name == 'mcp' and config['settings'].get('MCP_OPENAI_ENABLED', 'true') != 'true':
            del stack['services'][name]
            continue
        service = stack['services'][name]
        if name == 'postgres':
            from .export_storage import paths as export_paths
            if config.get('_backup_staging_ready', True):
                service.setdefault('volumes', []).append(dict(type='bind', source=export_paths(config)['staging_path'],
                    target='/run/rokorag-backup-export', bind={'propagation': 'rprivate'}))
            service['command'] = ['postgres', '-c', 'wal_level=replica',
                                  '-c', 'shared_preload_libraries=pg_tde',
                                  '-c', 'summarize_wal=on', '-c', 'max_wal_senders=10',
                                  '-c', 'max_replication_slots=10', '-c',
                                  'max_slot_wal_keep_size=' + config['settings'].get('BACKUPS_WAL_LIMIT_MB', '10240') + 'MB']
            service['entrypoint'] = ['/bin/bash', '/run/configs/postgres-start.sh']
            from .tde import directory, KEY_DIRECTORY
            service.setdefault('volumes', []).append({
                'type': 'bind', 'source': str(directory(config)), 'target': KEY_DIRECTORY,
                'bind': {'propagation': 'rprivate'}})
            service.setdefault('volumes', []).extend([
                './swarm/postgres-start.sh:/run/configs/postgres-start.sh:ro',
                './swarm/postgres-init-tde.sh:/docker-entrypoint-initdb.d/00-tde.sh:ro',
            ])
        if name == 'traefik':
            service['command'] = [s.replace(config['stack']+'_rokorag',config['stack']+'_swarm') for s in service['command']]
        if name == 'signoz':
            service['deploy']['labels']['traefik.swarm.network'] = config['stack']+'_swarm'
        if config['observability'] and name not in OBSERVABILITY | NATIVE:
            service['logging'] = {'driver':'fluentd','options':{
                'fluentd-address':'127.0.0.1:'+config['settings']['SIGNOZ_FLUENT_HOST_PORT'],
                'fluentd-async':'true','fluentd-async-reconnect-interval':'1s','tag':'{{.Name}}'}}
        if 'build' in service:
            builds[name] = service.pop('build')
            if name == 'fastembed':
                builds[name].setdefault('args', {})['FASTEMBED_EXTRA'] = (
                    'fastembed-gpu-service' if config['settings'].get('FASTEMBED_GPU_UUID') else 'fastembed-service')
        service['image'] = config['images'].get(name, service['image'])
        from shared.docling_images import image as docling_image
        if name == 'docling':
            service['image'] = docling_image(config['settings'])
        if name == 'docling-audio':
            builds[name]['args']['DOCLING_BASE_IMAGE'] = docling_image(config['settings'])
            builds[name]['args']['DOCLING_TRITON_VERSION'] = '3.7.1' if parsing_gpu else '3.8.0'
        if 'replicas' in service['deploy']:
            service['deploy']['replicas'] = int(service['deploy']['replicas'])
        labels = service['deploy'].setdefault('labels', {})
        labels['com.stowers.rokorag.managed'] = config['stack']
        env = service.setdefault('environment', {})
        if name in {'console', 'rokorag', 'indexing-worker', 'scan-worker', 'docling-model-worker'}:
            env['ROKORAG_PARSING_GPU_UUID'] = parsing_gpu
        if name in {'console', 'rokorag', 'indexing-worker', 'scan-worker'}:
            # Older Linux profiles explicitly enabled transcription by installing the audio service.
            env['ROKORAG_AUDIO_DEFAULT'] = config['settings'].get('DOCLING_AUDIO_DEFAULT', 'true')
            env['ROKORAG_AUDIO_ENABLED'] = config['settings'].get('DOCLING_AUDIO_ENABLED', 'false')
        if name in {'rokorag', 'indexing-worker', 'scan-worker'}:
            env['ROKORAG_AUDIO_URL'] = 'http://docling-audio:5001'
            service.setdefault('volumes', []).append('/var/lib/rokorag/models:/var/lib/rokorag/models:ro')
        if name == 'docling-audio':
            env.update(DOCLING_DEVICE='cuda:0' if parsing_gpu else 'cpu',
                       NVIDIA_VISIBLE_DEVICES=parsing_gpu or 'void',
                       NVIDIA_DRIVER_CAPABILITIES='compute,utility', CUDA_VISIBLE_DEVICES=parsing_gpu,
                       DOCLING_SERVE_ENG_LOC_NUM_WORKERS='1')
        if name == 'console':
            env['ROKORAG_OBSERVABILITY_ENABLED'] = str(config['observability']).lower()
            env['ROKORAG_BACKUPS_BROWSER_ENABLED'] = 'false'
            env['BACKUPS_HTTPS_PORT'] = config['settings'].get('BACKUPS_HTTPS_PORT', '8445')
            env['ROKORAG_PARSING_REPLICAS'] = str(parsing_replicas)
            env['ROKORAG_PARSING_WORKERS'] = str(parsing_workers)
        if name in {'console', 'rokorag', 'mcp-tunnel-manager', 'native-configuration-worker'}:
            env['MCP_ENABLED'] = config['settings'].get('MCP_ENABLED', 'false')
        if name in {'console', 'rokorag'}:
            env['MCP_IDENTITY_MODE'] = config['settings']['MCP_IDENTITY_MODE']
        if name in {'native-configuration-worker', 'mcp', 'mcp-claude', 'mcp-direct', 'rokorag', 'console'} and config['settings'].get('MCP_ENABLED') == 'true':
            env['ROKORAG_CLAUDE_RUNTIME_FILE'] = '/run/rokorag-chat/claude.json'
            env['ROKORAG_OPENAI_RUNTIME_FILE'] = '/run/rokorag-chat/openai.json'
            env['ROKORAG_DIRECT_RUNTIME_FILE'] = '/run/rokorag-chat/direct.json'
            if config.get('ingress'):
                from shared.ingress import public_urls
                env['ROKORAG_DIRECT_ORIGIN'] = public_urls(config['ingress'])['CONSOLE_PUBLIC_URL']
            stack.setdefault('volumes', {})['claude_runtime'] = {}
            service.setdefault('volumes', []).append('claude_runtime:/run/rokorag-chat' + ('' if name == 'native-configuration-worker' else ':ro'))
        if name == 'mcp-claude':
            service['command'] = ['python', '-m', 'mcp_service.claude_supervisor']
            service['healthcheck']['test'] = ['CMD', 'python', '-m', 'mcp_service.claude_supervisor', '--health']
        if name == 'mcp':
            service['command'] = ['python', '-m', 'mcp_service.openai_supervisor']
            service['healthcheck']['test'] = ['CMD', 'python', '-m', 'mcp_service.openai_supervisor', '--health']
        if name == 'rokorag':
            enabled = config['settings'].get('MCP_ENABLED') == 'true'
            mode = config['settings'].get('MCP_AUTH_MODE', 'native_single_user')
            env['MCP_AUTH_MODE'] = mode if enabled else 'disabled'
            env['MCP_DOCUMENT_AUTHZ_STUB'] = config['settings'].get('MCP_DOCUMENT_AUTHZ_STUB', 'false')
            if not enabled:
                env.pop('NATIVE_AGENT_AUTHZ_ADDRESS', None)
                service['volumes'] = [mount for mount in service.get('volumes', [])
                                      if not isinstance(mount, str) or not mount.startswith('query_agent_socket:')]
        if name in {'console', 'rokorag', 'mcp-tunnel-manager'}:
            env['MCP_OPENAI_ENABLED'] = config['settings'].get('MCP_OPENAI_ENABLED', 'true')
            env['MCP_CLAUDE_ENABLED'] = config['settings'].get('MCP_CLAUDE_ENABLED', 'false')
            env['ROKORAG_CLAUDE_ORIGIN'] = config['settings'].get('ROKORAG_CLAUDE_ORIGIN', '').rstrip('/')
        if name in {'mcp', 'mcp-claude', 'mcp-direct', 'mcp-tunnel-manager'}:
            mode = config['settings'].get('MCP_AUTH_MODE', 'native_single_user')
            env['MCP_AUTH_MODE'] = mode
            from shared.chat_configuration import chat_configuration
            desired_chat = chat_configuration(config)
            if name == 'mcp-claude':
                desired_chat = desired_chat['claude']
            if name == 'mcp-direct':
                desired_chat = desired_chat['direct']
            env['ROKORAG_CHAT_ISSUER'] = desired_chat['issuer']
            env['ROKORAG_CHAT_RESOURCE'] = desired_chat['tunnelResource'] or desired_chat['issuer'].rstrip('/') + '/mcp'
        if name == 'native-configuration-worker':
            from shared.chat_configuration import chat_configuration
            env['ROKORAG_NATIVE_CHAT_CONFIGURATION'] = json.dumps(chat_configuration(config), sort_keys=True)
        if name in {'docling', 'fastembed'}:
            key = 'PARSING_CONCURRENCY' if name == 'docling' else 'EMBEDDING_CONCURRENCY'
            replicas, workers = ((parsing_replicas, parsing_workers) if name == 'docling'
                                 else replica_layout(config['settings'].get(key, '1')))
            service['deploy']['replicas'] = replicas
            env_key = 'DOCLING_SERVE_ENG_LOC_NUM_WORKERS' if name == 'docling' else key
            env[env_key] = str(workers)
        if name in {'docling', 'fastembed'}:
            gpu = config['settings'].get(name.upper() + '_GPU_UUID', '')
            env[name.upper() + '_DEVICE'] = ('cuda:0' if name == 'docling' else 'cuda') if gpu else 'cpu'
            env.update(NVIDIA_VISIBLE_DEVICES=gpu or 'void',
                       NVIDIA_DRIVER_CAPABILITIES='compute,utility',
                       CUDA_VISIBLE_DEVICES=gpu)
        templates = {k: str(v) for k,v in env.items() if SECRET.search(str(v))}
        reason = service.pop('x-rokorag-secret-wrapper', None)
        script_secrets = service.pop('x-rokorag-secret-script', None)
        if script_secrets is not None:
            if (name not in {'rabbitmq', 'signoz'} or service.get('entrypoint') !=
                    ['/bin/sh', f'/run/configs/rokorag-{name}-start.sh']):
                raise DeploymentError(f'{name}: entrypoint override bypasses the secret startup script')
            if (not isinstance(script_secrets, dict) or not script_secrets or reason
                    or templates != {key: '@@SECRET:' + str(value) + '@@' for key, value in script_secrets.items()}):
                raise DeploymentError(f'{name}: startup script secret mapping does not match the environment')
            if (f'./swarm/{name}-start.sh:/run/configs/rokorag-{name}-start.sh:ro' not in service.get('volumes', [])
                    or not (root / 'deployment/swarm' / f'{name}-start.sh').is_file()):
                raise DeploymentError(f'{name}: required secret startup script is missing')
        if templates and 'entrypoint' in service and script_secrets is None:
            raise DeploymentError(f'{name}: entrypoint override bypasses the secret environment adapter; use command instead')
        if templates and not reason and script_secrets is None:
            raise DeploymentError(f'{name}: secret environment adapter requires an x-rokorag-secret-wrapper explanation; prefer native file options')
        mounts = service.get('secrets', [])
        keys = sorted({key for v in templates.values() for key in SECRET.findall(v)})
        if templates:
            if script_secrets is None:
                env['ROKORAG_SECRET_ENV'] = json.dumps(templates, sort_keys=True)
            for key in templates:
                del env[key]
            mounted = {mount['target'] for mount in mounts}
            mounts.extend({'source': key, 'target': key} for key in keys if key not in mounted)
        if mounts:
            service['secrets'] = mounts
        for mount in mounts:
            key = mount['source']
            secret_name = config['secrets'].get(key, {}).get('name', f'{config["stack"]}_{key.lower()}_v1')
            stack['secrets'][key] = {'external': True, 'name': secret_name}
        if not config['native_agent']:
            env.pop('ROKORAG_NATIVE_GATEWAY_URL', None)
            networks = service.get('networks', [])
            if isinstance(networks, dict):
                networks.pop('native-access', None)
            else:
                service['networks'] = [name for name in networks if name != 'native-access']
        service['environment'] = {k: str(v).lower() if isinstance(v, bool) else str(v) for k,v in env.items()}
        volumes, configs = [], []
        if name in {'rokorag', 'indexing-worker', 'scan-worker'}:
            defaults = json.loads((root / 'deployment/indexing.json').read_text())
            patterns = parse_exclude_patterns(config['settings'].get(
                'INDEXING_EXCLUDE_PATTERNS', json.dumps(defaults['exclude_patterns'])))
            content = json.dumps(validate_scan_settings({**defaults, 'exclude_patterns': patterns}), sort_keys=True).encode()
            key = 'config_' + digest(content)[:20]
            assets[key] = content
            stack['configs'][key] = {'external': True, 'name': config['stack']+'_'+key}
            configs.append({'source': key, 'target': '/run/configs/indexing.json'})
            service['environment']['ROKORAG_INDEXING_CONFIG'] = '/run/configs/indexing.json'
        for mount in service.pop('volumes', []):
            if isinstance(mount, str):
                pieces = mount.rsplit(':', 2)
                source, target = pieces[:2]
                mount = {'type': 'bind' if source.startswith(('.', '/')) else 'volume',
                         'source': source, 'target': target, 'read_only': len(pieces)>2 and pieces[2]=='ro'}
            if mount['type'] == 'bind' and mount['source'] != '/var/run/docker.sock':
                source = Path(mount['source'])
                if mount['target'] == '/run/rokorag/native-agent-tls':
                    source = runtime_directory(root) / 'native-agent-tls'
                if not source.is_absolute():
                    source = root / 'deployment' / source
                if source.is_file():
                    content = source.read_bytes()
                    if source.suffix == '.sh':
                        content = content.replace(b'\r\n', b'\n')
                    if name == 'otel-collector':
                        content = content.replace(b'^rokorag-postgres',b'^rokorag[-_]postgres').replace(b'^rokorag-traefik',b'^rokorag[-_]traefik')
                    key = 'config_' + digest(content)[:20]
                    assets[key] = content
                    stack['configs'][key] = {'external': True, 'name': config['stack']+'_'+key}
                    configs.append({'source': key, 'target': mount['target']})
                    continue
                mount['source'] = linux_bind(str(source), config.get('wsl_distribution'), config.get('wsl_runtime_sid'))
            volumes.append(mount)
        if volumes: service['volumes'] = volumes
        if configs: service['configs'] = configs
        ports = []
        for value in service.get('ports', []):
            # Swarm cannot preserve Compose's host-IP binding. Publish explicitly
            # in host mode on the selected development node (documented LAN reachability).
            value = str(value)
            binding, _, protocol = value.partition('/')
            parts = binding.split(':')
            ports.append({'target': int(parts[-1]), 'published': int(parts[-2]), 'protocol': protocol or 'tcp', 'mode': 'ingress' if name in {'docling', 'fastembed'} else 'host'})
        if ports: service['ports'] = ports
    for key, volume in stack['volumes'].items():
        volume['name'] = volume.get('name', f'{config["stack"]}_{key}')
        volume['external'] = True
    from deployment.swarm.native_credentials import attach_runtime
    if not defer_native_credentials:
        attach_runtime(config, stack, assets)
    from scripts.deployment.ingress_render import configure as configure_ingress
    configure_ingress(config, stack, assets)
    from scripts.deployment.release_artifacts import is_release, select_images
    if is_release(root):
        try:
            select_images(root, config, stack)
        except ValueError as error:
            raise DeploymentError(str(error)) from error
    return stack, builds, assets


def source_fingerprint(build: dict) -> str:
    context = (ROOT / 'deployment' / build['context']).resolve()
    dockerfile = context / build['dockerfile']
    hasher = hashlib.sha256(json.dumps(build, sort_keys=True).encode())
    hasher.update(dockerfile.read_bytes())
    for line in dockerfile.read_text().splitlines():
        if not line.startswith('COPY ') or '--from=' in line:
            continue
        for source in line.split()[1:-1]:
            path = context / source
            paths = sorted(path.rglob('*')) if path.is_dir() else [path]
            for item in paths:
                if item.is_file() and not {'__pycache__', 'node_modules'}.intersection(item.parts) and item.suffix != '.pyc':
                    hasher.update(str(item.relative_to(context)).encode())
                    hasher.update(item.read_bytes())
    return hasher.hexdigest()[:20]


def build_images(docker: Docker, config: dict, stack: dict, builds: dict, *, rebuild: bool = False, verbose: bool = False) -> None:
    from scripts.deployment.release_artifacts import is_release, pull_images
    if is_release(ROOT):
        try:
            pull_images(ROOT, docker, config, stack, rebuild=rebuild, verbose=verbose)
        except ValueError as error:
            raise DeploymentError(str(error)) from error
        return
    work = ROOT / '.local/swarm/build'
    work.mkdir(parents=True, exist_ok=True)
    executable = work / 'secret-entrypoint'
    wrappers = any('ROKORAG_SECRET_ENV' in service.get('environment', {}) for service in stack['services'].values())
    launcher_hash = ''
    if wrappers:
        from scripts.deployment.launcher_artifact import load_launcher
        try:
            binary, launcher_hash = load_launcher(ROOT)
        except ValueError as error:
            raise DeploymentError(str(error)) from None
        executable.write_bytes(binary)
    local_images = set(docker.run('image','ls','--format','{{.Repository}}:{{.Tag}}').splitlines())
    local_images.update(docker.run('image','ls','--digests','--format','{{.Repository}}@{{.Digest}}').splitlines())
    image_inputs = config.setdefault('image_inputs', {})
    built = wrapped = pulled = 0
    rebuild_suffix = '-rebuild-' + uuid.uuid4().hex[:12] if rebuild else ''
    for name, service in stack['services'].items():
        source = source_fingerprint(builds[name]) if name in builds else str(interpolate(json.loads(TEMPLATE.read_text())['services'][name]['image'],config['settings']))
        if name == 'docling':
            from shared.docling_images import image
            source = image(config['settings'])
        needs_wrapper = 'ROKORAG_SECRET_ENV' in service.get('environment', {})
        signature = digest(source + (launcher_hash if needs_wrapper else ''))
        if needs_wrapper:
            health = service.get('healthcheck', {}).get('test', [])
            if health and health[0] in {'CMD', 'CMD-SHELL'}:
                command = health[1:] if health[0] == 'CMD' else ['/bin/sh', '-c', health[1]]
                service['healthcheck']['test'] = ['CMD', '/usr/local/bin/rokorag-secret-entrypoint', *command]
        force_build = rebuild and name in builds
        if not force_build and image_inputs.get(name) == signature and config['images'].get(name) in local_images:
            service['image'] = config['images'][name]
            continue
        if name in builds:
            build = builds[name]
            tag = f'{config["stack"]}-build:{source}'
            if force_build:
                # A fresh reference makes Swarm replace the task even when
                # Docker's layer cache produces identical image contents.
                tag += rebuild_suffix
            if force_build or not docker.inspect('image', tag):
                reason = '--rebuild requested' if force_build else 'source/build inputs changed or the cached image is missing'
                print(f'Building {name}: {reason}', flush=True)
                context = (ROOT / 'deployment' / build['context']).resolve()
                args = ['build', '-t', tag, '-f', str(context/build['dockerfile'])]
                for key, value in build.get('args', {}).items(): args.extend(['--build-arg', f'{key}={value}'])
                docker.run(*args, str(context),stream=verbose)
                built += 1
            base = tag
        else:
            # Always use the template's upstream image, never wrap a previous wrapper.
            base = interpolate(json.loads(TEMPLATE.read_text())['services'][name]['image'], config['settings'])
            if name == 'docling':
                base = source
        info = docker.inspect('image', base)
        if info is None:
            print(f'Pulling {name}: required image is not available locally', flush=True)
            docker.run('pull', base,stream=verbose)
            pulled += 1
            info = docker.inspect('image', base)
        if needs_wrapper:
            tag = f'{config["stack"]}-runtime:{digest(info["Id"]+launcher_hash)[:20]}'
            if force_build:
                tag += rebuild_suffix
            if not docker.inspect('image', tag):
                print(f'Preparing secret-file adapter image for {name}',flush=True)
                entrypoint = ['/usr/local/bin/rokorag-secret-entrypoint'] + (info['Config'].get('Entrypoint') or [])
                dockerfile = work/'Dockerfile'
                dockerfile.write_text(f'FROM {base}\nCOPY --chmod=755 secret-entrypoint /usr/local/bin/rokorag-secret-entrypoint\nENTRYPOINT {json.dumps(entrypoint)}\nCMD {json.dumps(info["Config"].get("Cmd") or [])}\n')
                docker.run('build','-t',tag,str(work),stream=verbose)
                wrapped += 1
            base = tag
        service['image'] = base
        config['images'][name] = base
        image_inputs[name] = signature
    if not (built or wrapped or pulled):
        print(f'No Docker builds or pulls needed; reused images for all {len(stack["services"])} services.',flush=True)
    else:
        print(f'Image preparation: {built} application builds, {wrapped} adapter builds, {pulled} pulls.',flush=True)


def provision_secrets(docker: Docker, config: dict, credentials: dict) -> None:
    # Inventory all existing metadata before making any mutation.
    planned = []
    for key, value in credentials.items():
        name = f'{config["stack"]}_{key.lower()}_v1'
        fingerprint = digest((config['stack']+'\0'+key+'\0').encode() +
                             (value if isinstance(value, bytes) else value.encode()))
        existing = docker.inspect('secret', name)
        if existing and existing['Spec'].get('Labels', {}).get('rokorag.fingerprint') != fingerprint:
            raise DeploymentError(f'SECRET_SEED_MISMATCH: {key}; existing secret was not changed')
        planned.append((key, name, fingerprint, value, existing))
    for key, name, fingerprint, value, existing in planned:
        if not existing:
            docker.run('secret','create','--label',f'rokorag.fingerprint={fingerprint}',name,'-',input=value)
        config['secrets'][key] = {'name':name,'fingerprint':fingerprint,'source':'swarm-generated'}


def verify_secrets(docker: Docker, config: dict, stack: dict) -> None:
    references = config['secrets']
    names = [references[key]['name'] for key in stack['secrets'] if key in references]
    objects = json.loads(docker.run('secret','inspect',*names,check=False) or '[]') if names else []
    existing_by_name = {s['Spec']['Name']:s for s in objects}
    for key in stack['secrets']:
        if key.startswith('native_'):
            if docker.inspect('secret', stack['secrets'][key]['name']) is None:
                raise DeploymentError('Native application secret is missing: ' + key)
            continue
        reference = references.get(key)
        existing = existing_by_name.get(reference['name']) if reference else None
        if not existing or existing['Spec'].get('Labels',{}).get('rokorag.fingerprint') != reference['fingerprint']:
            raise DeploymentError(f'Missing or mismatched Swarm secret {key}; restore the installation state and original Swarm secrets; credentials were not changed')


def provision_resources(docker: Docker, config: dict, stack: dict, assets: dict) -> None:
    created_volumes = created_configs = 0
    saved_volumes = config.setdefault('volumes', {})
    names = [v['name'] for v in stack['volumes'].values()]
    objects = json.loads(docker.run('volume','inspect',*names,check=False) or '[]') if names else []
    volumes_by_name = {v['Name']:v for v in objects}
    for volume in stack['volumes'].values():
        name = volume['name']
        existing = volumes_by_name.get(name)
        if name in saved_volumes and (not existing or existing.get('CreatedAt') != saved_volumes[name]):
            raise DeploymentError(f'Persistent volume {name} is missing or replaced; restore its data before updating')
        if not existing:
            docker.run('volume','create',name)
            created_volumes += 1
            existing = docker.inspect('volume',name)
        saved_volumes[name] = existing.get('CreatedAt')
    config_names = set(docker.run('config','ls','--format','{{.Name}}').splitlines())
    for key, content in assets.items():
        name = stack['configs'][key]['name']
        if name not in config_names:
            docker.run('config','create',name,'-',input=content)
            created_configs += 1
    print(f'Swarm resources: {len(names)-created_volumes} existing volumes and {len(assets)-created_configs} existing config files reused; '
          f'{created_volumes} volumes and {created_configs} config files created.',flush=True)


def wait_services(docker: Docker, names: list[str], timeout: int, jobs: bool = False) -> None:
    started = time.monotonic()
    deadline = started+timeout
    last_report = float('-inf')
    previous = None
    baseline = None
    failures = {name: set() for name in names}
    pending = {name: 'not checked' for name in names}
    while time.monotonic() < deadline:
        pending = {}
        raw = docker.run('service','inspect',*names,check=False)
        services = {s['Spec']['Name']:s for s in json.loads(raw or '[]')}
        ids = docker.run('node','ps','self','--no-trunc','-q').split()
        # Failed tasks can be pruned between listing and inspection. Docker
        # still returns the surviving objects in its JSON response.
        tasks = json.loads(docker.run('inspect',*ids,check=False) or '[]') if ids else []
        wanted = {s['ID'] for s in services.values()}
        tasks = [t for t in tasks if t.get('ServiceID') in wanted]
        container_ids = [t['Status'].get('ContainerStatus',{}).get('ContainerID') for t in tasks if t['Status']['State']=='running']
        container_ids = [c for c in container_ids if c]
        raw = docker.run('container','inspect',*container_ids,check=False) if container_ids else '[]'
        containers = {c['Id']:c for c in json.loads(raw or '[]')}
        if baseline is None:
            # Existing task history predates this wait; count only new failures.
            baseline = {t['ID'] for t in tasks if t['Status']['State'] in {'failed','rejected','complete'}}
        for name in names:
            service = services.get(name)
            if not service:
                pending[name] = 'waiting for service creation'
                continue
            update = service.get('UpdateStatus',{}).get('State')
            if update in {'paused','rollback_paused'}:
                raise DeploymentError(f'{name}: service update paused; inspect Docker service tasks')
            service_tasks = [t for t in tasks if t['ServiceID']==service['ID']]
            failures[name].update(t['ID'] for t in service_tasks
                if t['ID'] not in baseline and t['Status']['State'] in {'failed','rejected','complete'})
            elapsed = time.monotonic()-started
            if not jobs and elapsed >= 60 and len(failures[name]) >= 3:
                raise DeploymentError(f'{name}: restart loop ({len(failures[name])} task exits/failures observed in {elapsed:.0f}s); inspect Docker service tasks')
            if jobs:
                if any(t['Status']['State']=='complete' and t['Status'].get('ContainerStatus',{}).get('ExitCode')==0 for t in service_tasks): continue
                if any(t['Status']['State'] in {'failed','rejected'} for t in service_tasks):
                    raise DeploymentError(f'{name}: migration failed; inspect task logs')
                pending[name] = 'waiting for job completion'
            else:
                current = [t for t in service_tasks if t.get('DesiredState')=='running']
                replicas = service['Spec'].get('Mode', {}).get('Replicated', {}).get('Replicas', 1)
                if len(current)!=replicas:
                    pending[name] = f'waiting for replacement tasks ({len(current)}/{replicas} replicas)'
                else:
                    for task in current:
                        if task['Status']['State']!='running':
                            pending[name] = 'task '+task['Status']['State']
                        elif task['Spec']['ContainerSpec']['Image'] != service['Spec']['TaskTemplate']['ContainerSpec']['Image']:
                            pending[name] = 'waiting for new image'
                        else:
                            container = containers.get(task['Status'].get('ContainerStatus',{}).get('ContainerID',''))
                            health = container['State'].get('Health',{}).get('Status','healthy') if container else 'waiting for container'
                            if health!='healthy': pending[name] = health
                        if name in pending:
                            break
                if update in {'updating','rollback_started'}:
                    pending[name] = pending.get(name, 'running; waiting for update monitoring')
                if name in pending and failures[name]:
                    pending[name] += f'; {len(failures[name])} task exits/failures observed'
        if not pending:
            print(f'Ready: {len(names)} service(s) checked ({time.monotonic()-started:.0f}s)',flush=True)
            return
        now = time.monotonic()
        if pending != previous or now-last_report >= 10:
            print(f'Waiting ({now-started:.0f}s / {timeout}s): '+ '; '.join(f'{name}: {state}' for name,state in pending.items()),flush=True)
            previous = dict(pending)
            last_report = now
        time.sleep(2)
    raise DeploymentError('Timed out waiting for: '+', '.join(pending))


def remove_replaced_services(docker: Docker, config: dict, stack: dict) -> None:
    """Stop removed services and changed consumers before schema changes."""
    migration = stack['services'].get('one-time-db-migrate')
    schema_change = bool(migration and config.get('completed_jobs', {}).get('one-time-db-migrate')
                         != digest(json.dumps(migration, sort_keys=True)))
    prefix = config['stack'] + '_'
    existing = docker.run('service', 'ls', '--filter',
        'label=com.docker.stack.namespace=' + config['stack'], '--format', '{{.Name}}').splitlines()
    remove = []
    for full_name in existing:
        if not full_name.startswith(prefix):
            continue
        name = full_name[len(prefix):]
        service = stack['services'].get(name)
        changed_worker = service and name.endswith('-worker') and (
            config.get('service_fingerprints', {}).get(name) != digest(json.dumps(service, sort_keys=True)))
        schema_consumer = schema_change and (name.endswith('-worker') or name in {'console','rokorag'})
        if service is None or changed_worker or schema_consumer:
            remove.append(full_name)
    if remove:
        if schema_change:
            print('Quiescing database consumers before migrations.', flush=True)
            docker.run('service', 'scale', *[name+'=0' for name in remove])
            deadline = time.monotonic() + 120
            for name in remove:
                while True:
                    ids = docker.run('service','ps','--no-trunc','-q',name).split()
                    tasks = json.loads(docker.run('inspect',*ids,check=False) or '[]') if ids else []
                    if all(t.get('Status',{}).get('State') in {'shutdown','complete','failed','rejected','remove','orphaned'} for t in tasks):
                        break
                    if time.monotonic() >= deadline:
                        raise DeploymentError('Cannot migrate while a database consumer is still running: '+name)
                    time.sleep(1)
        print('Removing replaced services: ' + ', '.join(remove), flush=True)
        docker.run('service', 'rm', *remove)
        deadline = time.monotonic() + 60
        for name in remove:
            while docker.run('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' + name).strip():
                if time.monotonic() >= deadline:
                    raise DeploymentError('Replaced service has not stopped: ' + name)
                time.sleep(1)


def deploy_subset(docker: Docker, config: dict, stack: dict, names: list[str], timeout: int) -> None:
    previous = config.setdefault('service_fingerprints', {})
    paused = []
    existing_services = {}
    live = docker.services([config['stack']+'_'+name for name in names])
    for name in names:
        existing = live.get(config['stack']+'_'+name)
        existing_services[name] = existing
        if existing and existing.get('UpdateStatus',{}).get('State') in {'paused','rollback_paused'}:
            paused.append(name)
    changed = [name for name in names if previous.get(name) != digest(json.dumps(stack['services'][name],sort_keys=True))
               or name in paused or existing_services[name] is None
               or (isinstance(existing_services[name], dict) and
                   existing_services[name].get('Spec', {}).get('Mode', {}).get('Replicated', {}).get('Replicas')
                   != int(stack['services'][name].get('deploy', {}).get('replicas', 1)))]
    if not changed:
        return
    print('Updating services: ' + ', '.join(changed),flush=True)
    subset = copy.deepcopy(stack)
    subset['services'] = {name:stack['services'][name] for name in changed}
    # Prevent stack interpolation of literal dollar signs in commands/configs.
    payload = json.dumps(subset).replace('$','$$')
    docker.run('stack','deploy','--with-registry-auth','--resolve-image','never','--compose-file','-',config['stack'],input=payload,stream=True)
    for name in paused:
        docker.run('service','update','--with-registry-auth','--force','--detach=true',config['stack']+'_'+name)
    wait_services(docker,[config['stack']+'_'+name for name in names],timeout)
    for name in changed:
        previous[name] = digest(json.dumps(stack['services'][name],sort_keys=True))


def run_job(docker: Docker, config: dict, stack: dict, name: str, timeout: int) -> None:
    service = copy.deepcopy(stack['services'][name])
    fingerprint = digest(json.dumps(service,sort_keys=True))
    if config['completed_jobs'].get(name)==fingerprint: return
    started = time.monotonic()
    dependency = {'one-time-db-migrate':'postgres','one-time-signoz-schema-migrator':'clickhouse'}.get(name)
    if dependency:
        wait_services(docker,[config['stack']+'_'+dependency],timeout)
    service['deploy']['restart_policy']={'condition':'none'}
    full_name = config['stack']+'_'+name
    if docker.inspect('service',full_name): docker.run('service','rm',full_name)
    subset = {**stack,'services':{name:service}}
    docker.run('stack','deploy','--with-registry-auth','--resolve-image','never','-c','-',config['stack'],input=json.dumps(subset).replace('$','$$'),stream=True)
    wait_services(docker,[full_name],timeout,jobs=True)
    config['completed_jobs'][name]=fingerprint
    print(f'{name} completed in {time.monotonic()-started:.1f}s',flush=True)


def verify_keycloak_audit(docker: Docker, config: dict) -> None:
    ids = docker.run('ps', '-q', '--filter',
                     'label=com.docker.swarm.service.name=' + config['stack'] + '_console').split()
    if not ids:
        raise DeploymentError('Console is not running; Keycloak audit settings cannot be verified.')
    try:
        # The maintenance job carries the host credential; Console has none.
        from scripts.deployment.identity_maintenance import call
        result = call(docker, config, 'audit', {'require_delivery': bool(config['native_agent'])})
    except (DeploymentError, ValueError) as error:
        stage = getattr(error, 'stage', None)
        result = {'stage': stage} if isinstance(stage, str) else {}
    if result == {'status': 'OK'}:
        return
    # Only display our fixed messages, never arbitrary container output.
    stages = {
        'configuration': 'Required setup configuration or mounted secrets are unavailable.',
        'authentication': 'Cannot authenticate to Keycloak with the setup administrator.',
        'policy': 'Cannot configure or verify Keycloak audit history settings.',
        'identity_permissions': 'Cannot configure or verify the separate Identity administration role.',
        'history': 'Cannot access Keycloak audit history or delivery receipts in PostgreSQL.',
        'probe': 'Cannot create or recover the Keycloak audit verification event.',
        'delivery': 'The audit forwarding worker did not confirm delivery to Native. Check Native diagnostics.',
        'cleanup': 'Cannot remove the disabled Keycloak verification client; rerun setup to recover it.',
    }
    detail = stages.get(result.get('stage') if isinstance(result, dict) else None,
                        'Cannot run the verification command. Check Console and its mounted secrets.')
    raise DeploymentError('Keycloak audit verification failed: ' + detail +
                          ' Setup is incomplete; rerun after correcting the failure.') from None


def verify_native_configuration(docker: Docker, config: dict) -> None:
    if not config['native_agent']: return
    workers = docker.run('ps', '-q', '--filter', 'label=com.docker.swarm.service.name=' +
                         config['stack'] + '_native-configuration-worker').split()
    if not workers:
        raise DeploymentError('Native configuration worker is not running.')
    for worker in workers:
        for attempt in range(7):
            status = docker.run('exec', worker, 'python', '-m', 'app.workers.native_configuration_worker',
                                '--ready', check=False).strip()
            if status == 'READY':
                break
            if attempt == 6:
                raise DeploymentError('Native configuration is not ready: ' + status[:2000])
            print('Waiting for Native folder/chat configuration to synchronize.', flush=True)
            time.sleep(5)


def verify_native(docker: Docker, config: dict) -> None:
    if not config['native_agent']: return
    program = (
        'import asyncio, json, os, sys\n'
        'async def check():\n'
        '    phase = "client setup"\n'
        '    try:\n'
        '        import grpc\n'
        '        if sys.argv[1] != "rokorag":\n'
        '            if os.environ.get("NATIVE_AGENT_CLIENT_MODE", "disabled").strip().lower() != "grpc":\n'
        '                print(json.dumps({"phase": phase, "status": "CLIENT_NOT_CONFIGURED"})); return\n'
        '            from shared.native_agent import native_agent_client_from_environment\n'
        '            client = native_agent_client_from_environment()\n'
        '            phase = "health"\n'
        '            if await client.check_health() != "SERVING":\n'
        '                print(json.dumps({"phase": phase, "status": "NOT_SERVING"})); return\n'
        '            phase = "agent info"\n'
        '            info = await client.get_agent_info()\n'
        '            if not info.contract_version:\n'
        '                print(json.dumps({"phase": phase, "status": "MISSING_CONTRACT"})); return\n'
        '            phase = "list sources"\n'
        '            await client.list_sources()\n'
        '        phase = "audit recording"\n'
        '        from shared.native_audit import NativeAuditClient, NativeAuditError\n'
        '        from shared.audit_context import AuditContext\n'
        '        from uuid import uuid4\n'
        '        attribution = AuditContext.system()\n'
        '        await NativeAuditClient().submit(event_uuid=str(uuid4()), operation_uuid=attribution.operation_id,\n'
        '            action="transport.probe", outcome="observed", reason="SETUP_VERIFICATION", target="setup", context=attribution)\n'
        '    except Exception as error:\n'
        '        status = error.category if "NativeAuditError" in locals() and isinstance(error, NativeAuditError) else (error.code().name if "grpc" in locals() and isinstance(error, grpc.RpcError) else "CLIENT_ERROR")\n'
        '        print(json.dumps({"phase": phase, "status": status})); return\n'
        '    print(json.dumps({"phase": "complete", "status": "OK"}))\n'
        'asyncio.run(check())\n'
    )
    for name in ('console','rokorag','indexing-worker','scan-worker'):
        ids = docker.run('ps','-q','--filter','label=com.docker.swarm.service.name='+config['stack']+'_'+name).split()
        if not ids: raise DeploymentError(f'{name}: no running task for the native probe')
        for container_id in ids:
            for attempt in range(1, 4):
                try:
                    result = json.loads(docker.run('exec',container_id,'python','-c',program,name))
                    phase, status = result['phase'], result['status']
                    if phase not in {'client setup','health','agent info','list sources','audit recording','complete'} or status not in {
                        'AUDIT_PROTOCOL_ERROR','AUDIT_AUTHENTICATION_FAILED','AUDIT_ACCESS_DENIED',
                        'AUDIT_RECORDING_UNAVAILABLE','AUDIT_CONNECTIVITY_FAILED',
                        'OK','NOT_SERVING','MISSING_CONTRACT','CLIENT_ERROR','CLIENT_NOT_CONFIGURED','UNAVAILABLE','DEADLINE_EXCEEDED',
                        'UNAUTHENTICATED','PERMISSION_DENIED','UNIMPLEMENTED','UNKNOWN','INTERNAL',
                        'CANCELLED','INVALID_ARGUMENT','NOT_FOUND','ALREADY_EXISTS','RESOURCE_EXHAUSTED',
                        'FAILED_PRECONDITION','ABORTED','OUT_OF_RANGE','DATA_LOSS'}:
                        raise ValueError()
                except (DeploymentError, ValueError, KeyError, TypeError):
                    raise DeploymentError(f'{name}: could not run the Native Agent verification command.') from None
                if status == 'OK' and phase == 'complete':
                    break
                if phase != 'audit recording' and status in {'UNAVAILABLE', 'DEADLINE_EXCEEDED'} and attempt < 3:
                    print(f'{name}: Native Agent {phase} returned {status}; retrying ({attempt}/3).', flush=True)
                    time.sleep(2)
                    continue
                if status != 'OK' or phase != 'complete':
                    if status == 'CLIENT_NOT_CONFIGURED':
                        raise DeploymentError(f'{name}: Native client configuration is missing or disabled. '
                                              'Expected NATIVE_AGENT_CLIENT_MODE=grpc for this service; Native health was not checked.')
                    if phase == 'audit recording':
                        guidance = {
                            'AUDIT_AUTHENTICATION_FAILED': 'Native rejected the saved identity. Run setup and enter a new pairing code if credentials are rejected.',
                            'AUDIT_ACCESS_DENIED': 'Check the gateway Audit.Submit route and application authorization; replacing valid pairing does not repair routing.',
                            'AUDIT_RECORDING_UNAVAILABLE': 'Repair the Windows audit channel or service-account permissions, then rerun setup.',
                            'AUDIT_CONNECTIVITY_FAILED': 'Check the Native gateway, network and running Native service.',
                        }.get(status, 'Check matching Native/Docker versions and the audit acknowledgement.')
                        raise DeploymentError(f'{name}: audit verification failed ({status}). {guidance} '
                                              'Setup is incomplete. The audit write was not retried automatically.')
                    raise DeploymentError(f'{name}: Native Agent {phase} verification failed ({status}). '
                                          'Check the running Native Agent and the gateway/proxy connection and certificate trust.')
    print('Native health and control RPCs verified for Console and workers; audit recording verified for Console, application and workers',flush=True)


def cleanup_replaced_containers(docker: Docker, config: dict, stack: dict) -> None:
    """Remove retired tasks only after the caller has verified deployment health."""
    services = {config['stack']+'_'+name for name in stack['services'] if name not in JOBS}
    ids = docker.run('ps','-aq','--filter','label=com.docker.swarm.service.name').split()
    if not ids: return
    containers = json.loads(docker.run('container','inspect',*ids,check=False) or '[]')
    candidates = []
    for container in containers:
        labels = container.get('Config', {}).get('Labels') or {}
        if labels.get('com.docker.swarm.service.name') not in services: continue
        if container['State']['Status'] not in {'exited','dead','created'}: continue
        task_id = labels.get('com.docker.swarm.task.id')
        if task_id: candidates.append((container['Id'],task_id))
    if not candidates: return
    tasks = json.loads(docker.run('inspect',*[task for _,task in candidates],check=False) or '[]')
    retired = {task['ID'] for task in tasks if task.get('DesiredState') in {'shutdown','remove'}}
    remove = [container for container,task in candidates if task in retired]
    if remove:
        # No --force or --volumes: a container restarted concurrently is protected.
        docker.run('container','rm',*remove)
        print(f'Removed {len(remove)} replaced containers from {config["stack"]}',flush=True)


def unchanged(config: dict, stack: dict) -> bool:
    if set(config.get('service_fingerprints', {})) - set(stack['services']):
        return False
    for name, service in stack['services'].items():
        recorded = config['completed_jobs'] if name in JOBS else config.get('service_fingerprints',{})
        if recorded.get(name) != digest(json.dumps(service,sort_keys=True)): return False
    return True


def live_service_drift(docker: Docker, config: dict, stack: dict) -> list[str]:
    """Find services missing or scaled differently from the saved specification."""
    names = [name for name in stack['services'] if name not in JOBS]
    live = docker.services([config['stack'] + '_' + name for name in names])
    drift = []
    for name in names:
        service = live.get(config['stack'] + '_' + name)
        if service is None:
            drift.append(name)
            continue
        wanted = int(stack['services'][name].get('deploy', {}).get('replicas', 1))
        actual = service.get('Spec', {}).get('Mode', {}).get('Replicated', {}).get('Replicas')
        if actual != wanted:
            drift.append(name)
    return drift


def live_services_match(docker: Docker, config: dict, stack: dict) -> bool:
    """Saved fingerprints alone cannot establish that the stack is running."""
    return not live_service_drift(docker, config, stack)


def confirm_continue(assume_yes: bool = False) -> bool:
    if assume_yes:
        print('Continue? Y/N: Y (--yes)',flush=True)
        return True
    while True:
        try:
            answer = ConsoleUI().text('Continue? [Y/N]: ').strip().lower()
        except EOFError:
            raise DeploymentError('Confirmation input unavailable. Use --yes for an unattended run.') from None
        if answer == 'y': return True
        if answer == 'n': return False
        print('Enter Y or N.',flush=True)


CHAT_IDENTITY_MODES = ('native_single_user', 'entra', 'okta')


def saved_chat_identity(path: Path) -> str | None:
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None  # read_settings reports the specific file error after selection.
    settings = document.get('settings') if isinstance(document, dict) else None
    return settings.get('MCP_IDENTITY_MODE') if isinstance(settings, dict) else None


def choose_chat_identity(current: str | None, requested: str | None, *, unattended: bool = False) -> str:
    if current is not None and current not in CHAT_IDENTITY_MODES:
        raise DeploymentError('Saved MCP_IDENTITY_MODE is invalid. Correct it in the deployment settings.')
    if requested is None and unattended:
        if current is None:
            raise DeploymentError('No saved MCP_IDENTITY_MODE. Supply --chat-identity native_single_user or entra for an unattended deployment.')
        requested = current
    if requested is None:
        print('Chat identity determines whose Windows permissions trim document results.', flush=True)
        print('  1) Single Windows user: file searches trimmed by the identity of the Native Agent process user', flush=True)
        print('  2) Entra SSO (ChatGPT and Claude): file searches trimmed by the SSO user’s identity', flush=True)
        print('  3) Okta SSO (Claude only): file searches trimmed by the SSO user’s identity', flush=True)
        print(f'Current saved mode: {current or "none (choose explicitly)"}', flush=True)
        while True:
            try:
                prompt = ('Chat identity mode [1/2/3] (Enter keeps current): ' if current is not None
                          else 'Chat identity mode [1/2/3]: ')
                answer = ConsoleUI().text(prompt).strip().lower()
            except EOFError:
                raise DeploymentError('Chat identity input unavailable. Supply --chat-identity for an unattended deployment.') from None
            requested = {'1': 'native_single_user', '2': 'entra', '3': 'okta'}.get(answer, answer or current)
            if requested in CHAT_IDENTITY_MODES:
                break
            print('Enter 1, 2, 3, or a mode name.', flush=True)
    if requested == 'native_single_user' and current != 'native_single_user':
        prefix = 'SECURITY CHANGE: ' if current is not None else ''
        print(prefix + 'Single Windows user is suitable for development or a single-user setup.', flush=True)
        print('Searches will be trimmed using the identity of the Native Agent process user.', flush=True)
        print('If the chat client is configured to use SSO, the identity of the SSO user will be ignored.', flush=True)
        try:
            confirmation = ConsoleUI().text('Type SINGLE USER to confirm this security profile: ').strip()
        except EOFError:
            confirmation = ''
        if confirmation != 'SINGLE USER':
            raise DeploymentError('Single Windows user mode was not confirmed; no identity change was saved.')
    elif requested in {'entra', 'okta'} and requested != current:
        print('Configure Entra/Okta in Chat clients → Configure chat identity before using enterprise access.', flush=True)
        print('The provider and each chat connector must be configured before enterprise authorization works.', flush=True)
    return requested


def print_deploy_intro() -> None:
    print('\nRokoRAG Deploy: Install the Application Stack and register it with the Native Service.\n',flush=True)


def execute(request: DeploymentRequest) -> int:
    """Typed entry point used by install; never reparses command-line arguments."""
    from scripts.deployment.deploy_workflow import DeploymentWorkflow
    from scripts.deployment.workflow import WorkflowError
    try:
        return DeploymentWorkflow(request, sys.modules[__name__]).run()
    except (WorkflowError, DeploymentError, ValueError) as error:
        print(f'Deployment failed: {error}', file=sys.stderr)
        return 1

