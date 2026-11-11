# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
import anyio
from starlette.responses import StreamingResponse


class ClosingStreamingResponse(StreamingResponse):
    """Release upstream resources even if the client disconnects before iteration."""
    async def __call__(self, scope, receive, send):
        cleanup, self.background = self.background, None
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                if cleanup is not None:
                    await cleanup()
