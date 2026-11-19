import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from build.scripts.image_archive import validate_archive


class ImageArchiveTests(unittest.TestCase):
    def test_named_tags_match_docker_hub_aliases(self):
        """
        GIVEN the image archive fixtures used by this case.
        WHEN validate_archive() runs.
        THEN the assertions verify named tags match docker hub aliases.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'images.tar'
            for reference, exported in [('traefik:v3.7.11', 'docker.io/library/traefik:v3.7.11'),
                                        ('docker.io/traefik:v3.7.11', 'docker.io/library/traefik:v3.7.11'),
                                        ('example/console:1.2.3', 'docker.io/example/console:1.2.3'),
                                        ('docker.io/example/console:1.2.3', 'docker.io/example/console:1.2.3'),
                                        ('localhost:5000/console:1.2.3', 'localhost:5000/console:1.2.3')]:
                with self.subTest(reference=reference):
                    images = self.fixture(path, reference=reference, exported=exported)
                    validate_archive(path, images)
                    images['otel-collector']['default']['reference'] = 'other/image:1.2.3'
                    with self.assertRaisesRegex(ValueError, 'missing or ambiguous bundled tag'):
                        validate_archive(path, images)

    def test_builder_resolves_index_identity_then_strict_validation_passes(self):
        """
        GIVEN the image archive fixtures used by this case.
        WHEN self.fixture() runs.
        THEN item['imageId'] equals platform_id and item['sourceImageId'] equals
          index_id.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'images.tar'
            images = self.fixture(path, indexed=False)
            item = images['otel-collector']['default']
            platform_id = item['imageId']
            index_id = 'sha256:' + 'a' * 64
            item['imageId'] = index_id
            with self.assertRaisesRegex(ValueError, 'release identity does not match'):
                validate_archive(path, images)
            validate_archive(path, images, resolve_identities=True)
            self.assertEqual(item['imageId'], platform_id)
            self.assertEqual(item['sourceImageId'], index_id)
            validate_archive(path, images)

    def test_identity_resolution_still_rejects_corruption_without_changing_metadata(self):
        """
        GIVEN the image archive fixtures used by this case.
        WHEN self.fixture() runs.
        THEN identity resolution still rejects corruption without changing metadata.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'images.tar'
            for options in ({'corrupt': True}, {'missing': 'layer'}, {'missing': 'config'},
                            {'platform': 'arm64', 'indexed': False}):
                with self.subTest(options=options):
                    images = self.fixture(path, **options)
                    item = images['otel-collector']['default']
                    item['imageId'] = 'sha256:' + 'a' * 64
                    original = dict(item)
                    with self.assertRaises(ValueError):
                        validate_archive(path, images, resolve_identities=True)
                    self.assertEqual(item, original)

    def fixture(self, path, *, missing=None, corrupt=False, platform='amd64', indexed=True,
                reference=None, exported=None):
        blobs = {}

        def add(value):
            raw = value if isinstance(value, bytes) else json.dumps(value).encode()
            digest = hashlib.sha256(raw).hexdigest()
            blobs[digest] = raw
            return {'digest': 'sha256:' + digest, 'size': len(raw)}

        layer = add(b'layer contents')
        config = add({'os': 'linux', 'architecture': platform, 'config': {},
                      'rootfs': {'diff_ids': [layer['digest']]}})
        manifest = add({'config': config, 'layers': [layer]})
        manifest['platform'] = {'os': 'linux', 'architecture': platform}
        root = add({'manifests': [manifest]}) if indexed else manifest
        ref = reference or 'example/collector:1.2.3'
        root['annotations'] = {'io.containerd.image.name': exported or 'docker.io/' + ref}
        if missing:
            del blobs[{'config': config, 'layer': layer}[missing]['digest'].split(':')[1]]
        if corrupt:
            blobs[layer['digest'].split(':')[1]] = b'wrong contents'
        with tarfile.open(path, 'w') as archive:
            for name, raw in [('index.json', json.dumps({'manifests': [root]}).encode()),
                              *[('blobs/sha256/' + key, value) for key, value in blobs.items()]]:
                member = tarfile.TarInfo(name)
                member.size = len(raw)
                archive.addfile(member, io.BytesIO(raw))
        return {'otel-collector': {'default': {'reference': ref, 'imageId': manifest['digest'],
                                              'sourceReference': 'signoz/collector@' + root['digest']}}}

    def test_complete_and_incomplete_exports(self):
        """
        GIVEN the image archive fixtures used by this case.
        WHEN self.fixture() runs.
        THEN the assertions verify complete and incomplete exports.
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'images.tar'
            for options, error in [({}, None), ({'indexed': False}, None),
                                   ({'missing': 'config'}, 'missing blob'),
                                   ({'missing': 'layer'}, 'missing blob'),
                                   ({'corrupt': True}, 'corrupt blob'),
                                   ({'platform': 'arm64'}, 'linux/amd64'),
                                   ({'platform': 'arm64', 'indexed': False}, 'linux/amd64')]:
                with self.subTest(options=options):
                    images = self.fixture(path, **options)
                    if error:
                        with self.assertRaisesRegex(ValueError, 'otel-collector.*' + error):
                            validate_archive(path, images)
                    else:
                        validate_archive(path, images)
