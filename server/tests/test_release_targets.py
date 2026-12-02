"""Exercise the developer-facing build menu before compilation or publication.

Pytest invokes the real PowerShell entry point for previews and prerequisite
failures. These checks need Git and PowerShell but never contact a registry.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[2]
PWSH = shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not PWSH, reason="Build menu requires PowerShell 7")


def invoke(*arguments, env=None):
    """Run the menu from the repository root and capture its user-visible exit status and text."""
    return subprocess.run([PWSH, "-NoProfile", "-File", "./build.ps1", *arguments],
                          cwd=ROOT, env=env, capture_output=True, text=True, errors="replace")


@pytest.mark.parametrize(("target", "outputs"), [
    ("native", {"native"}), ("docker-win", {"docker", "native"}),
    ("docker-server", {"docker"}), ("wslc-win", {"wslc"}), ("all", {"docker", "native", "wslc"})])
def test_plan_lists_only_requested_deliverables(target, outputs):
    """GIVEN a release target WHEN previewed THEN the output directories identify exactly what ships."""
    result = invoke(target, "-Plan", "-Version", "preview")
    assert result.returncode == 0, result.stderr
    paths = result.stdout.replace("\\", "/")
    assert {name for name in ("native", "docker", "wslc") if f"/dist/{name}/" in paths} == outputs


@pytest.mark.parametrize("target", ["wslc-win", "native"])
def test_missing_signer_explains_development_retry(target):
    """GIVEN missing signing credentials WHEN building THEN fail with the prerequisite and exact retry."""
    env = os.environ.copy()
    env.pop("ROKORAG_SIGNTOOL", None)
    # This example is tracked; prerequisite diagnostics should also work in a clean checkout.
    config = ["-InstallerConfig", "server/build/windows-installer.example.json"] if target == "wslc-win" else []
    result = invoke(target, "-Committed", "-Version", "retry", *config, env=env)
    assert result.returncode != 0
    assert "ROKORAG_SIGNTOOL" in result.stderr
    # PowerShell may wrap an exception in terminal formatting.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.stderr).replace("|", "")
    retry = f".\\build.ps1 {target} -Committed -Version 'retry'"
    if config:
        retry += f" -InstallerConfig '{config[1]}'"
    assert retry + " -no-sign" in " ".join(plain.split())


def test_docker_policy_cannot_silently_change_wslc():
    """GIVEN a WSLC-only target WHEN a Docker policy is requested THEN reject it even in preview."""
    result = invoke("wslc-win", "-bundleImages", "-Plan")
    assert result.returncode != 0
    assert "Docker TAR" in result.stderr


def test_preview_does_not_reserve_installer_version(tmp_path):
    """GIVEN an unused version store WHEN previewing twice THEN both predict the same untouched version."""
    env = dict(os.environ, ROKORAG_INSTALLER_VERSION_STORE=str(tmp_path / "reservations"))
    # Use a distinct MSI version line so local developer builds do not advance the preview.
    settings = json.loads((ROOT / "server/build/windows-installer.example.json").read_text())
    settings["Version"] = "250.250.1"
    settings["ReleaseBuildConfig"] = str(ROOT / "server/build/windows-release.json")
    config = tmp_path / "installer.json"
    config.write_text(json.dumps(settings))
    for _ in range(2):
        result = invoke("all", "-bundleImages", "-Plan", "-InstallerConfig", str(config), env=env)
        assert result.returncode == 0, result.stderr
        assert "RokoRAG-images-250.250.1.tar" in result.stdout
        assert "Bundle all runtime images" in result.stdout
        assert "No WSLC registry pushes" in result.stdout
    assert not (tmp_path / "reservations").exists()


def test_help_and_how_can_i_agree_on_targets():
    """GIVEN a developer starting at the task index WHEN opening help THEN every documented target exists."""
    result = invoke()
    index = (ROOT / "docs/how-can-i.md").read_text(encoding="utf-8")
    manual = (ROOT / "docs/develop/developer-manual.md").read_text(encoding="utf-8")
    assert result.returncode == 0
    assert "develop/developer-manual.md#build-a-release" in index
    assert "### Build a release" in manual
    for target in ("docker-win", "wslc-win", "native", "docker-server", "all"):
        assert re.search(rf"^{target}\s+", result.stdout, re.MULTILINE)
        assert f".\\build.ps1 {target}`" in index
    assert "WSLC server only" in index


@pytest.mark.skipif(os.name != "nt", reason="Authenticode verification requires Windows")
def test_wslc_packaging_rejects_an_unsigned_native_payload(tmp_path):
    """GIVEN a purportedly signed ZIP WHEN Setup checks its actual EXE THEN report the artifact and retry."""
    label = "verify-signature"
    host = "native/win-x64/RokoRAG.Agent.Host.exe"
    content = b"unsigned fixture"
    checksum = hashlib.sha256(content).hexdigest()
    manifest = dict(schemaVersion=1, version=label, sources={"native": "fixture"},
                    compatibility={"nativeRelease": "2.0.0", "deploymentProtocol": 3})
    with zipfile.ZipFile(tmp_path / "native.zip", "w") as archive:
        archive.writestr(host, content)
        archive.writestr("release-manifest.json", json.dumps(dict(
            manifest, artifact="native", native={"executable": host}, files={host: checksum})))
    with tarfile.open(tmp_path / "server.tar", "w") as archive:
        docker = dict(manifest, artifact="docker", platform="linux/amd64", files={"setup.sh": checksum})
        for name, data in [("setup.sh", content), ("release-manifest.json", json.dumps(docker).encode())]:
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    config = tmp_path / "installer.json"
    config.write_text(json.dumps(dict(Version="250.250.1", Wix="fixture", PythonRuntimeZip="fixture",
                                      PythonRuntimeSha256=checksum)))
    env = dict(os.environ, FIXTURES=str(tmp_path), ROKORAG_INSTALLER_VERSION_STORE=str(tmp_path / "versions"))
    for name in ("ROKORAG_SIGNTOOL", "ROKORAG_ARTIFACT_SIGNING_DLIB", "ROKORAG_ARTIFACT_SIGNING_METADATA"):
        env[name] = str(config)
    # Substitute tiny build outputs. The actual root CLI and Windows packager
    # must detect the invalid signature even when the signing stage returned success.
    script = r"""
function uv {
    if ($args -contains '--zip-path') {
        $zip = $args[-1]
        Copy-Item $zip ($zip -replace '\.zip$', '-signed.zip')
    } else {
        $out = $args[[array]::IndexOf($args, '--output-directory') + 1]
        New-Item -ItemType Directory -Path $out | Out-Null
        Copy-Item "$env:FIXTURES/native.zip" "$out/rokorag-native-verify-signature-win-x64.zip"
        Copy-Item "$env:FIXTURES/server.tar" "$out/rokorag-docker-verify-signature-linux-amd64.tar"
    }
}
try { & ./build.ps1 wslc-win -Version verify-signature -InstallerConfig "$env:FIXTURES/installer.json" }
catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
"""
    result = subprocess.run([PWSH, "-NoProfile", "-Command", script], cwd=ROOT, env=env,
                            capture_output=True, text=True, errors="replace")
    assert result.returncode != 0
    assert f"Windows signing or verification failed for {host}" in result.stderr
    assert ".\\build.ps1 wslc-win" in result.stderr and "-no-sign" in result.stderr
