"""Generate fresh-install credentials directly into Swarm; never write password files."""
import base64
import secrets

from scripts.deployment.docker_operations import DeploymentError, SECRET_KEYS, provision_secrets, save_state


def generated_secret(key):
    if key == 'OAUTH2_PROXY_COOKIE_SECRET':
        return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    if key == 'SIGNOZ_USER_ROOT_PASSWORD':
        return 'RokoRAG!9a' + secrets.token_urlsafe(40)
    return secrets.token_urlsafe(32)


def initialize(docker, config, stack, saved):
    missing = SECRET_KEYS - config.get('secrets', {}).keys()
    from scripts.deployment.identity_maintenance import directory, read
    identity = read(directory(config))
    if identity.get('account_deleted') or identity.get('retired'):
        missing.discard('KEYCLOAK_BOOTSTRAP_ADMIN_PASSWORD')
    if not missing:
        return
    # Missing local state must never cause new credentials for an existing DB.
    for key in missing:
        if docker.inspect('secret', f'{config["stack"]}_{key.lower()}_v1'):
            raise DeploymentError('Existing Swarm secrets were found without deployment state. Restore the installation state; credentials were not changed.')
    for volume in stack['volumes'].values():
        if volume.get('external'):
            continue
        if docker.inspect('volume', volume['name']):
            raise DeploymentError('Existing application data was found without credential state. Restore the installation state; credentials were not changed.')
    print('Creating fresh application credentials in Docker Swarm.', flush=True)
    for key in sorted(missing):
        provision_secrets(docker, config, {key: generated_secret(key)})
        save_state(saved, config)
