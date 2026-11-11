# SPDX-License-Identifier: GPL-3.0-only
"""Legacy navigation entry; provider management lives in RokoRAG Console."""
from fastapi.responses import PlainTextResponse, RedirectResponse

def open_litellm(state):
    if state.status != 'complete':
        return PlainTextResponse('Complete identity setup first.', status_code=403)
    return RedirectResponse('/admin/ai?tab=models', status_code=303)
