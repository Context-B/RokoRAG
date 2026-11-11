"""Shared administrator action for inline and standalone browser approval."""
import asyncio
import os
import re


async def approve(request, form):
    from console.chat_clients import _post_chat
    code = str(form.get('code', '')).strip().upper()
    if not re.fullmatch(r'[0-9A-F]{32}', code):
        raise ValueError('Enter the complete 32-character code from the document tab. Copy only the code.')
    if form.get('confirm') != 'on':
        raise ValueError('Confirm that you opened the document requesting access.')
    headers = {'X-RokoRAG-Console-Session': request.cookies.get('rokorag_console_session', ''),
               'X-RokoRAG-Console-CSRF': request.headers.get('x-csrf-token', '') or getattr(request.state, 'csrf_token', '')}
    base = os.environ.get('ROKORAG_URL', 'http://rokorag:8000').rstrip('/')
    try:
        status, result = await asyncio.to_thread(_post_chat, base + '/api/v1/documents/browser/admin',
                                                {'operation': 'approve', 'code': code}, headers)
    except OSError:
        raise ValueError('Could not reach the document service. Keep this code and retry when the connection is restored.') from None
    if status in (400, 401):
        raise ValueError('This code is invalid, expired, or already used. Check the document tab; if it has not opened, select Get a new code there.')
    if status == 403:
        raise ValueError('Administrator authorization is required. Sign in to the console again and retry.')
    if status == 410:
        raise ValueError('Reopen the citation and sign in. Browser approval codes are no longer used.')
    if status != 200 or result.get('approved') is not True:
        raise ValueError('Browser approval is unavailable. Check Native connectivity, then retry with this code.')
    return 'Browser approved. Return to the document tab; your document will open automatically.'
