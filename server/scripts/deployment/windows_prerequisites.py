"""Read-only Windows prerequisite diagnostics; never install or restart anything."""
import json
import re
import subprocess
import sys

DOCKER_HELP = 'https://docs.docker.com/engine/install/ubuntu/'
WSL_HELP = 'https://learn.microsoft.com/windows/wsl/install'


def probe(command):
    try:
        result = subprocess.run(command, capture_output=True, timeout=20)
        raw = result.stdout
        output = raw.decode('utf-16-le' if b'\x00' in raw else 'utf-8-sig', errors='replace')
        return result.returncode, output.strip()
    except (OSError, subprocess.SubprocessError):
        return None, ''


def windows_facts():
    code, output = probe(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
        "$ErrorActionPreference='Stop'; $o=Get-CimInstance Win32_OperatingSystem; "
        "$c=Get-CimInstance Win32_ComputerSystem; $p=Get-CimInstance Win32_Processor; "
        "@{build=[int]$o.BuildNumber; server=($o.ProductType -ne 1); "
        "virtualization=($c.HypervisorPresent -or ($p.VirtualizationFirmwareEnabled -contains $true)); "
        "vm=($c.Model -match 'Virtual|VMware|KVM')} | ConvertTo-Json -Compress"])
    try:
        facts = json.loads(output) if code == 0 else {}
        return facts if isinstance(facts, dict) else {}
    except ValueError:
        return {}


def diagnose(config, docker):
    """Return blockers only for an unavailable local Windows Docker target.

    A working engine needs no host remediation. Remote/unknown targets retain
    the existing connection-selection flow, without prescribing local WSL.
    """
    if sys.platform != 'win32':
        return []
    try:
        info = json.loads(docker.run('info', '--format', '{{json .}}'))
        if isinstance(info, dict) and info.get('OSType'):
            return []  # Existing readiness checks handle Windows engines/workers.
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass
    distribution = config.get('wsl_distribution')
    if config.get('wsl_runtime_sid'):
        return ['The runtime account WSL task could not reach Docker. Run elevated setup with the same runtime account to verify its saved password, batch-logon rights, and distribution. Do not install a replacement distribution under the administrator account.']
    context = config.get('docker_context', 'default')
    code, output = probe(['docker', 'context', 'inspect', context])
    endpoint = None
    try:
        if code == 0:
            endpoint = json.loads(output)[0]['Endpoints']['docker']['Host']
    except (ValueError, KeyError, IndexError, TypeError):
        pass
    if not distribution:
        if isinstance(endpoint, str) and endpoint and not endpoint.startswith('npipe:'):
            return []
        if not endpoint and context not in {'default', 'desktop-linux'}:
            return []
    messages = ['RokoRAG uses Linux containers. On Windows, WSL2 provides the Linux environment for Docker.']
    facts = windows_facts()
    if not facts:
        messages.append('Windows/virtualization diagnostics are UNKNOWN. Run systeminfo in PowerShell; '
                        'ask an administrator to verify Windows compatibility and virtualization. ' + DOCKER_HELP)
    elif facts.get('server'):
        return ['For this Windows Server layout, run Native here and use a separate '
                'supported Docker host (for example Ubuntu with Docker Engine). If using an existing WSL '
                'engine, start that engine and retry; this check does not install or replace it. ' + DOCKER_HELP]
    else:
        if facts.get('build', 0) < 19041:
            messages.append('Check Windows support for WSL2. Apply Windows updates, '
                            'restart if requested, then rerun. ' + WSL_HELP)
        if not facts.get('virtualization'):
            messages.append('Hardware virtualization is unavailable. On a physical machine, ask the administrator '
                            'to enable AMD-V/Intel VT-x in firmware, then restart.')
        if facts.get('vm'):
            messages.append('This is a virtual machine. If WSL reports virtualization unavailable, '
                            'on the Hyper-V HOST an administrator must shut down '
                            'this guest and run: Set-VMProcessor -VMName "<guest name>" '
                            '-ExposeVirtualizationExtensions $true. Start the guest again afterward.')
    code, version = probe(['wsl.exe', '--version'])
    match = re.search(r'(\d+)\.(\d+)\.(\d+)', version)
    if code != 0 or not match:
        messages.append('WSL2 is missing or its version could not be determined. In Administrator PowerShell '
                        'run: wsl --install -d Ubuntu-24.04. Restart if requested and complete Ubuntu user setup. ' + WSL_HELP)
    elif tuple(map(int, match.groups())) < (2, 0, 0):
        messages.append('Update WSL for the supported WSL2/systemd setup. Run: wsl --update; restart if requested. ' + WSL_HELP)
    status, _ = probe(['wsl.exe', '--status'])
    if status != 0:
        messages.append('WSL readiness could not be verified. Run wsl --status in PowerShell and complete '
                        'any requested feature setup or restart. ' + WSL_HELP)
    if distribution:
        messages.append(f'Start the saved WSL distribution "{distribution}" and its Docker Engine. '
                        'If this is the wrong target, run: uv run python scripts/deploy.py engine.')
    else:
        messages.append('Install Docker Engine inside the WSL2 Ubuntu distribution, including Buildx and Compose. '
                        'Enable systemd and run sudo systemctl enable --now docker inside Ubuntu. '
                        'The WSL user must be able to run docker info without sudo. '
                        'Select the distribution with: uv run python scripts/deploy.py engine. '
                        'See docs/install/install.md and ' + DOCKER_HELP)
    messages.append('After completing these steps, rerun the same deploy.py install command with the same options. '
                    'Readiness will be checked again. No Windows settings have been changed by these checks.')
    return messages
