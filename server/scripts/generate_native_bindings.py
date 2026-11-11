# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Regenerate Python gRPC bindings from the monorepo Native contracts."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--native-repo', required=True, type=Path,
                        help='Path to the monorepo win-native directory.')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    contracts = args.native_repo.resolve() / 'contracts'
    files = sorted((contracts / 'rokorag/native/v1').glob('*.proto'))
    if not files:
        parser.error(f'No RokoRAG Native contracts found in {contracts}.')
    try:
        import grpc_tools
        from grpc_tools import protoc
    except ImportError:
        parser.error('grpcio-tools is required to regenerate Native bindings.')
    include = Path(grpc_tools.__file__).resolve().parent / '_proto'
    result = protoc.main(['protoc', f'-I{contracts}', f'-I{include}',
                          f'--python_out={root}', f'--grpc_python_out={root}',
                          *(str(file) for file in files)])
    if result:
        return result
    lines = [
        '# Generated contract bindings',
        '',
        'These files are generated from `win-native/contracts/rokorag/native/v1`',
        'using `grpcio-tools` 1.83.1 and protobuf 7.35.1.',
        'Do not edit the generated Python modules by hand.',
        '',
        'Run `python scripts/generate_native_bindings.py --native-repo PATH` from the',
        'application repository with the matching contract toolchain installed.',
        '',
        '| Contract | SHA-256 |',
        '|---|---|',
    ]
    for file in files:
        lines.append(f'| `{file.name}` | `{hashlib.sha256(file.read_bytes()).hexdigest()}` |')
    (root / 'rokorag/native/v1/GENERATED.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f'Generated {len(files)} Native contracts.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
