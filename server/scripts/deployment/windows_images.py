"""Select the release images needed by a WSL installation before image import.

write_archive reads a Docker save archive and writes a smaller importable tar.
Layers are streamed from the verified release without unpacking files on the host.
"""
import io
import json
import tarfile


def write_archive(source, destination, references):
    """Write requested Docker tags with their configs and shared layers exactly once.

    Reject missing references and non-file payloads before handing the archive to
    WSL. The caller owns the temporary output and removes it after import.
    """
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
    blobs = set()
    with tarfile.open(source, 'r:*') as original:
        with original.extractfile('manifest.json') as stream:
            manifest = json.load(stream)
        for entry in manifest:
            tags = [aliases[tag] for tag in entry.get('RepoTags') or [] if tag in aliases]
            if tags:
                entries.append(dict(entry, RepoTags=tags))
                blobs.update([entry['Config'], *entry['Layers']])
        if required != {tag for entry in entries for tag in entry['RepoTags']}:
            raise ValueError('Some selected release images are missing from the Docker save archive.')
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
