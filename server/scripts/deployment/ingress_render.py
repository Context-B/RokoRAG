"""HTTPS edge wiring. Internal application and Native transports are unchanged."""
import json
import hashlib
import ipaddress
from shared.ingress import validate
from shared.public_urls import route_rule, route_path, logs_redirect, public_urls


def directory(config):
    from scripts.deployment.installation_paths import installation_directory
    return installation_directory(config['stack']) / 'ingress'


def configure(config, stack, assets):
    # This directory contains only the management socket and a bootstrap proof;
    # never mount the certificate/private-key directory into the Console.
    if 'console' in stack['services']:
        from scripts.deployment.installation_paths import installation_directory
        stack['services']['console'].setdefault('volumes', []).append(dict(type='bind',
            source=str(installation_directory(config['stack']) / 'backup-exports/control'),
            target='/run/rokorag-exports', read_only=True))
        stack['services']['console'].setdefault('volumes', []).append(dict(
            type='bind', source=str(directory(config) / 'control'), target='/run/rokorag-ingress', read_only=True))
    if not config.get('ingress'):
        return
    profile = validate(config['ingress'])
    try:
        ipaddress.ip_address(profile['hostname'])
        tls_options = 'default'
    except ValueError:
        tls_options = 'rokorag@file'
    if profile.get('staging'):
        raise ValueError('A staging certificate cannot activate application HTTPS.')
    services = stack['services']
    edge = services['traefik']
    commands = [c for c in edge['command'] if not c.startswith(('--entrypoints.', '--ping.entrypoint', '--providers.file.filename', '--api.basepath'))]
    port = profile.get('port', 443)
    commands += [f'--entrypoints.websecure.address=:{port}', '--entrypoints.health.address=:8082',
                 '--ping.entrypoint=health', '--providers.file.directory=/etc/traefik/dynamic',
                 '--api.basepath=' + route_path('TRAEFIK_DASHBOARD_PUBLIC_URL'), '--entrypoints.certificate-probe.address=:8443']
    edge['command'] = commands
    edge['ports'] = [dict(target=port, published=port, protocol='tcp', mode='host')]
    # Databasus's pinned UI requires a web root; give it a separate HTTPS
    # listener on the same hostname/certificate instead of rewriting its assets.
    if 'databasus' in services:
        from shared.backup_access import backup_port, backup_url
        port = backup_port(config['settings'].get('BACKUPS_HTTPS_PORT', '8445'))
        commands.append('--entrypoints.backups-ui.address=:8445')
        edge['ports'].append(dict(target=8445, published=port, protocol='tcp', mode='host'))
        backup = services['databasus']
        backup.pop('ports', None)
        backup.setdefault('environment', {})['DATABASUS_URL'] = backup_url(public_urls(profile)['CONSOLE_PUBLIC_URL'], port)
        labels = backup['deploy'].setdefault('labels', {})
        prefix = 'traefik.http.routers.backups-ui'
        labels.update({
            'traefik.enable': 'true',
            'traefik.swarm.network': config['stack'] + '_swarm',
            prefix + '.rule': f'Host(`{profile["hostname"]}`)',
            prefix + '.entrypoints': 'backups-ui',
            prefix + '.tls': 'true', prefix + '.tls.options': tls_options,
            prefix + '.middlewares': 'rokorag-backups-admin@swarm',
            'traefik.http.services.backups-ui.loadbalancer.server.port': '4005',
            'traefik.http.middlewares.rokorag-backups-admin.forwardauth.address': 'http://console:8010/internal/backups-auth',
            'traefik.http.middlewares.rokorag-backups-admin.forwardauth.trustForwardHeader': 'false',
        })
        if profile['mode'] == 'acme':
            labels[prefix + '.tls.certresolver'] = 'rokorag'
    edge['healthcheck']['test'] = ['CMD', 'traefik', 'healthcheck', '--ping', '--ping.entrypoint=health', '--entrypoints.health.address=:8082']
    edge['configs'] = [item for item in edge.get('configs', []) if item['target'] != '/etc/traefik/dynamic.yml']
    base = directory(config)
    edge.setdefault('volumes', []).extend([
        dict(type='bind', source=str(base / 'dynamic'), target='/etc/traefik/dynamic', read_only=True),
        dict(type='bind', source=str(base / 'certificates'), target='/etc/traefik/certificates', read_only=True),
    ])
    if profile['mode'] == 'acme':
        commands.extend([
            '--certificatesresolvers.rokorag.acme.email=' + profile['email'],
            '--certificatesresolvers.rokorag.acme.storage=/var/lib/traefik/acme.json',
        ])
        edge['volumes'].append(dict(type='bind', source=str(base / 'acme' / profile['revision']), target='/var/lib/traefik'))
        if profile['challenge'] == 'http':
            commands.extend(['--entrypoints.acme.address=:80', '--certificatesresolvers.rokorag.acme.httpchallenge.entrypoint=acme'])
            edge['ports'].append(dict(target=80, published=80, protocol='tcp', mode='host'))
        else:
            commands.append('--certificatesresolvers.rokorag.acme.dnschallenge.provider=cloudflare')
            edge['environment']['CF_DNS_API_TOKEN_FILE'] = '/run/rokorag-dns/token'
            edge['volumes'].append(dict(type='bind', source=str(base / 'dns'), target='/run/rokorag-dns', read_only=True))
    # One public router per interface; internal ports are never published.
    for name in ('console', 'keycloak', 'oauth2-proxy', 'signoz', 'bifrost', 'rokorag'):
        if name in services:
            services[name].pop('ports', None)
    routes = {
        'console': ('console-ui', route_rule('CONSOLE_PUBLIC_URL'), 8010, 1),
        'keycloak': ('identity', route_rule('KEYCLOAK_PUBLIC_URL'), 8080, 100),
        'oauth2-proxy': ('oauth2-proxy', 'PathPrefix(`/oauth2/`)', 4180, 100),
        'signoz': ('signoz-ui', route_rule('SIGNOZ_PUBLIC_URL'), 8080, 100),
    }
    if config['settings'].get('TRAEFIK_DASHBOARD_ENABLED') == 'true':
        routes['traefik'] = ('traefik-dashboard', route_rule('TRAEFIK_DASHBOARD_PUBLIC_URL'), None, 100)
    if 'mcp-direct' in services:
        routes['mcp-direct'] = ('mcp-direct', 'Path(`/mcp`) || Path(`/mcp/`) || Path(`/oauth/authorize`) || Path(`/oauth/register`) || Path(`/oauth/token`) || Path(`/oauth/windows`) || Path(`/.well-known/oauth-authorization-server`) || Path(`/.well-known/openid-configuration`) || Path(`/.well-known/oauth-protected-resource/mcp`) || PathPrefix(`/d/`) || PathPrefix(`/documents/`) || PathPrefix(`/personal/`)', 8025, 110)
    for name, (router, rule, port, priority) in routes.items():
        if name not in services:
            continue
        labels = services[name]['deploy'].setdefault('labels', {})
        labels['traefik.enable'] = 'true'
        prefix = 'traefik.http.routers.' + router
        labels.update({prefix + '.rule': f'Host(`{profile["hostname"]}`) && ({rule})',
                       prefix + '.entrypoints': 'websecure', prefix + '.tls': 'true',
                       prefix + '.tls.options': tls_options, prefix + '.priority': str(priority)})
        if profile['mode'] == 'acme':
            labels[prefix + '.tls.certresolver'] = 'rokorag'
        if port:
            labels['traefik.http.services.' + router + '.loadbalancer.server.port'] = str(port)
    # Keycloak keeps its internal paths. Its public hostname includes the context
    # path; the proxy strips only that prefix and supplies the public scheme.
    labels = services['keycloak']['deploy']['labels']
    labels['traefik.http.routers.identity.middlewares'] = 'identity-prefix@file,identity-origin@file,rokorag-navigation@file'
    services['keycloak']['environment']['KC_PROXY_HEADERS'] = 'xforwarded'
    services['keycloak']['environment']['KC_HTTP_ENABLED'] = 'true'
    labels = services['console']['deploy']['labels']
    existing = labels.get('traefik.http.routers.console-ui.middlewares', '')
    labels['traefik.http.routers.console-ui.middlewares'] = ','.join(filter(None, [existing, 'https-management@file']))
    if 'signoz' in services:
        labels = services['signoz']['deploy']['labels']
        key = 'traefik.http.routers.signoz-ui.middlewares'
        labels[key] = ','.join(filter(None, [labels.get(key, ''), 'logs-slash@file']))
    # Container clients keep explicit internal Keycloak endpoints; public token
    # issuers and browser redirects are generated from KEYCLOAK_PUBLIC_URL.
    trust = base / 'trust' / 'bundle.pem'
    if trust.exists():
        for name in ('console', 'rokorag', 'oauth2-proxy', 'signoz-authz'):
            if name in services:
                service = services[name]
                service.setdefault('volumes', []).append(dict(type='bind', source=str(trust.parent), target='/run/rokorag-ca', read_only=True))
                service.setdefault('environment', {}).update(SSL_CERT_FILE='/run/rokorag-ca/bundle.pem', REQUESTS_CA_BUNDLE='/run/rokorag-ca/bundle.pem')
                service['deploy'].setdefault('labels', {})['com.rokorag.ingress-trust'] = hashlib.sha256(trust.read_bytes()).hexdigest()


