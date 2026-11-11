"""Validate Docker's OCI image export without extracting layers to disk."""
import hashlib
import json
import re
import tarfile
import time


def canonical_reference(reference):
    """Normalize Docker Hub's implicit registry and official-image namespace."""
    first = reference.split('/', 1)[0]
    if '/' not in reference:
        return 'docker.io/library/' + reference
    if '.' not in first and ':' not in first and first != 'localhost':
        return 'docker.io/' + reference
    if first == 'docker.io' and '/' not in reference.split('/', 1)[1]:
        return 'docker.io/library/' + reference.split('/', 1)[1]
    return reference


def validate_archive(path, images, *, resolve_identities=False):
    """Validate an export; optionally record its identities during bundle creation.

    A platform-filtered save can replace the local index with a platform manifest.
    Only the builder opts into resolving that change; verification is strict by
    default. Do not change release metadata until the entire archive passes.
    """
    blobs, documents = {}, {}
    identities = []
    checked, reported = 0, time.monotonic()
    with tarfile.open(path, mode='r|*') as archive:
        for member in archive:
            name = member.name.removeprefix('./')
            if not member.isfile():
                continue
            if name == 'index.json':
                if member.size > 4 * 1024 * 1024:
                    raise ValueError('Image archive index is too large.')
                documents[name] = json.load(archive.extractfile(member))
            elif re.fullmatch(r'blobs/sha256/[a-f0-9]{64}', name):
                digest = 'sha256:' + name.rsplit('/', 1)[1]
                if digest in blobs:
                    raise ValueError(f'Duplicate archive blob: {digest}')
                stream = archive.extractfile(member)
                hasher, small = hashlib.sha256(), bytearray()
                while chunk := stream.read(8 * 1024 * 1024):
                    hasher.update(chunk)
                    checked += len(chunk)
                    if time.monotonic() - reported >= 10:
                        print(f'Validating image archive: {checked / 2**30:.1f} GiB read...', flush=True)
                        reported = time.monotonic()
                    if member.size <= 4 * 1024 * 1024:
                        small.extend(chunk)
                blobs[digest] = (member.size, 'sha256:' + hasher.hexdigest())
                if small:
                    try:
                        documents[digest] = json.loads(small)
                    except (ValueError, UnicodeDecodeError):
                        pass

    def blob(descriptor):
        digest = descriptor['digest']
        if digest not in blobs:
            raise ValueError(f'missing blob {digest}')
        size, actual = blobs[digest]
        if actual != digest or size != descriptor['size']:
            raise ValueError(f'corrupt blob {digest} (size or SHA-256 mismatch)')
        return documents.get(digest)

    index = documents.get('index.json', {})
    for service, variants in images.items():
        for choice, item in variants.items():
            if 'imageId' not in item:
                continue
            label = f'{service}/{choice} ({item.get("sourceReference", item["reference"])})'
            try:
                matches = [entry for entry in index.get('manifests', [])
                           if canonical_reference(entry.get('annotations', {}).get('io.containerd.image.name', '')) == canonical_reference(item['reference'])
                           or entry.get('annotations', {}).get('org.opencontainers.image.ref.name') == item['reference']]
                if len(matches) != 1:
                    raise ValueError('missing or ambiguous bundled tag')
                selected = matches[0]
                document = blob(selected)
                seen = set()
                while isinstance(document, dict) and 'manifests' in document:
                    candidates = [entry for entry in document['manifests']
                                  if entry.get('platform', {}).get('os') == 'linux'
                                  and entry.get('platform', {}).get('architecture') == 'amd64']
                    if len(candidates) != 1 or candidates[0]['digest'] in seen:
                        raise ValueError('missing or ambiguous linux/amd64 manifest')
                    seen.add(candidates[0]['digest'])
                    selected = candidates[0]
                    document = blob(selected)
                config = blob(document['config'])
                # Containerd reports the manifest ID; classic image stores report
                # the configuration ID. Both must bind to this exact manifest.
                if not resolve_identities and item['imageId'] not in {selected['digest'], document['config']['digest']}:
                    raise ValueError('release identity does not match exported platform/configuration')
                if config.get('os') != 'linux' or config.get('architecture') != 'amd64':
                    raise ValueError('configuration is not linux/amd64')
                if not isinstance(config.get('config'), dict) or not isinstance(config.get('rootfs', {}).get('diff_ids'), list):
                    raise ValueError('incomplete image configuration/root filesystem')
                if len(config['rootfs']['diff_ids']) != len(document['layers']):
                    raise ValueError('configuration and manifest layer counts differ')
                for layer in document['layers']:
                    blob(layer)
                if resolve_identities and item['imageId'] not in {selected['digest'], document['config']['digest']}:
                    identities.append((item, selected['digest']))
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                raise ValueError(f'Incomplete or invalid image archive for {label}: {error}') from error
    for item, identity in identities:
        item['sourceImageId'] = item['imageId']
        item['imageId'] = identity
