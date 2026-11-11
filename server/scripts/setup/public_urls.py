"""Choose browser-facing addresses without changing internal service routing."""
import argparse
import ipaddress
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from scripts.deployment import docker_operations as ops


def local_host(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_host(value):
    host = value.strip().strip('[]')
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        if len(host) <= 253 and all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                                   for label in host.split('.')):
            return host.lower()
    raise ValueError('Enter a hostname or IP address, without a scheme, port, or path (for example ubrr).')


def configure(path, host=None, *, prompt=input):
    path = Path(path)
    config = json.loads(path.read_text(encoding='utf-8-sig'))
    if config.get('ingress'):
        from shared.ingress import public_urls
        if host is not None and host != config['ingress']['hostname']:
            raise ValueError('Use HTTPS and certificates to change the hostname and validate its certificate.')
        config['settings'].update(public_urls(config['ingress']))
        ops.write_json(path, config)
        print('Keeping managed HTTPS addresses; use HTTPS and certificates to change them.')
        print('Open Console at ' + config['settings']['CONSOLE_PUBLIC_URL'])
        return
    settings = config['settings']
    urls = {key: value for key, value in settings.items() if key.endswith('_PUBLIC_URL')}
    pending = {key: value for key, value in urls.items() if local_host(urlsplit(value).hostname)}
    current = urlsplit(settings['CONSOLE_PUBLIC_URL']).hostname
    if not pending:
        print(f'Saved public hostname or IP: {current}')
        print('This address must resolve from browsers AND Docker containers; a host-only hosts-file entry is insufficient.')
        if host is None and (sys.stdin.isatty() or prompt is not input):
            host = prompt(f'Public hostname or IP address [{current}] (Enter to keep): ').strip() or None
        if host is not None:
            pending = {key: value for key, value in urls.items() if urlsplit(value).hostname == current}
    if pending:
        print('Public service addresses must resolve and be reachable from browsers and Docker containers.')
        print('Enter the Docker host DNS name or IP, for example ubrr. Use localhost only for local evaluation.')
        if host is None and not sys.stdin.isatty() and prompt is input:
            raise ValueError(f'Configure the *_PUBLIC_URL values in {path}, or rerun setup interactively.')
        while True:
            try:
                chosen = validate_host(host if host is not None else prompt('Public hostname or IP address: '))
                break
            except ValueError as error:
                if host is not None:
                    raise
                print(error)
        authority = f'[{chosen}]' if ':' in chosen else chosen
        changes = {}
        for key, value in pending.items():
            parsed = urlsplit(value)
            port_key = key.replace('_PUBLIC_URL', '_HOST_PORT')
            port = settings.get(port_key) or parsed.port
            changes[key] = urlunsplit((parsed.scheme, authority + (f':{port}' if port else ''),
                                      parsed.path, parsed.query, parsed.fragment))
        print('Service addresses (existing custom URLs are preserved):')
        for key, value in {**urls, **changes}.items():
            print(f'  {key}: {value}')
        settings.update(changes)
        ops.write_json(path, config)
    else:
        print(f'Keeping saved public service addresses from {path}.')
    print(f'Open Console at {settings["CONSOLE_PUBLIC_URL"]}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--host')
    args = parser.parse_args()
    try:
        configure(args.path, args.host)
    except (ValueError, OSError, EOFError) as error:
        parser.exit(1, f'Public service addresses: {error}\n')
