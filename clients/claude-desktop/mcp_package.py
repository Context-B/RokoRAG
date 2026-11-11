#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
"""Build Claude Desktop MCP server bundles that proxy requests to RokoRAG.

Compile the Go stdio-to-HTTPS proxy and package it into .mcpb files for
Windows and macOS. Each bundle passes the configured RokoRAG MCP server
URL to the proxy as a command-line argument.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import zipfile


MODULE_DIR = Path(__file__).resolve().parent
TARGETS = (('windows', 'amd64'), ('windows', 'arm64'),
           ('darwin', 'amd64'), ('darwin', 'arm64'))


def https_url(value):
    try:
        parsed = urlsplit(value)
        parsed.port  # Validate malformed/out-of-range ports before building.
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or '?' in value or '#' in value
                or any(c.isspace() or ord(c) < 32 for c in value)):
            raise ValueError()
    except ValueError:
        raise argparse.ArgumentTypeError(
            'URL must be a full HTTPS MCP endpoint without credentials, query, or fragment.') from None
    return value


def version_number(value):
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value):
        raise argparse.ArgumentTypeError('Version must be major.minor.patch.')
    return value


def manifest(url, version, target_os, diagnostic, auth_url=None):
    name = 'rokorag-proxy' + ('.exe' if target_os == 'windows' else '')
    suffix = '-diagnostic' if diagnostic else ''
    description = 'Connect Claude Desktop to your RokoRAG HTTPS endpoint.'
    if diagnostic:
        description += ' DIAGNOSTIC: records credentials, environment, and document contents in local logs.'
    arguments = ['--url', url, '--capture', 'raw' if diagnostic else 'off']
    if auth_url:
        if target_os != 'windows':
            raise ValueError('Windows authentication bundles require Windows.')
        arguments += ['--auth-url', auth_url]
    else:
        arguments += ['--oauth', '--client', 'claude']
    return {
        'manifest_version': '0.3', 'name': 'rokorag-proxy' + suffix,
        'version': version, 'description': description,
        'author': {'name': 'Context B LLC'}, 'license': 'GPL-3.0-only',
        'tools_generated': True,
        'compatibility': {'platforms': ['win32' if target_os == 'windows' else 'darwin']},
        'server': {
            'type': 'binary', 'entry_point': 'server/' + name,
            'mcp_config': {
                'command': '${__dirname}/server/' + name,
                'args': arguments,
            },
        },
    }


def write_bundle(path, metadata, binary):
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data, mode in (
            ('manifest.json', json.dumps(metadata, indent=2).encode('utf-8'), 0o644),
            (metadata['server']['entry_point'], binary, 0o755),
        ):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3  # Unix mode bits must survive Windows packaging.
            entry.external_attr = (stat.S_IFREG | mode) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)


def build_bundles(url, version, output, auth_url=None):
    go = shutil.which('go')
    if not go:
        raise RuntimeError('Go 1.26 or later is required. Install Go and put its executable on PATH.')
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='rokorag-proxy-build-') as temporary:
        for target_os, arch in TARGETS:
            if auth_url and target_os != 'windows':
                continue
            name = 'rokorag-proxy' + ('.exe' if target_os == 'windows' else '')
            binary_path = Path(temporary) / name
            environment = {key: value for key, value in os.environ.items()
                           if key.upper() not in {'GOOS', 'GOARCH', 'CGO_ENABLED'}}
            environment.update(GOOS=target_os, GOARCH=arch, CGO_ENABLED='0')
            print(f'Building {target_os}/{arch}...', flush=True)
            try:
                subprocess.run([go, 'build', '-trimpath', '-ldflags=-s -w', '-o',
                                str(binary_path), './cmd/proxy'], cwd=MODULE_DIR,
                               env=environment, check=True)
            except subprocess.CalledProcessError as error:
                raise RuntimeError(f'Go build failed for {target_os}/{arch} '
                                   f'(exit {error.returncode}); see compiler output above.') from error
            binary = binary_path.read_bytes()
            for diagnostic in (False, True):
                suffix = '-diagnostic' if diagnostic else ''
                path = output / f'rokorag-proxy-{version}-{target_os}-{arch}{suffix}.mcpb'
                write_bundle(path, manifest(url, version, target_os, diagnostic, auth_url), binary)
                print(path, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, type=https_url, help='Deployment HTTPS MCP URL')
    parser.add_argument('--auth-url', type=https_url, help='Native HTTPS /auth/windows/token URL; produces Windows bundles only')
    parser.add_argument('--version', default=(MODULE_DIR / 'VERSION').read_text().strip(), type=version_number, help='Bundle version (defaults to VERSION)')
    parser.add_argument('--out', type=Path, default=MODULE_DIR / 'dist', help='Output directory')
    args = parser.parse_args(argv)
    if args.auth_url and urlsplit(args.auth_url).path != '/auth/windows/token':
        parser.error('--auth-url must end with /auth/windows/token')
    try:
        build_bundles(args.url, args.version, args.out, args.auth_url)
    except (OSError, RuntimeError) as error:
        print(f'mcp_package: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
