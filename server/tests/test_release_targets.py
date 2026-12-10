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


def invoke(*arguments, env=None, cwd=ROOT):
    """Run the menu from the repository root and capture its user-visible exit status and text."""
    return subprocess.run([PWSH, "-NoProfile", "-File", "./build.ps1", *arguments],
                          cwd=cwd, env=env, capture_output=True, text=True, errors="replace")


@pytest.fixture
def build_tree(tmp_path):
    """Create a private Git checkout of the build entry points so failure tests can retire real outputs."""
    tree = tmp_path / "repo"
    for name in ("build.ps1", "server/build/scripts/build-output.ps1",
                 "server/build/build-windows-installer.ps1", "server/build/build.json",
                 "server/build/windows-release.json", "server/build/windows-installer.example.json"):
        target = tree / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@localhost",
                    "commit", "--allow-empty", "-qm", "fixture"], cwd=tree, check=True)
    return tree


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
def test_missing_signer_explains_development_retry(target, build_tree):
    """GIVEN missing signing credentials WHEN building THEN fail with the prerequisite and exact retry."""
    env = os.environ.copy()
    env.pop("ROKORAG_SIGNTOOL", None)
    directory = build_tree / "server/build/dist" / ("native" if target == "native" else "wslc")
    directory.mkdir(parents=True)
    names = (["rokorag-native-old-win-x64-signed.zip", "rokorag-native-old-win-x64-signed.zip.sha256"]
             if target == "native" else ["RokoRAG-Setup.exe", "RokoRAG-Setup-0.2.81.exe",
                                         "RokoRAG-Setup-0.2.80-unsigned-test.exe", "RokoRAG-images-1.2.3.tar"])
    for name in [*names, "keep.txt"]:
        (directory / name).touch()
    # This example is tracked; prerequisite diagnostics should also work in a clean checkout.
    config = ["-InstallerConfig", "server/build/windows-installer.example.json"] if target == "wslc-win" else []
    result = invoke(target, "-Committed", "-Version", "retry", *config, env=env, cwd=build_tree)
    assert result.returncode != 0
    assert "ROKORAG_SIGNTOOL" in result.stderr
    assert {p.name for p in directory.iterdir()} == {"keep.txt"}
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
    assert "bundleImages" in result.stderr


def test_docker_rebuild_retires_old_archive_before_packaging(build_tree):
    """GIVEN two successful builds WHEN the third fails THEN no earlier TAR or checksum remains."""
    script = r"""
function uv {
    $dest = $args[[array]::IndexOf($args, '--output-directory') + 1]
    $version = $args[[array]::IndexOf($args, '--version') + 1]
    if (Get-ChildItem server/build/dist/docker -Filter '*.tar*') { throw 'stale TAR during build' }
    if ($version -eq 'failed') { throw 'fixture packaging failure' }
    $null = New-Item -ItemType Directory -Path $dest
    $tar = Join-Path $dest "rokorag-docker-$version-linux-amd64.tar"
    Set-Content $tar $version
    Set-Content "$tar.sha256" (Get-FileHash $tar).Hash
}
foreach ($version in 'first','second','failed') {
    try { & ./build.ps1 docker-server -Version $version }
    catch { if ($_.Exception.Message -eq 'fixture packaging failure') { break }; throw }
    $tar = "server/build/dist/docker/rokorag-docker-$version-linux-amd64.tar"
    if ((Get-Content "$tar.sha256") -ne (Get-FileHash $tar).Hash) { throw 'incomplete publication' }
}
exit 0
"""
    result = subprocess.run([PWSH, "-NoProfile", "-Command", script], cwd=build_tree,
                            capture_output=True, text=True, errors="replace")
    assert result.returncode == 0, result.stderr
    assert list((build_tree / "server/build/dist/docker").iterdir()) == []


@pytest.mark.parametrize("caller_stage", [False, True])
def test_installer_packaging_failure_cleans_owned_stage(tmp_path, build_tree, caller_stage):
    """GIVEN a stage with build data WHEN packaging fails THEN only a caller-managed stage survives."""
    temp = tmp_path / "temp"
    temp.mkdir()
    config = build_tree / "server/build/windows-installer.example.json"
    settings = json.loads(config.read_text())
    settings["PythonRuntimeSha256"] = "0" * 64
    config.write_text(json.dumps(settings))
    env = dict(os.environ, TEMP=str(temp), ROKORAG_INSTALLER_VERSION_STORE=str(tmp_path / "versions"))
    script = r"""
function uv {
    $stage = Split-Path $args[[array]::IndexOf($args, '--output-directory') + 1]
    Set-Content (Join-Path $stage 'fixture') 'staged'
    throw 'fixture packaging failure'
}
$options = @{}
if ($env:CALLER_STAGE -eq '1') { $options.StageParent = $env:TEMP }
try { & ./server/build/build-windows-installer.ps1 -ConfigPath ./server/build/windows-installer.example.json @options }
catch { if ($_.Exception.Message -eq 'fixture packaging failure') { exit 0 }; throw }
exit 1
"""
    env["CALLER_STAGE"] = str(int(caller_stage))
    result = subprocess.run([PWSH, "-NoProfile", "-Command", script], cwd=build_tree,
                            env=env, capture_output=True, text=True, errors="replace")
    assert result.returncode == 0, result.stderr
    assert not list(temp.glob("rokorag-windows-bundle-*"))
    assert (temp / "setup/fixture").is_file() == caller_stage


