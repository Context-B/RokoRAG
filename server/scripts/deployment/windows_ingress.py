"""Prepare the Windows installation's file-provider routes and TLS assets.

configure maps the shared ingress labels to Traefik JSON. prepare writes active
configuration and locally generated certificates beneath the private state root.
"""
import json
from pathlib import Path

from shared.native_enrollment import atomic_write
from scripts.deployment import ingress_render, ingress_certificates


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
                        tls[field.split('.')[1]] = value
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
    # Application containers reach these services through their network aliases.
    for service in ('postgres', 'fastembed', 'docling'):
        if service in stack['services']:
            stack['services'][service].pop('ports', None)
    edge['networks'] = {'rokorag': {'aliases': [config['ingress']['hostname']]}}
    edge['command'] = [arg for arg in edge['command'] if not arg.startswith('--providers.swarm')]
    edge['volumes'] = [mount for mount in edge['volumes'] if mount['target'] != '/var/run/docker.sock']
    return document


def prepare(config, state, source):
    """Publish certificate revision, trust and navigation configuration before render."""
    ingress = config['ingress']
    root = state / 'ingress'
    certs = root / 'certificates' / ingress['revision']
    if ingress['mode'] == 'generated' and not certs.exists():
        from tempfile import TemporaryDirectory
        certs.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=certs.parent) as temporary:
            stage = Path(temporary) / 'revision'
            leaf, key, ca, _ = ingress_certificates.generate_certificate(
                ingress['hostname'], ingress.get('validity_days', 365))
            for name, data in [('chain.pem', leaf + ca), ('key.pem', key), ('ca.pem', ca)]:
                atomic_write(stage / name, data)
            stage.rename(certs)
    if ingress['mode'] != 'acme':
        for name in ('chain.pem', 'key.pem'):
            if not (certs / name).is_file():
                raise ValueError(f'Missing HTTPS certificate material at {certs / name}')
        ca = certs / 'ca.pem'
        if ca.exists():
            from cryptography.hazmat.primitives.serialization import Encoding
            # Windows enumerates its trust store in varying order. A stable bundle keeps
            # identical trust material from requesting replacement of healthy services.
            roots = ingress_certificates.roots(ca.read_bytes())
            bundle = b''.join(sorted({certificate.public_bytes(Encoding.PEM) for certificate in roots}))
            atomic_write(root / 'trust/bundle.pem', bundle)
    atomic_write(root / 'dynamic/navigation.yml', (source / 'deployment/traefik/dynamic.yml').read_bytes())
