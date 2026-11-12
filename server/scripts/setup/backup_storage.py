"""Setup owns storage paths; Console owns backup enablement and policy."""
import json
from pathlib import Path
import sys

from scripts.deployment import export_storage as storage


def prepare(settings, *, unattended=False, prompt=input):
    path = Path(settings)
    document = json.loads(path.read_text(encoding='utf-8-sig'))
    selected = storage.paths(document)
    interactive = not unattended and (sys.stdin.isatty() or prompt is not input)
    if interactive:
        print('Backup storage paths (backups are enabled separately in the Console).')
        print('Staging must be local. Exports may use an existing CIFS/NFS mount.')
        change = 'backup_storage' not in document or prompt('Change saved backup paths? [y/N]: ').strip().lower() == 'y'
        if change:
            while True:
                candidate = {key: prompt(f'{label} [{selected[key]}]: ').strip() or selected[key]
                    for key, label in [('staging_path', 'Local staging directory'), ('export_path', 'Export directory')]}
                try:
                    selected = storage.validate_paths(candidate)
                    break
                except ValueError as error:
                    print(str(error))
    if document.get('backup_storage') != selected:
        from scripts.deployment.docker_operations import write_json
        document['backup_storage'] = selected
        write_json(path, document)
