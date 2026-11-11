# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Read-only authorized MCP smoke check."""
import argparse
import asyncio
import getpass
import json
import warnings
import os
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def check(query, token):
    url = os.environ.get('ROKORAG_MCP_URL', 'http://127.0.0.1:8025/mcp')
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(url.removesuffix('/mcp') + '/healthz')
    if response.status_code != 200:
        raise RuntimeError('MCP service is unavailable')
    async with asyncio.timeout(120):
        async with streamablehttp_client(url, headers={'Authorization':'Bearer ' + token}) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                response = await session.call_tool('search', {'query':query, 'limit':3})
                if response.isError or not response.structuredContent or response.structuredContent.get('subject_verified') is not True:
                    raise RuntimeError('Authorized search did not succeed')
                print(json.dumps({'authorized_search':'passed', 'results':len(response.structuredContent['results'])}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--query', required=True)
    args = parser.parse_args()
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        token = getpass.getpass('Native user access token (hidden): ').strip()
    if not token or any(c.isspace() for c in token):
        parser.error('A Native user access token is required')
    asyncio.run(check(args.query, token))


if __name__ == '__main__':
    main()
