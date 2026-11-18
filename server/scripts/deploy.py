# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Install, update and manage the RokoRAG Swarm application."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ''}:
    sys.path.insert(0, str(ROOT))

from scripts import installer
from scripts.deployment import docker_operations as operations
from scripts.deployment.requests import DeploymentRequest, InstallRequest


def install_command(argv: list[str] | None = None) -> int:
    default_config = operations.WSL_CONFIG if operations.WSL_CONFIG.exists() else operations.DEFAULT_CONFIG
    parser = argparse.ArgumentParser(description='Install and pair the Native app and Docker Swarm deployment.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='Existing deployment commands:\n  deploy.py update                 Build changed images and deploy updates.\n  deploy.py update --rebuild       Force rebuilding local images and deploy.\n  deploy.py update --help          Show update options.\n  deploy.py plan                  Preview the service configuration.\n  deploy.py status                Show deployed services and setup jobs.\n  deploy.py explain SETTING       Explain a deployment setting.\n  deploy.py gpu                   Configure local GPU selection.')
    parser.add_argument('--config',type=Path,default=default_config,help='Read deployment settings from this JSON file. Defaults to saved WSL settings when present, otherwise deployment/swarm/development.json.')
    parser.add_argument('--layout',choices=['one-machine','two-machine'],help='Run Native and Docker on one machine, or split them across two; prompts when omitted.')
    parser.add_argument('--role',choices=['native','docker'],help='Defaults to docker for two-machine installation; native prints Windows pairing-code instructions.')
    parser.add_argument('--native-runtime',choices=['development-process','windows-service'],default='development-process',help='How Native runs: foreground development process or registered Windows service (default: development-process).')
    parser.add_argument('--native-app',type=Path,help='Path to the Native executable; overrides automatic discovery. Native must be installed separately.')
    parser.add_argument('--native-management-url',default='https://localhost:7443',help='Local Native HTTPS management address used for readiness and identity checks (default: https://localhost:7443).')
    parser.add_argument('--native-pairing-url',help='Native HTTPS pairing address reachable from Docker; defaults to host.docker.internal:7446 on one machine or the Native host name on two.')
    parser.add_argument('--timeout',type=int,default=900,help='Maximum seconds per deployment readiness/job wait, forwarded to setup (default: 900).')
    parser.add_argument('--plan',action='store_true',help='Show local steps without probing or changing either machine.')
    parser.add_argument('--yes',action='store_true',help='Accept deployment confirmations, including creating a Swarm on an inactive Docker engine; replacing the trusted Native pairing still requires an interactive Y.')
    parser.add_argument('--chat-auth', choices=['native_single_user'],
                        help='Set MCP_AUTH_MODE to native_single_user for the Native chat transport.')
    parser.add_argument('--chat-identity', choices=['native_single_user', 'entra', 'okta'],
                        help='Select the deployment-owned chat identity mode (legacy okta is Claude-only).')
    parser.add_argument('--native-endpoint', help='Change the saved Native network address while verifying its existing pinned identity.')
    args = parser.parse_args(argv)
    return installer.execute(InstallRequest(**vars(args)))


def deployment_command(argv: list[str] | None = None, *, implicit_update: bool = False) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='Examples:\n  deploy.py update                         Rebuild changed images and deploy.\n  deploy.py update --rebuild --verbose     Force rebuild and show Docker output.\n  deploy.py update --config PATH           Update a specific installation.\n  deploy.py explain MCP_ENABLED            Explain a setting.\n\nExisting installations use the stack, Docker context, observability and Native\nsettings saved in --config. Saved settings take precedence.')
    parser.add_argument('operation',choices=['setup','update','plan','status','repair','explain','gpu','engine'],help='setup: prepare deployment; update: deploy changes; plan: preview; status: inspect; repair: restore resources; explain: describe a setting; gpu: save GPU choices; engine: select and save the Docker target without deploying.')
    parser.add_argument('setting',nargs='?',help='Setting name for explain')
    parser.add_argument('--config',type=Path,default=operations.WSL_CONFIG if operations.WSL_CONFIG.exists() else operations.DEFAULT_CONFIG,
                        help='Read deployment settings from this JSON file. Defaults to the existing WSL settings when present, otherwise deployment/swarm/development.json.')
    parser.add_argument('--timeout',type=int,default=900,help='Maximum seconds per service readiness or setup-job wait, not the total deployment duration (default: 900).')
    parser.add_argument('--rebuild',action='store_true',help='Force rebuilding all locally built images and replace their services (update only). Docker layer caching remains enabled; ordinary update rebuilds changed inputs automatically.')
    parser.add_argument('--verbose',action='store_true',help='Show Docker build and pull output while preparing images.')
    parser.add_argument('--yes',action='store_true',help='Accept routine deployment confirmations; never approves switching chat identity to single-user or replacing the trusted Native pairing.')
    parser.add_argument('--chat-auth', choices=['native_single_user'],
                        help='Save MCP_AUTH_MODE=native_single_user for the Native chat transport.')
    parser.add_argument('--chat-identity', choices=['native_single_user', 'entra', 'okta'],
                        help='Select the deployment-owned chat identity mode without the choice prompt (legacy okta is Claude-only; switching to single-user still needs confirmation).')
    parser.add_argument('--native-endpoint', help='Change the saved Native network address while verifying its existing pinned identity.')
    args = parser.parse_args(argv)
    if args.rebuild and args.operation != 'update':
        parser.error('--rebuild only applies to update')
    operations.print_deploy_intro()
    print(f'Deployment settings: {args.config.resolve()}\n', flush=True)
    if implicit_update:
        print('A record of an earlier deployment exists. With no operation specified,\n'
              'this run will check that existing Application Stack for updates.\n',flush=True)
    return operations.execute(DeploymentRequest(**vars(args)))



def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    removed = {'--mode', '--env-file', '--example-file', '--domain'}
    if any(value.split('=', 1)[0] in removed for value in argv):
        parser = argparse.ArgumentParser(prog='deploy.py')
        parser.error('Compose-only setup options have been removed. Use deploy.py install; '
                     'configuration is managed through the saved Swarm settings JSON.')
    if not argv:
        return install_command([])
    if argv[0] == 'install':
        return install_command(argv[1:])
    if argv[0] == 'https':
        from scripts.deployment.ingress_cli import main as https_command
        return https_command(argv[1:])
    if argv[0] == 'backups':
        from scripts.deployment.backups import main as backups_command
        return backups_command(argv[1:])
    if argv[0] == 'identity-recovery':
        from scripts.setup.administrator import recovery_command
        return recovery_command(argv[1:])
    if argv[0] in {'setup', 'update', 'plan', 'status', 'repair', 'explain', 'gpu', 'engine'}:
        return deployment_command(argv)
    if argv[0] in {'--help', '-h'}:
        print('RokoRAG deployment\n\n'
              'Usage: deploy.py [install|setup|update|repair|plan|status|explain|gpu|engine|https|backups|identity-recovery] [options]\n\n'
              'No command starts installation. Use <command> --help for its options.\n'
              'Existing deployment settings and state are reused for updates.')
        return 0
    if argv[0].startswith('--'):
        if any(value in {'--rebuild', '--verbose'} for value in argv):
            return deployment_command(['update', *argv], implicit_update=True)
        return install_command(argv)
    parser = argparse.ArgumentParser(prog='deploy.py')
    parser.error('Unknown command. Use deploy.py --help to list deployment commands.')


if __name__ == '__main__':
    sys.exit(main())
