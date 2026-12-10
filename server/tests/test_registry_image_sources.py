"""Verify registry delivery before release packaging and on simulated installer resume.

Pytest uses temporary manifests and state directories. All environment changes are
scoped to individual tests and no registry access is required.
"""
import json

import pytest

from scripts.deployment import image_sources as sources


def test_defaults_and_independent_overrides(monkeypatch):
    """GIVEN four distinct image origins WHEN remapped THEN paths and release digests survive."""
    digest = '@sha256:' + 'e' * 64
    for group, variable in sources.VARIABLES.items():
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv('ROKORAG_IMAGE_REPOSITORY', 'local.test:5001/dev/rokorag')
    monkeypatch.setenv('ROKORAG_DOCKERHUB_REGISTRY', 'hub.test')
    for group, reference, expected in [
        ('rokorag', 'ghcr.io/context-b/rokorag-api', 'local.test:5001/dev/rokorag/rokorag-api'),
        ('docker.io', 'docker.io/library/rabbitmq', 'hub.test/library/rabbitmq'),
        ('quay.io', 'quay.io/keycloak/keycloak', 'quay.io/keycloak/keycloak'),
        ('ghcr.io', 'ghcr.io/docling-project/docling-serve', 'ghcr.io/docling-project/docling-serve'),
    ]:
        entry = dict(reference=reference + digest, sourceGroup=group, platform='linux/amd64')
        assert sources.resolve(entry, sources.overrides()) == expected + digest
    assert sources.upstream('rabbitmq:4', sources.overrides()) == 'hub.test/library/rabbitmq:4'


def test_resume_keeps_first_selection_and_new_release_resolves_again(tmp_path, monkeypatch):
    """GIVEN an interrupted release WHEN its shell changes THEN only the next release selects new sources."""
    manifest = tmp_path / 'release-manifest.json'
    manifest.write_text(json.dumps({'version': 'first'}))
    state = tmp_path / 'state'
    monkeypatch.setenv('ROKORAG_DOCKERHUB_REGISTRY', 'first.test')
    first = sources.receipt(tmp_path, state, capture=True)
    monkeypatch.setenv('ROKORAG_DOCKERHUB_REGISTRY', 'second.test')
    assert sources.receipt(tmp_path, state, capture=True) == first
    manifest.write_text(json.dumps({'version': 'second'}))
    assert sources.receipt(tmp_path, state)['docker.io'] == 'second.test'


@pytest.mark.parametrize('value', ['https://cache.test', 'cache.test/team', 'cache.test:99999', 'user@cache.test'])
def test_invalid_registry_fails_before_a_pull(value, monkeypatch):
    """GIVEN an invalid cache override WHEN resolving sources THEN setup identifies the offending variable."""
    monkeypatch.setenv('ROKORAG_DOCKERHUB_REGISTRY', value)
    with pytest.raises(ValueError, match='ROKORAG_DOCKERHUB_REGISTRY'):
        sources.overrides()


def test_cached_tag_cannot_substitute_for_the_release_digest():
    """GIVEN a cached tag WHEN its manifest differs THEN acquire the release digest before reusing it."""
    from scripts.deployment.release_artifacts import verify_registry_image

    digest = 'sha256:' + 'a' * 64
    ref = 'cache.test/team/image@' + digest

    class Engine:
        """Represent the local platform and registry binding before and after a pull."""

        def __init__(self):
            self.bound = 'cache.test/team/image@sha256:' + 'b' * 64
            self.pulls = []

        def inspect(self, kind, name):
            """Return the cached image metadata for this simulated engine."""
            return {'Os': 'linux', 'Architecture': 'amd64', 'RepoDigests': [self.bound]}

        def run(self, *args, **options):
            """A digest pull binds the requested reference to locally verified content."""
            self.pulls.append(args)
            self.bound = args[-1]

    engine = Engine()
    verify_registry_image(engine, ref)
    verify_registry_image(engine, ref)
    assert engine.bound == ref
    assert engine.pulls == [('pull', '--platform', 'linux/amd64', ref)]


def test_platform_mismatch_is_rejected_even_on_a_digest_hit():
    """GIVEN a cached ARM image WHEN installing the AMD64 release THEN deployment fails."""
    from unittest.mock import Mock
    from scripts.deployment.release_artifacts import verify_registry_image
    ref = 'hub.test/library/image@sha256:' + 'b' * 64
    engine = Mock()
    engine.inspect.return_value = {'Os': 'linux', 'Architecture': 'arm64', 'RepoDigests': [ref]}
    with pytest.raises(ValueError, match='Expected linux/amd64'):
        verify_registry_image(engine, ref)
