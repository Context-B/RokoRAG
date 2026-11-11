# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Bound concurrent conversions before reading their uploads."""
import logging
import os
from contextvars import ContextVar
if os.environ.get('ROKORAG_MODEL_CACHE'):
    import model_runtime  # Prepare the view before Docling imports its settings.
from docling_serve.app import create_app

capacity_response = ContextVar('capacity_response', default=False)
# Uvicorn logs response headers synchronously during send(). Suppress only
# expected admission refusals, leaving actual request failures visible.
logging.getLogger('uvicorn.access').addFilter(lambda record: not capacity_response.get())


class Admission:
    def __init__(self, app):
        self.app = app
        self.busy = 0
        self.capacity = int(os.environ.get('DOCLING_SERVE_ENG_LOC_NUM_WORKERS', '1'))
        if not 1 <= self.capacity <= 4:
            raise ValueError('DOCLING_SERVE_ENG_LOC_NUM_WORKERS must be between 1 and 4')

    async def __call__(self, scope, receive, send):
        conversion = scope['type'] == 'http' and scope.get('method') == 'POST' and (
            scope.get('path', '').startswith(('/v1/chunk/', '/v1/convert/')))
        if not conversion:
            return await self.app(scope, receive, send)
        if self.busy >= self.capacity:
            token = capacity_response.set(True)
            try:
                await send({'type': 'http.response.start', 'status': 503,
                            'headers': [(b'retry-after', b'2'), (b'x-rokorag-parser-busy', b'1')]})
                await send({'type': 'http.response.body', 'body': b'Conversion capacity is occupied'})
            finally:
                capacity_response.reset(token)
            return
        self.busy += 1
        try:
            # Only synchronous endpoints are admitted: async submission would
            # release the gate while conversion still runs in the background.
            if scope['path'].endswith('/async'):
                await send({'type': 'http.response.start', 'status': 400, 'headers': []})
                await send({'type': 'http.response.body', 'body': b'Use synchronous conversion'})
            else:
                await self.app(scope, receive, send)
        finally:
            self.busy -= 1


def verify_accelerator():
    device = os.environ.get('DOCLING_DEVICE', 'cpu')
    if not device.startswith('cuda'):
        return
    import torch
    import ctypes
    import subprocess
    if not torch.version.cuda:
        raise RuntimeError('The selected Docling image has CPU-only PyTorch. Choose a CUDA-enabled Docling image or CPU processing.')
    driver = subprocess.check_output(
        ['nvidia-smi', '--query-gpu=driver_version', '--format=csv,noheader'], text=True, timeout=15).strip().splitlines()[0]
    supported = ctypes.c_int()
    cuda = ctypes.CDLL('libcuda.so.1')
    if cuda.cuDriverGetVersion(ctypes.byref(supported)) != 0 or supported.value <= 0:
        raise RuntimeError(f'Cannot determine CUDA support for NVIDIA driver {driver}. Check Docker GPU access.')
    major = supported.value // 1000
    minor = (supported.value % 1000) // 10
    print(f'NVIDIA driver {driver}: CUDA driver API {major}.{minor}; Docling PyTorch CUDA {torch.version.cuda}.', flush=True)
    # CUDA 11+ permits minor-version compatibility. Kernel execution below is
    # still required: version support alone does not prove the image can run.
    if major < int(torch.version.cuda.split('.')[0]):
        raise RuntimeError(f'NVIDIA driver {driver} is too old for this Docling image '
                           f'(driver CUDA {major}.{minor}, image CUDA {torch.version.cuda}). '
                           'Update the NVIDIA driver on the Docker host and restart Docker/WSL, '
                           'or select a compatible DOCLING_IMAGE or CPU processing.')
    if not torch.cuda.is_available():
        raise RuntimeError('Docling GPU was selected, but CUDA is unavailable. Check the image, driver and Docker GPU access.')
    value = torch.ones((2, 2), device=device)
    if (value @ value).sum().item() != 8:
        raise RuntimeError('Docling CUDA execution check failed')
    print(f'Docling CUDA execution verified: {torch.cuda.get_device_name(device)}', flush=True)

verify_accelerator()
app = Admission(create_app())