def dynamic(profile, proof=''):
    value = {'tls': {'options': {'rokorag': {'minVersion': 'VersionTLS12', 'sniStrict': True}}},
             'http': {'middlewares': {'identity-prefix': {'stripPrefix': {'prefixes': [route_path('KEYCLOAK_PUBLIC_URL')]}},
                'logs-slash': logs_redirect(),
                'https-management': {'headers': {'customRequestHeaders': {'X-RokoRAG-HTTPS-Bootstrap': proof}}}}}}
    from shared.identity_routing import proxy_headers
    headers = proxy_headers(public_urls(profile)['KEYCLOAK_PUBLIC_URL'])
    # The Host router already restricts this entry point to the configured server.
    # Overwrite proxy-supplied headers, including ones sent by the browser.
    headers.pop('Host')
    headers['Forwarded'] = ''
    value['http']['middlewares']['identity-origin'] = {'headers': {'customRequestHeaders': headers}}
    if profile['mode'] != 'acme':
        root = '/etc/traefik/certificates/' + profile['revision']
        value['tls']['certificates'] = [{'certFile': root + '/chain.pem', 'keyFile': root + '/key.pem'}]
        # IP clients do not send SNI. Use the explicitly configured certificate,
        # never Traefik's automatically generated fallback certificate.
        try:
            ipaddress.ip_address(profile['hostname'])
        except ValueError:
            pass
        else:
            value['tls']['stores'] = {'default': {'defaultCertificate': value['tls']['certificates'][0]}}
            value['tls']['options']['rokorag']['sniStrict'] = False
    value['tls']['options']['default'] = dict(value['tls']['options']['rokorag'])
    return json.dumps(value, indent=2)
