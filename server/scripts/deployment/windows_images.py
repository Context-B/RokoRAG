"""Select the release images needed by a WSL installation before image import.

write_archive writes a smaller importable tar. estimate_archive reads its headers
and image configs to budget the same selection without creating an import file.
Layers are streamed from the verified release without unpacking files on the host.
"""
import io
import gzip
import hashlib
import json
import tarfile


def _entries(original, references):
    """Map requested runtime tags to Docker manifest records, preserving implicit Hub aliases."""
    required = set(references)
    # Docker exports can spell a local build tag with its implicit Hub namespace.
    # Keep the exact tag from the release plan when writing the filtered archive.
    aliases = {ref: ref for ref in required}
    for ref in required:
        first = ref.split('/', 1)[0]
        if '/' not in ref:
            aliases['docker.io/library/' + ref] = ref
        elif '.' not in first and ':' not in first and first != 'localhost':
            aliases['docker.io/' + ref] = ref
    entries = []
    with original.extractfile('manifest.json') as stream:
        manifest = json.load(stream)
    for entry in manifest:
        tags = [aliases[tag] for tag in entry.get('RepoTags') or [] if tag in aliases]
        if tags:
            entries.append(dict(entry, RepoTags=tags))
    if required != {tag for entry in entries for tag in entry['RepoTags']}:
        raise ValueError('Some selected release images are missing from the Docker save archive.')
    return entries


def estimate_archive(source, references, installed, cached_layers):
    """Return matching config IDs, filtered tar bytes and estimated new layer bytes for Setup."""
    verified = {}
    missing = []
    blobs = set()
    layers = set(cached_layers)
    growth = 0
    with tarfile.open(source, 'r:*') as original:
        for entry in _entries(original, references):
            with original.extractfile(entry['Config']) as stream:
                config = stream.read()
            image_id = 'sha256:' + hashlib.sha256(config).hexdigest()
            tags = []
            for tag in entry['RepoTags']:
                if installed.get(tag) == image_id:
                    verified[tag] = image_id
                else:
                    tags.append(tag)
            if not tags:
                continue
            missing.append(dict(entry, RepoTags=tags))
            blobs.update([entry['Config'], *entry['Layers']])
            for name, diff in zip(entry['Layers'], json.loads(config)['rootfs']['diff_ids'], strict=True):
                if diff in layers:
                    continue
                layers.add(diff)
                with original.extractfile(name) as stream:
                    if stream.read(2) == b'\x1f\x8b':
                        stream.seek(0)
                        with gzip.GzipFile(fileobj=stream) as decoded:
                            growth += decoded.seek(0, io.SEEK_END)
                    else:
                        growth += original.getmember(name).size
        # Match tarfile's per-member block padding, end markers and record padding.
        block = tarfile.BLOCKSIZE
        def padded(size, unit):
            """Round byte lengths up to the tar block or record boundary."""
            return (size + unit - 1) // unit * unit
        size = 3 * block + padded(len(json.dumps(missing).encode()), block)
        for name in blobs:
            member = original.getmember(name)
            size += len(member.tobuf()) + padded(member.size, block)
    return dict(verified=verified, temporary=padded(size, tarfile.RECORDSIZE) if missing else 0, growth=growth)


def write_archive(source, destination, references):
    """Write requested Docker tags with their configs and shared layers exactly once."""
    with tarfile.open(source, 'r:*') as original:
        entries = _entries(original, references)
        blobs = {name for entry in entries for name in [entry['Config'], *entry['Layers']]}
        with tarfile.open(destination, 'w') as target:
            for name in sorted(blobs):
                member = original.getmember(name)
                if not member.isfile() or name.startswith('/') or '..' in name.split('/'):
                    raise ValueError('Invalid layer or configuration in image archive.')
                with original.extractfile(member) as stream:
                    target.addfile(member, stream)
            content = json.dumps(entries).encode()
            header = tarfile.TarInfo('manifest.json')
            header.size = len(content)
            target.addfile(header, io.BytesIO(content))


def main():
    """Read a trusted Setup request from stdin and write its filtered release archive."""
    import sys
    request = json.load(sys.stdin)
    write_archive(request["source"], request["destination"], request["references"])


if __name__ == "__main__":
    main()
