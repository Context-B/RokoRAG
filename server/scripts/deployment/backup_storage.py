"""Dedicated remote namespace and measured S3 read/write/delete validation."""
import hashlib
import re
import secrets
from urllib.parse import urlsplit


def validate_s3(value):
    if not isinstance(value, dict):
        raise ValueError('Storage settings are required.')
    result = {key: str(value.get(key, '')).strip() for key in
              ('s3Bucket', 's3Region', 's3AccessKey', 's3SecretKey', 's3Endpoint', 's3Prefix')}
    # Never silently strip spaces from secrets.
    result['s3SecretKey'] = value.get('s3SecretKey', '')
    if not all(result[key] for key in ('s3Bucket', 's3Region', 's3AccessKey', 's3SecretKey', 's3Prefix')):
        raise ValueError('Bucket, region, credentials and a dedicated prefix are required.')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9/_.-]{0,199}', result['s3Prefix']):
        raise ValueError('Use a dedicated storage prefix containing letters, digits, slashes, dots, dashes or underscores.')
    if any(part in {'', '.', '..'} for part in result['s3Prefix'].strip('/').split('/')):
        raise ValueError('Invalid storage prefix.')
    if result['s3Endpoint']:
        endpoint = urlsplit(result['s3Endpoint'])
        if (endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username or endpoint.password
                or endpoint.query or endpoint.fragment or endpoint.path not in {'', '/'}):
            raise ValueError('Use an HTTPS S3 endpoint without credentials, paths or query strings.')
    result.update(type='S3', isVirtualHostedStyle=value.get('isVirtualHostedStyle') is True,
                  isSkipTlsVerify=False)
    result['s3Prefix'] = result['s3Prefix'].rstrip('/')
    return result


class S3:
    def __init__(self, config, *, client=None):
        self.config = validate_s3(config)
        if client is None:
            import boto3
            from botocore.config import Config
            client = boto3.client('s3', endpoint_url=self.config['s3Endpoint'] or None,
                region_name=self.config['s3Region'], aws_access_key_id=self.config['s3AccessKey'],
                aws_secret_access_key=self.config['s3SecretKey'], config=Config(
                    connect_timeout=10, read_timeout=60, retries={'max_attempts': 3},
                    s3={'addressing_style': 'virtual' if self.config['isVirtualHostedStyle'] else 'path'}))
        self.client = client
        self.bucket = self.config['s3Bucket']

    def key(self, name):
        if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}', name):
            raise ValueError('Invalid recovery object name.')
        return self.config['s3Prefix'] + '/rokorag-recovery/' + name

    def probe(self):
        name = 'probe-' + secrets.token_hex(16)
        data = secrets.token_bytes(4096)
        key = self.key(name)
        written = False
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data)
            written = True
            body = self.client.get_object(Bucket=self.bucket, Key=key)['Body']
            try:
                returned = body.read(len(data) + 1)
            finally:
                body.close()
            if returned != data:
                raise ValueError('Remote storage returned different probe contents.')
        finally:
            if written:
                self.client.delete_object(Bucket=self.bucket, Key=key)
        # Confirm delete visibility, including providers that acknowledge but do
        # not honor deletion. Versioned buckets may retain older object versions.
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
        except self.client.exceptions.ClientError as error:
            if error.response.get('ResponseMetadata', {}).get('HTTPStatusCode') != 404:
                raise
        else:
            raise ValueError('The storage probe still exists after deletion.')
        return hashlib.sha256(data).hexdigest()

    def upload(self, path, name):
        self.client.upload_file(str(path), self.bucket, self.key(name))

    def download(self, name, path, max_bytes=4 * 1024**3):
        result = self.client.get_object(Bucket=self.bucket, Key=self.key(name))
        body = result['Body']
        try:
            if result.get('ContentLength', max_bytes + 1) > max_bytes:
                raise ValueError('The remote recovery package exceeds its download budget.')
            with open(path, 'xb') as output:
                count = 0
                while data := body.read(1024 * 1024):
                    count += len(data)
                    if count > max_bytes:
                        raise ValueError('The remote recovery package exceeds its download budget.')
                    output.write(data)
        finally:
            body.close()

    def delete(self, name):
        self.client.delete_object(Bucket=self.bucket, Key=self.key(name))

    def list_packages(self):
        prefix = self.key('package-')
        result = []
        for page in self.client.get_paginator('list_objects_v2').paginate(Bucket=self.bucket, Prefix=prefix):
            for item in page.get('Contents', []):
                name = item['Key'].removeprefix(self.config['s3Prefix'] + '/rokorag-recovery/')
                if re.fullmatch(r'package-[0-9TZ-]+-[a-f0-9]{32}\.tar\.age', name):
                    result.append(dict(name=name, size=item['Size'], modified=item['LastModified'].isoformat()))
        return sorted(result, key=lambda item: item['name'], reverse=True)
