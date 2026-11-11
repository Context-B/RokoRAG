# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Public chat settings owned by the RokoRAG deployment."""
from uuid import NAMESPACE_URL, uuid5


def chat_configuration(config):
    settings = config['settings']
    identity_mode = settings.get('MCP_IDENTITY_MODE')
    if identity_mode not in {'native_single_user', 'entra', 'okta'}:
        raise ValueError('MCP_IDENTITY_MODE must explicitly select native_single_user or entra (legacy okta is Claude-only)')
    try:
        port = int(settings.get('ROKORAG_CHAT_LOCAL_PORT', '7447'))
    except (ValueError, TypeError):
        raise ValueError('ROKORAG_CHAT_LOCAL_PORT must be an integer between 1024 and 65535') from None
    if not 1024 <= port <= 65535:
        raise ValueError('ROKORAG_CHAT_LOCAL_PORT must be between 1024 and 65535')
    result = {
        'mode': settings.get('MCP_AUTH_MODE', 'native_single_user') if settings.get('MCP_ENABLED') == 'true' and settings.get('MCP_OPENAI_ENABLED', 'true') == 'true' else 'disabled',
        # The runtime resolver replaces this placeholder only after a Cloudflare
        # connection has a verified public address. Until then Native stays disabled.
        'issuer': 'https://rokorag-' + uuid5(NAMESPACE_URL, config['stack']).hex + '.invalid',
        'port': port,
        'redirectUri': '',
        'tunnelResource': '',
        'publicOAuth': False,
        'identityMode': identity_mode,
    }

    for name in ('MCP_OPENAI_ENABLED', 'MCP_CLAUDE_ENABLED'):
        if settings.get(name, 'true' if name == 'MCP_OPENAI_ENABLED' else 'false') not in {'true', 'false'}:
            raise ValueError(name + ' must be true or false')
    enabled = settings.get('MCP_ENABLED') == 'true' and settings.get('MCP_CLAUDE_ENABLED', 'false') == 'true'
    origin = settings.get('ROKORAG_CLAUDE_ORIGIN', '').rstrip('/')
    if origin:
        from shared.chat_providers import public_origin
        origin = public_origin(origin)
    try:
        claude_port = int(settings.get('ROKORAG_CLAUDE_LOCAL_PORT', '7448'))
    except (ValueError, TypeError):
        raise ValueError('ROKORAG_CLAUDE_LOCAL_PORT must be an integer') from None
    if not 1024 <= claude_port <= 65535 or (settings.get('MCP_ENABLED') == 'true' and result['mode'] != 'disabled' and claude_port == port):
        raise ValueError('Claude requires a distinct local port between 1024 and 65535')
    result['claude'] = dict(mode='native_single_user' if enabled and origin else 'disabled',
        issuer=origin, port=claude_port, redirectUri='', tunnelResource='', identityMode=identity_mode)
    if config.get('ingress') and config.get('native_agent') and settings.get('MCP_ENABLED') == 'true':
        from shared.ingress import public_urls
        result['direct'] = dict(mode='disabled', issuer=public_urls(config['ingress'])['CONSOLE_PUBLIC_URL'],
            port=7449, redirectUri='', tunnelResource='', identityMode=identity_mode, approvedClients='[]')
        if 7449 in {port, claude_port}:
            raise ValueError('Port 7449 is reserved for direct MCP authentication.')
    from shared.windows_authentication import windows_authentication
    windows = windows_authentication(settings)
    if windows:
        provider, options = windows
        if provider not in result:
            raise ValueError('Windows authentication requires the selected MCP deployment')
        if options['port'] in {port, claude_port, 7449}:
            raise ValueError('Windows authentication requires a separate listener port')
        result[provider]['windowsAuthentication'] = options
    return result
