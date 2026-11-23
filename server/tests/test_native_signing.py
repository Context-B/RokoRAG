"""Exercise standalone Native release signing without contacting Azure.

Pytest runs the test functions against temporary archives and a simulated
SignTool. The fixture writes files only under pytest's temporary directory.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'build/scripts'))
from build_release import clear_release_archives, file_checksum, package
import sign_native


HOST = 'native/win-x64/RokoRAG.Agent.Host.exe'
SIGNED_FILES = (HOST, 'native/win-x64/RokoRAG.Agent.Host.dll', 'setup.ps1', 'scripts/launch.PS1')
VENDOR_DLL = 'native/win-x64/Vendor.dll'
SIGNATURE = b'\nfixture signature'


@pytest.fixture
def built_release(tmp_path, monkeypatch):
    """Return an unsigned ZIP and install an in-process SignTool substitute."""
    payload = tmp_path / 'payload'
    for name in (*SIGNED_FILES, VENDOR_DLL, '.release-bundle'):
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    manifest = {'schemaVersion': 1, 'artifact': 'native', 'version': 'v1',
                'native': {'runtime': 'win-x64', 'executable': HOST, 'selfContained': False}}
    archive = package(payload, tmp_path / 'dist with spaces', 'v1', manifest)

    def signtool(command):
        """Append a fixture signature and verify it when called with /tw."""
        path = command[-1]
        if command[1] == 'sign':
            assert '/tr' in command
            path.write_bytes(path.read_bytes() + SIGNATURE)
        else:
            assert command[1] == 'verify'
            assert '/tw' in command
            assert path.read_bytes().endswith(SIGNATURE)

    monkeypatch.setattr(sign_native, '_signing_paths', lambda: ('fixture-signtool', 'dlib', 'metadata'))
    monkeypatch.setattr(sign_native, 'run', signtool)
    return archive


def test_writes_signed_zip_and_checksum_beside_original(built_release):
    """GIVEN a built ZIP and its checksum.
    WHEN the standalone signer signs it.
    THEN the sibling artifacts validate and the original pair is unchanged.
    """
    original_checksum = built_release.with_suffix('.zip.sha256')
    originals = (built_release.read_bytes(), original_checksum.read_bytes())
    signed = sign_native.sign_native_archive(built_release)
    assert signed == built_release.with_name('rokorag-native-v1-win-x64-signed.zip')
    assert signed.with_suffix('.zip.sha256').read_text().split() == [file_checksum(signed), signed.name]
    with zipfile.ZipFile(signed) as archive:
        manifest = json.loads(archive.read('release-manifest.json'))
        assert manifest['version'] == 'v1'
        for name in (*SIGNED_FILES, VENDOR_DLL, '.release-bundle'):
            expected = name.encode() + (SIGNATURE if name in SIGNED_FILES else b'')
            assert archive.read(name) == expected
            assert manifest['files'][name] == hashlib.sha256(expected).hexdigest()
    assert (built_release.read_bytes(), original_checksum.read_bytes()) == originals


@pytest.mark.parametrize('operation', ['sign', 'verify'])
def test_failed_signing_leaves_original_available_for_retry(built_release, monkeypatch, operation):
    """GIVEN an existing unsigned release and a SignTool failure.
    WHEN signing or verification fails.
    THEN no signed output is exposed and a retry succeeds with the same input.
    """
    def fail(command):
        """Fail one SignTool operation after allowing preceding operations."""
        if command[1] == operation:
            raise subprocess.CalledProcessError(1, command)
        return signtool(command)

    originals = {path.name: path.read_bytes() for path in built_release.parent.iterdir()}
    signtool = sign_native.run
    with monkeypatch.context() as context:
        context.setattr(sign_native, 'run', fail)
        with pytest.raises(subprocess.CalledProcessError):
            sign_native.sign_native_archive(built_release)
    assert {path.name: path.read_bytes() for path in built_release.parent.iterdir()} == originals
    assert sign_native.sign_native_archive(built_release).is_file()


@pytest.mark.parametrize('extension', ['.zip', '.zip.sha256'])
def test_existing_signed_artifacts_are_preserved(built_release, extension):
    """GIVEN a signed output name already exists.
    WHEN signing is requested for the original ZIP.
    THEN the existing file survives and no second artifact is created.
    """
    existing = built_release.with_name(built_release.stem + '-signed' + extension)
    existing.write_bytes(b'previous output')
    before = set(built_release.parent.iterdir())
    with pytest.raises(FileExistsError):
        sign_native.sign_native_archive(built_release)
    assert set(built_release.parent.iterdir()) == before
    assert existing.read_bytes() == b'previous output'


def test_zip_publish_collision_rolls_back_new_sidecar(built_release, monkeypatch):
    """GIVEN another process claims the signed ZIP name during publication.
    WHEN the signer tries to publish its ZIP after publishing the checksum.
    THEN the competing ZIP survives and the signer removes its checksum.
    """
    publish_new = sign_native._publish_new

    def claim_zip(staged, target):
        """Simulate a competing writer immediately before the ZIP move."""
        if target.suffix == '.zip':
            target.write_bytes(b'competing output')
        publish_new(staged, target)

    monkeypatch.setattr(sign_native, '_publish_new', claim_zip)
    with pytest.raises(FileExistsError):
        sign_native.sign_native_archive(built_release)
    target = built_release.with_name(built_release.stem + '-signed.zip')
    assert target.read_bytes() == b'competing output'
    assert not target.with_suffix('.zip.sha256').exists()


@pytest.mark.parametrize('problem', ['checksum', 'manifest', 'unsafe-path', 'invalid-zip'])
def test_bad_zip_is_rejected_before_signing(built_release, monkeypatch, problem):
    """GIVEN a malformed, unsafe, or altered Native ZIP.
    WHEN the signer receives it.
    THEN it rejects the input before requesting a signing tool or exposing outputs.
    """
    lookup = Mock(side_effect=AssertionError('invalid input must never reach SignTool'))
    monkeypatch.setattr(sign_native, '_signing_paths', lookup)
    sidecar = built_release.with_suffix('.zip.sha256')
    if problem == 'checksum':
        sidecar.write_text('bad digest')
    else:
        sidecar.unlink()
        if problem == 'invalid-zip':
            built_release.write_bytes(b'invalid zip')
        else:
            with zipfile.ZipFile(built_release, 'a') as archive:
                archive.writestr('../outside.ps1' if problem == 'unsafe-path' else 'unlisted.ps1', b'file')
    with pytest.raises((ValueError, zipfile.BadZipFile)):
        sign_native.sign_native_archive(built_release)
    assert not list(built_release.parent.glob('*-signed.*'))


@pytest.mark.parametrize('native_only', [True, False])
def test_build_cleanup_preserves_the_signed_pair(built_release, native_only):
    """GIVEN signed and unsigned artifacts in the build output directory.
    WHEN a new build clears prior generated archives.
    THEN both signed artifacts are preserved and the prior unsigned ZIP is removed.
    """
    signed = sign_native.sign_native_archive(built_release)
    checksum = signed.with_suffix('.zip.sha256')
    originals = (signed.read_bytes(), checksum.read_bytes())
    clear_release_archives(built_release.parent, native_only=native_only)
    assert set(built_release.parent.iterdir()) == {signed, checksum}
    assert (signed.read_bytes(), checksum.read_bytes()) == originals
