"""Non-secret HTTPS configuration and stable browser addresses."""
import re

# Compatibility exports; address management lives in public_urls.
from shared.public_urls import URL_PATHS, public_urls, settings_for


def validate(value):
    if not isinstance(value, dict) or value.get('version') != 1:
        raise ValueError('Unsupported HTTPS configuration version.')
    allowed = {'version', 'hostname', 'port', 'mode', 'challenge', 'email', 'staging', 'revision', 'validity_days', 'identity_origin'}
    if set(value) - allowed:
        raise ValueError('Unknown HTTPS configuration field.')
    value = dict(value)
    # Upgrade legacy shared-issuer configurations without changing connector grants.
    value.pop('identity_origin', None)
    hostname = str(value.get('hostname', '')).lower().strip()
    import ipaddress
    try:
        ipaddress.ip_address(hostname)
        is_ip = True
    except ValueError:
        is_ip = False
        if (len(hostname) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', p) for p in hostname.split('.'))):
            raise ValueError('Enter a hostname or IP address without a scheme, port, or path.')
    value['hostname'] = hostname
    if 'port' in value and (type(value['port']) is not int or not 1 <= value['port'] <= 65535):
        raise ValueError('HTTPS port must be a whole number from 1 to 65535.')
    if value.get('mode') not in {'manual', 'acme', 'generated'}:
        raise ValueError('Choose ACME, a provided certificate, or a generated certificate.')
    if value['mode'] == 'generated':
        days = value.get('validity_days', 365)
        if type(days) is not int or not 1 <= days <= 36500:
            raise ValueError('Certificate validity must be a whole number of days between 1 and 36500.')
        value['validity_days'] = days
    if value['mode'] == 'acme':
        if is_ip or '.' not in hostname:
            raise ValueError('ACME requires a fully qualified DNS hostname.')
        if value.get('challenge') not in {'http', 'cloudflare'}:
            raise ValueError('Choose HTTP or Cloudflare DNS validation.')
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value.get('email', '')):
            raise ValueError('Enter an ACME account email address.')
    if type(value.get('staging', False)) is not bool:
        raise ValueError('ACME staging must be true or false.')
    if 'revision' in value and not re.fullmatch(r'[a-f0-9]{32}', value['revision']):
        raise ValueError('Invalid certificate revision.')
    return value
