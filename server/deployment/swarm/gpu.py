# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Interactive GPU selection on the deployment's Docker engine."""
import csv
import io
import json
import re
import subprocess
import uuid

UUID_PATTERN = r'GPU-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
from scripts.deployment.workflow import ConsoleUI


class GpuUnavailable(ValueError):
    """The selected Docker engine has no usable NVIDIA integration."""


def discover(docker):
    # Query the target engine, never the installer's potentially unrelated host.
    name = 'rokorag-gpu-probe-' + uuid.uuid4().hex
    try:
        result = subprocess.run(
            docker.prefix + ['run', '--rm', '--name', name, '--gpus', 'all',
                             'ubuntu:24.04', 'nvidia-smi',
                             '--query-gpu=uuid,name,memory.total', '--format=csv,noheader,nounits'],
            capture_output=True, text=True, timeout=120)
        if result.returncode:
            if any(message in result.stderr.casefold() for message in (
                    'could not select device driver', 'no nvidia gpu', 'no devices were found',
                    'nvidia-container-cli: initialization error')):
                raise GpuUnavailable('Docker cannot access an NVIDIA GPU on the selected engine.')
            raise ValueError('Docker GPU discovery failed. Check GPU driver and Docker GPU access.\n' + result.stderr.strip())
        devices = []
        for row in csv.reader(io.StringIO(result.stdout), skipinitialspace=True):
            if len(row) != 3 or not re.fullmatch(UUID_PATTERN, row[0].strip()):
                raise ValueError('Docker returned an invalid GPU inventory; settings were not changed.')
            device_id, model, memory = (v.strip() for v in row)
            devices.append((device_id, model, int(memory)))
        if len({d[0] for d in devices}) != len(devices):
            raise ValueError('Docker returned duplicate GPU identifiers.')
        return devices
    except subprocess.TimeoutExpired:
        raise ValueError('Docker GPU discovery timed out; settings were not changed.') from None
    finally:
        try:
            subprocess.run(docker.prefix + ['rm', '-f', name], capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            print(f'Could not confirm cleanup of temporary container {name}.')


def select(settings, devices):
    print('0. CPU (no GPU selected)')
    for number, (_, model, memory) in enumerate(devices, 1):
        print(f'{number}. {model} - {memory / 1024:g} GiB')
    choices = {'0': ''}
    choices.update({str(i): device[0] for i, device in enumerate(devices, 1)})
    selected = dict(settings)
    for service in ('DOCLING', 'FASTEMBED'):
        key = service + '_GPU_UUID'
        current = settings.get(key, '')
        default = next((n for n, value in choices.items() if value == current), None)
        if default is None:
            print(f'{service}: the saved GPU is unavailable; choose a replacement or CPU.')
        while True:
            answer = ConsoleUI().text(f'{service} device' + (f' [{default}]' if default is not None else '') + ': ').strip()
            answer = answer or default
            if answer in choices:
                selected[key] = choices[answer]
                break
            print('Enter a listed device number.')
    return selected


def configure(docker, settings):
    verify_runtime_configuration(docker)
    print('Checking GPUs available to Docker (the temporary probe may download Ubuntu).', flush=True)
    devices = discover(docker)
    if not devices:
        raise GpuUnavailable('No NVIDIA GPUs found on the selected Docker engine.')
    print(f'Found {len(devices)} NVIDIA GPU(s) available to Docker.', flush=True)
    while True:
        try:
            answer = ConsoleUI().text('Configure local GPUs? [y/N]: ').strip().lower()
        except EOFError:
            raise ValueError('GPU configuration input unavailable. Use --yes to reuse saved settings.') from None
        if answer in {'', 'n'}:
            print('Continuing without local GPUs; both services will use CPU.')
            return {**settings, 'DOCLING_GPU_UUID': '', 'FASTEMBED_GPU_UUID': ''}
        if answer == 'y':
            break
        print('Enter Y or N.')
    print('Choose a device for each service; both may share the same GPU.')
    selected = select(settings, devices)
    print('Device choices will be saved. GPU access and CUDA execution are checked before deployment.')
    return selected


def verify_runtime_configuration(docker):
    runtimes = json.loads(docker.run('info', '--format', '{{json .Runtimes}}'))
    if 'nvidia' not in (runtimes or {}):
        raise GpuUnavailable('The NVIDIA runtime is not registered on the selected Docker engine. '
                             'Install NVIDIA Container Toolkit to enable GPU use.')
    if docker.run('info', '--format', '{{.DefaultRuntime}}').strip() != 'nvidia':
        raise GpuUnavailable('GPU selection requires the NVIDIA default runtime for Swarm. '
                             'On Linux, run nvidia-ctk runtime configure --runtime=docker --set-as-default '
                             'and restart Docker to enable GPU use.')


def verify_gpu_runtime(docker, device):
    verify_runtime_configuration(docker)
    devices = discover(docker)
    if not devices:
        raise GpuUnavailable('No NVIDIA GPUs found on the selected Docker engine.')
    if device not in {item[0] for item in devices}:
        raise ValueError('The selected GPU is unavailable. Run deploy.py gpu to choose an available device or CPU.')


def deployment_settings(docker, settings):
    """Use CPU for this run when NVIDIA is absent, preserving saved GPU choices."""
    selected = {settings.get(service + '_GPU_UUID') for service in ('DOCLING', 'FASTEMBED')}
    selected.discard('')
    selected.discard(None)
    if not selected:
        return settings
    try:
        verify_runtime_configuration(docker)
        devices = discover(docker)
        if not devices:
            raise GpuUnavailable('No NVIDIA GPUs found on the selected Docker engine.')
    except GpuUnavailable as error:
        print(f'GPU integration not found: {error}', flush=True)
        print('Deploying Docling and FastEmbed on CPU for this run; saved GPU UUIDs are unchanged.', flush=True)
        return {**settings, 'DOCLING_GPU_UUID': '', 'FASTEMBED_GPU_UUID': ''}
    available = {device[0] for device in devices}
    if selected - available:
        raise ValueError('A selected GPU UUID is unavailable. Run deploy.py gpu to choose an available device or CPU.')
    return settings
