"""Route gateway links to Console model management after identity setup."""
# SPDX-License-Identifier: GPL-3.0-only
from fastapi.responses import PlainTextResponse, RedirectResponse

def open_bifrost(state):
    """Return the model-management redirect or deny access until setup completes."""
    if state.status != 'complete':
        return PlainTextResponse('Complete identity setup first.', status_code=403)
    return RedirectResponse('/admin/ai?tab=models', status_code=303)
