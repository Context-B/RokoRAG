"""Exercise Windows Setup's image registry handoff across a simulated restart.

Run with pytest on Windows. PowerShell compiles the bootstrapper selector and
writes a unique HKCU test key, removed after the test. Deployment files live
under tmp_path. No persistent environment settings or registry servers change.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import pytest

from scripts.deployment import image_sources


@pytest.mark.skipif(sys.platform != 'win32' or not shutil.which('pwsh'), reason='Requires Windows and PowerShell 7')
def test_windows_registry_selection_survives_restart(tmp_path, monkeypatch):
    """GIVEN a stale shell WHEN Setup resumes THEN persisted sources supply the pinned image without GHCR."""
    import winreg

    version = 'test-' + uuid.uuid4().hex
    key = 'Software\\Context B\\RokoRAG\\ImageSources\\' + version
    payload = tmp_path / 'payload'
    payload.mkdir()
    (payload / 'release-manifest.json').write_text('{}')
    (tmp_path / 'installer-manifest.json').write_text(json.dumps({'InstallerVersion': version}))
    for name in image_sources.VARIABLES.values():
        monkeypatch.delenv(name, raising=False)

    # Compile the production selector with a fixture for Windows' three scopes.
    # A real user or machine setting would leak into concurrent builds.
    selector = Path(__file__).resolve().parents[1] / 'deployment/windows-bootstrapper/InstallerImageSources.cs'
    fixture = tmp_path / 'Capture.cs'
    fixture.write_text('#nullable enable\n' + selector.read_text(encoding='utf-8') + r'''
public static class CaptureFixture
{
    public static Dictionary<string, string> Run(string path)
    {
        using var key = Registry.CurrentUser.OpenSubKey(path, true)!;
        InstallerImageSources.Capture(key, (name, scope) => (name, scope) switch
        {
            ("ROKORAG_IMAGE_REPOSITORY", EnvironmentVariableTarget.User) => "images.test:5005/rokorag",
            ("ROKORAG_IMAGE_REPOSITORY", EnvironmentVariableTarget.Machine) => "wrong.test/rokorag",
            ("ROKORAG_DOCKERHUB_REGISTRY", EnvironmentVariableTarget.User) => "cache.test:5000",
            ("ROKORAG_QUAY_REGISTRY", EnvironmentVariableTarget.Process) => "shell.test",
            ("ROKORAG_QUAY_REGISTRY", EnvironmentVariableTarget.User) => "wrong.test",
            _ => null
        });
        // Retry from the open wizard after editing the Windows user settings.
        // The old process value must not mask either a correction or removal.
        return InstallerImageSources.ForAttempt(key, (name, scope) => (name, scope) switch
        {
            ("ROKORAG_IMAGE_REPOSITORY", EnvironmentVariableTarget.Process) => "images.test:5005/rokorag",
            ("ROKORAG_IMAGE_REPOSITORY", EnvironmentVariableTarget.User) => "fixed.test/team",
            ("ROKORAG_DOCKERHUB_REGISTRY", EnvironmentVariableTarget.Process) => "cache.test:5000",
            ("ROKORAG_QUAY_REGISTRY", EnvironmentVariableTarget.User) => "wrong.test",
            ("ROKORAG_GHCR_REGISTRY", EnvironmentVariableTarget.Machine) => "mirror.test",
            _ => null
        });
    }
}
''', encoding='utf-8')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
        winreg.SetValueEx(handle, 'ROKORAG_GHCR_REGISTRY', 0, winreg.REG_SZ, 'obsolete.test')
    try:
        retry = subprocess.check_output([
            'pwsh', '-NoProfile', '-Command', "$ErrorActionPreference = 'Stop'; Add-Type -Path ./Capture.cs; "
            f"[RokoRAG.Bootstrap.CaptureFixture]::Run('{key}') | ConvertTo-Json"
        ], cwd=tmp_path)
        selected = image_sources.receipt(payload, tmp_path / 'state', capture=True)
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    assert selected == {'rokorag': 'images.test:5005/rokorag', 'docker.io': 'cache.test:5000',
                        'quay.io': 'shell.test'}
    digest = '@sha256:' + 'a' * 64
    item = dict(reference='ghcr.io/context-b/rokorag-keycloak' + digest, platform='linux/amd64', sourceGroup='rokorag')
    resumed = image_sources.receipt(payload, tmp_path / 'state')
    assert image_sources.resolve(item, resumed) == 'images.test:5005/rokorag/rokorag-keycloak' + digest
    image_sources.refresh_attempt(payload, tmp_path / 'state', json.loads(retry))
    corrected = image_sources.receipt(payload, tmp_path / 'state')
    assert corrected == {'rokorag': 'fixed.test/team', 'quay.io': 'shell.test', 'ghcr.io': 'mirror.test'}
    assert image_sources.resolve(item, corrected) == 'fixed.test/team/rokorag-keycloak' + digest


def test_fresh_install_retry_replaces_empty_sources_until_success(tmp_path, monkeypatch):
    """GIVEN a failed default pull WHEN Retry gets a repository THEN later starts retain the corrected digest URL."""
    for name in image_sources.VARIABLES.values():
        monkeypatch.delenv(name, raising=False)
    payload = tmp_path / 'payload'
    payload.mkdir()
    (payload / 'release-manifest.json').write_text('{}')
    server = Path(__file__).resolve().parents[1]
    profile = json.loads((server / 'deployment/swarm/development.json').read_text(encoding='utf-8'))
    # Use the same generated HTTPS profile shape the wizard passes to the deployment helper.
    profile.update(version=2, runtime='wsl-containers', stack='rokorag', insecure_local_development=False,
                   ingress=dict(version=1, mode='generated', hostname='eval.example.test', revision='a' * 32))
    profile_path = tmp_path / 'deployment.json'
    profile_path.write_text(json.dumps(profile), encoding='utf-8')
    state = tmp_path / profile['stack']
    assert image_sources.receipt(payload, state, capture=True) == {}
    variables = dict.fromkeys(image_sources.VARIABLES.values(), '')
    variables['ROKORAG_IMAGE_REPOSITORY'] = 'images.test:5005/rokorag'
    variables['ROKORAG_DOCKERHUB_REGISTRY'] = 'cache.test:5000'
    subprocess.run([sys.executable, '-m', 'scripts.deployment.windows_plan', 'refresh-image-sources',
                    profile_path, payload, tmp_path], cwd=server, input=json.dumps(variables), text=True, check=True)
    expected = {'rokorag': 'images.test:5005/rokorag', 'docker.io': 'cache.test:5000'}
    # A bad edit cannot leave an unreadable selection or silently switch to production.
    variables['ROKORAG_IMAGE_REPOSITORY'] = 'https://invalid.test'
    with pytest.raises(ValueError, match='ROKORAG_IMAGE_REPOSITORY'):
        image_sources.refresh_attempt(payload, state, variables)
    monkeypatch.setenv('ROKORAG_IMAGE_REPOSITORY', 'other.test/team')
    saved = image_sources.receipt(payload, state, capture=True)
    assert saved == expected
    digest = '@sha256:' + 'b' * 64
    item = dict(reference='ghcr.io/context-b/rokorag-keycloak' + digest, platform='linux/amd64', sourceGroup='rokorag')
    assert image_sources.resolve(item, saved) == 'images.test:5005/rokorag/rokorag-keycloak' + digest
