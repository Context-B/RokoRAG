"""Prepare the Windows installation's file-provider routes and TLS assets.

configure maps the shared ingress labels to Traefik JSON. prepare writes active
configuration and locally generated certificates beneath the private state root.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from shared.native_enrollment import atomic_write
from scripts.deployment import ingress_render, ingress_certificates


def import_revision(hostname, request, destination=None):
    """Validate a local PEM/PFX selection and optionally publish a private TLS revision.

    The caller supplies file paths and an optional password through stdin.
    Validation without a destination writes nothing. Returned information is
    limited to certificate metadata, even when the input includes a key.
    """
    def read(name):
        """Read a bounded file selected by the installer, or return empty bytes."""
        value = request.get(name)
        if not value:
            return b''
        with Path(value).open('rb') as stream:
            return ingress_certificates.bounded(stream.read(ingress_certificates.MAX_UPLOAD + 1))

    trust = read('trust')
    if trust:
        from cryptography import x509
        try:
            if not all(c.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
                       for c in x509.load_pem_x509_certificates(trust)):
                raise ValueError
        except (ValueError, x509.ExtensionNotFound):
            raise ValueError('The private trust bundle must contain PEM CA certificates.') from None
    password = request.get('password')
    certificate, key, info = ingress_certificates.import_certificate(
        hostname, read('certificate'), read('key'),
        password.encode() if password else None, trust, pfx=request.get('pfx', False))
    if destination is not None:
        if destination.exists():
            raise ValueError('The selected certificate revision already exists.')
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as temporary:
            stage = Path(temporary) / 'revision'
            atomic_write(stage / 'chain.pem', certificate)
            atomic_write(stage / 'key.pem', key)
            if trust:
                atomic_write(stage / 'ca.pem', trust)
            stage.rename(destination)
    return info


def configure(config, stack):
    """Build a file-provider document for enabled routes and internal service DNS."""
    document = json.loads(ingress_render.dynamic(config['ingress']))
    http = document['http']
    http.update(routers={}, services={})
    for service, spec in stack['services'].items():
        labels = spec['deploy'].get('labels', {})
        for label, value in labels.items():
            if not label.startswith('traefik.http.'):
                continue
            _, _, collection, name, field = label.split('.', 4)
            if collection == 'services':
                if field != 'loadbalancer.server.port':
                    raise ValueError(f'Unsupported ingress label {label}')
                http['services'][name] = {'loadBalancer': {'servers': [{'url': f'http://{service}:{int(value)}'}]}}
            elif collection == 'routers':
                if labels.get(f'traefik.http.routers.{name}.entrypoints') != 'websecure':
                    continue
                router = http['routers'].setdefault(name, {'service': name})
                if field == 'tls' or field.startswith('tls.'):
                    tls = router.setdefault('tls', {})
                    if field != 'tls':
                        option = field.split('.')[1]
                        tls['certResolver' if option == 'certresolver' else option] = value
                elif field in ('middlewares', 'entrypoints'):
                    router['entryPoints' if field == 'entrypoints' else field] = value.replace('@swarm', '@file').split(',')
                elif field in ('rule', 'priority', 'service'):
                    router[field] = int(value) if field == 'priority' else value
                else:
                    raise ValueError(f'Unsupported ingress label {label}')
            elif collection == 'middlewares':
                kind, prop = field.split('.', 1)
                props = http['middlewares'].setdefault(name, {}).setdefault(kind, {})
                if prop in ('authResponseHeaders', 'middlewares'):
                    value = value.replace('@swarm', '@file').split(',')
                elif prop == 'trustForwardHeader':
                    value = value == 'true'
                if prop == 'status':
                    value = value.split(',')
                if prop.startswith('statusRewrites.'):
                    props.setdefault('statusRewrites', {})[prop.split('.')[1]] = value
                else:
                    props[prop] = value
            else:
                raise ValueError(f'Unsupported ingress label {label}')
    edge = stack['services']['traefik']
    if config['ingress']['mode'] == 'acme':
        ingress = config['ingress']
        if ingress['challenge'] != 'cloudflare':
            raise ValueError('Windows ACME requires Cloudflare DNS validation.')
        # Give each candidate a private Linux filesystem for acme.json (mode 0600).
        # Rotation proves the new token by issuance; rollback reselects the old volume.
        key = 'acme_state'
        stack['volumes'][key] = {'name': config['stack'] + '-acme-' + ingress['revision']}
        for mount in edge['volumes']:
            if mount['target'] == '/var/lib/traefik':
                mount.update(type='volume', source=key)
            elif mount['target'] == '/run/rokorag-dns':
                mount['source'] = str(Path(mount['source']) / ingress['revision'])
        edge['volumes'] = [m for m in edge['volumes'] if m['target'] != '/etc/traefik/certificates']
    # Application containers reach these services through their network aliases.
    for service in ('postgres', 'fastembed', 'docling'):
        if service in stack['services']:
            stack['services'][service].pop('ports', None)
    edge['networks'] = {'rokorag': {'aliases': [config['ingress']['hostname']]}}
    edge['command'] = [arg for arg in edge['command'] if not arg.startswith('--providers.swarm')]
    edge['volumes'] = [mount for mount in edge['volumes'] if mount['target'] != '/var/run/docker.sock']
    return document


def generate_revision(ingress, certs):
    """Stage a local CA and leaf at a private destination, reusing an existing revision on retry."""
    if certs.exists():
        return
    certs.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=certs.parent) as temporary:
        stage = Path(temporary) / 'revision'
        leaf, key, ca, _ = ingress_certificates.generate_certificate(
            ingress['hostname'], ingress.get('validity_days', 365))
        for name, data in [('chain.pem', leaf + ca), ('key.pem', key), ('ca.pem', ca)]:
            atomic_write(stage / name, data)
        stage.rename(certs)


def prepare(config, state, source):
    """Publish certificate revision, trust and navigation configuration before render."""
    ingress = config['ingress']
    root = state / 'ingress'
    certs = root / 'certificates' / ingress['revision']
    if ingress['mode'] == 'generated':
        generate_revision(ingress, certs)
    trust = b''
    if ingress['mode'] == 'acme':
        if not (root / 'dns' / ingress['revision'] / 'token').is_file():
            raise ValueError('The Cloudflare DNS token is missing. Enter it again in Windows Setup.')
    else:
        for name in ('chain.pem', 'key.pem'):
            if not (certs / name).is_file():
                raise ValueError(f'Missing HTTPS certificate material at {certs / name}')
        ca = certs / 'ca.pem'
        trust = ca.read_bytes() if ca.exists() else b''
    from cryptography.hazmat.primitives.serialization import Encoding
    # Build trust on clean ACME installs too; a previous private CA must not persist.
    roots = ingress_certificates.roots(trust)
    bundle = b''.join(sorted({certificate.public_bytes(Encoding.PEM) for certificate in roots}))
    atomic_write(root / 'trust/bundle.pem', bundle)
    atomic_write(root / 'dynamic/navigation.yml', (source / 'deployment/traefik/dynamic.yml').read_bytes())
