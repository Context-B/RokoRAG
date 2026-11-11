# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Validate the actual CUDA provider, without downloading an embedding model."""
import os
import warnings
from functools import lru_cache


@lru_cache(maxsize=1)
def use_cuda():
    device = os.environ.get('FASTEMBED_DEVICE', 'cpu')
    if device == 'cpu':
        return False
    if device != 'cuda':
        raise ValueError('FASTEMBED_DEVICE must be cpu or cuda')
    import ctypes
    import subprocess
    import numpy as np
    import onnx
    import onnxruntime as ort
    driver = subprocess.check_output(['nvidia-smi', '--query-gpu=driver_version',
                                     '--format=csv,noheader'], text=True, timeout=15).splitlines()[0]
    supported = ctypes.c_int()
    if ctypes.CDLL('libcuda.so.1').cuDriverGetVersion(ctypes.byref(supported)) != 0:
        raise RuntimeError('Cannot query NVIDIA driver CUDA support')
    if supported.value < 12000:
        raise RuntimeError(f'NVIDIA driver {driver} is too old for FastEmbed CUDA 12. Update the host driver or select CPU.')
    ort.preload_dlls(directory='')
    graph = onnx.helper.make_graph([onnx.helper.make_node('MatMul', ['x', 'x'], ['y'])], 'cuda-check',
        [onnx.helper.make_tensor_value_info('x', onnx.TensorProto.FLOAT, [2, 2])],
        [onnx.helper.make_tensor_value_info('y', onnx.TensorProto.FLOAT, [2, 2])])
    model = onnx.helper.make_model(graph, opset_imports=[onnx.helper.make_opsetid('', 17)], ir_version=9)
    options = ort.SessionOptions()
    options.add_session_config_entry('session.disable_cpu_ep_fallback', '1')
    session = ort.InferenceSession(model.SerializeToString(), sess_options=options,
                                   providers=[('CUDAExecutionProvider', {'device_id': 0})])
    if 'CUDAExecutionProvider' not in session.get_providers():
        raise RuntimeError('FastEmbed CUDA provider could not start; refusing CPU fallback')
    if not np.array_equal(session.run(None, {'x': np.ones((2, 2), dtype=np.float32)})[0], np.full((2, 2), 2)):
        raise RuntimeError('FastEmbed CUDA computation failed')
    # FastEmbed otherwise only warns when model initialization falls back to CPU.
    warnings.filterwarnings('error', message='Attempt to set CUDAExecutionProvider failed.*', category=RuntimeWarning)
    print(f'FastEmbed CUDA computation verified; NVIDIA driver {driver}; ONNX Runtime {ort.__version__}.', flush=True)
    return True


if __name__ == '__main__':
    use_cuda()