def test_overlapping_build_cannot_retire_an_active_publication(build_tree):
    """GIVEN an active publisher WHEN another build starts THEN the first owns publication and rollback."""
    script = r"""
. ./server/build/scripts/build-output.ps1
$out = Join-Path $PWD 'server/build/dist/native'
$archive = Join-Path $out 'rokorag-native-new-win-x64.zip'
try {
    Invoke-BuildOutput @{ native = $out } {
        Set-Content "$archive.sha256" 'first writer'
        try { Invoke-BuildOutput @{ native = $out } { throw 'second writer entered' } }
        catch [IO.IOException] { }
        if ((Get-Content "$archive.sha256") -ne 'first writer') { throw 'first writer lost its checksum' }
        throw 'failed before publishing ZIP'
    }
} catch { if ($_.Exception.Message -ne 'failed before publishing ZIP') { throw } }
exit 0
"""
    result = subprocess.run([PWSH, "-NoProfile", "-Command", script], cwd=build_tree,
                            capture_output=True, text=True, errors="replace")
    assert result.returncode == 0, result.stderr
    assert list((build_tree / "server/build/dist/native").iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows denies deletion of open executables")
def test_locked_installer_stops_build_before_packaging(build_tree):
    """GIVEN an installer open without delete sharing WHEN rebuilding THEN report its path before packaging."""
    script = r"""
$dir = [IO.Directory]::CreateDirectory((Join-Path $PWD 'server/build/dist/wslc'))
$exe = Join-Path $dir.FullName 'RokoRAG-Setup.exe'
$handle = [IO.File]::Open($exe, 'CreateNew', 'Write', 'Read')
try {
    try { & ./build.ps1 wslc-win -InstallerConfig ./server/build/windows-installer.example.json }
    catch { if ($_.Exception.Message.Contains($exe)) { exit 0 }; throw }
} finally { $handle.Dispose() }
exit 1
"""
    result = subprocess.run([PWSH, "-NoProfile", "-Command", script], cwd=build_tree,
                            capture_output=True, text=True, errors="replace")
    assert result.returncode == 0, result.stderr


def test_wslc_rebuild_without_image_archive(build_tree):
    """GIVEN a bundled installer WHEN its successor needs no TAR THEN only the new installer is available."""
    script = r"""
. ./server/build/scripts/build-output.ps1
$out = Join-Path $PWD 'server/build/dist/wslc'
Invoke-BuildOutput @{ wslc = $out } {
    Set-Content (Join-Path $out 'RokoRAG-images-1.0.0.tar') 'images'
    Set-Content (Join-Path $out 'RokoRAG-Setup-unsigned-test.exe') 'unsigned installer'
}
Invoke-BuildOutput @{ wslc = $out } {
    if (Get-ChildItem $out -Exclude '*.lock') { throw 'previous build still present' }
    Set-Content (Join-Path $out 'RokoRAG-Setup.exe') 'replacement'
}
"""
    result = subprocess.run([PWSH, "-NoProfile", "-Command", script], cwd=build_tree,
                            capture_output=True, text=True, errors="replace")
    assert result.returncode == 0, result.stderr
    folder = build_tree / "server/build/dist/wslc"
    assert [p.name for p in folder.iterdir()] == ["RokoRAG-Setup.exe"]
    assert (folder / "RokoRAG-Setup.exe").read_text().strip() == "replacement"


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
        result = invoke("all", "-Plan", "-InstallerConfig", str(config), env=env)
        assert result.returncode == 0, result.stderr
        assert "RokoRAG-images-" not in result.stdout
        assert "Image publication target" in result.stdout
        assert "registry-backed installer" in result.stdout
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
def test_wslc_packaging_rejects_an_unsigned_native_payload(tmp_path, build_tree):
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
    result = subprocess.run([PWSH, "-NoProfile", "-Command", script], cwd=build_tree, env=env,
                            capture_output=True, text=True, errors="replace")
    assert result.returncode != 0
    assert f"Windows signing or verification failed for {host}" in result.stderr
    assert ".\\build.ps1 wslc-win" in result.stderr and "-no-sign" in result.stderr
