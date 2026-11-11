"""Validate and import certificates without logging or retaining upload passwords."""
import datetime
import ssl
import ipaddress
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.verification import PolicyBuilder, Store

MAX_UPLOAD = 2 * 1024 * 1024


def bounded(value):
    if not isinstance(value, bytes) or not value or len(value) > MAX_UPLOAD:
        raise ValueError('Certificate uploads must be nonempty and at most 2 MiB.')
    return value


def roots(trust=b''):
    public = ssl.create_default_context().get_ca_certs(binary_form=True)
    result = [x509.load_der_x509_certificate(c) for c in public]
    if trust:
        result.extend(x509.load_pem_x509_certificates(bounded(trust)))
    if not result:
        raise ValueError('No trusted CA certificates are available.')
    return result


def certificate_info(cert):
    now = datetime.datetime.now(datetime.timezone.utc)
    days = (cert.not_valid_after_utc - now).days
    return {'subject': cert.subject.rfc4514_string(), 'issuer': cert.issuer.rfc4514_string(),
            'expires': cert.not_valid_after_utc.isoformat(), 'days_remaining': days,
            'warning': 'expired' if days < 0 else '7 days' if days <= 7 else '14 days' if days <= 14 else '30 days' if days <= 30 else ''}


def import_certificate(hostname, certificate, key=b'', password=None, trust=b'', pfx=False):
    try:
        if pfx:
            private, leaf, extra = pkcs12.load_key_and_certificates(bounded(certificate), password)
            certificates = [leaf, *extra] if leaf else []
        else:
            certificates = x509.load_pem_x509_certificates(bounded(certificate))
            private = serialization.load_pem_private_key(bounded(key), password=password)
        if not certificates or private is None:
            raise ValueError('Missing certificate or private key.')
        leaf = certificates[0]
        public = lambda k: k.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if public(private.public_key()) != public(leaf.public_key()):
            raise ValueError('Certificate and key do not match.')
        verifier = PolicyBuilder().store(Store(roots(trust))).build_server_verifier(server_identity(hostname))
        verifier.verify(leaf, certificates[1:])
        return (b''.join(c.public_bytes(serialization.Encoding.PEM) for c in certificates),
                private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
                certificate_info(leaf))
    except Exception as error:
        # Crypto exception text can contain upload-derived content. Give a bounded
        # actionable message rather than reflecting certificates or key material.
        raise ValueError('Certificate validation failed. Check the password, matching private key, DNS name, expiry, server usage, full chain, and trusted CA bundle.') from None


def trust_bundle(extra):
    return b''.join(c.public_bytes(serialization.Encoding.PEM) for c in roots(extra))


def server_identity(hostname):
    try:
        return x509.IPAddress(ipaddress.ip_address(hostname))
    except ValueError:
        return x509.DNSName(hostname)


def generate_certificate(hostname, days, ca_pem=b'', ca_key_pem=b''):
    """Return server chain/key and CA certificate/key; callers protect private files."""
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import hashes
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    from shared.ingress import validate
    validate(dict(version=1, mode='generated', hostname=hostname, validity_days=days))
    now = datetime.datetime.now(datetime.timezone.utc)
    expires = now + datetime.timedelta(days=days)
    if ca_pem:
        ca = x509.load_pem_x509_certificate(ca_pem)
        ca_key = serialization.load_pem_private_key(ca_key_pem, password=None)
        if ca.not_valid_after_utc <= expires:
            raise ValueError('The local CA does not cover the requested lifetime. Confirm CA replacement; client machines will need to trust the new CA certificate.')
    else:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'RokoRAG local CA')])
        ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
              .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - datetime.timedelta(minutes=5))
              .not_valid_after(expires + datetime.timedelta(days=365))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
              .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'RokoRAG server')]))
            .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(expires)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([server_identity(hostname)]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, None, None), critical=True)
            .sign(ca_key, hashes.SHA256()))
    pem = lambda c: c.public_bytes(serialization.Encoding.PEM)
    private = lambda k: k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return pem(leaf), private(key), pem(ca), private(ca_key)
