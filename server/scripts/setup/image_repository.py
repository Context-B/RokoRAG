"""Persist an explicit release image source without modifying bundle contents."""
import argparse
import json
from pathlib import Path

from scripts.deployment.release_artifacts import is_release, validate_repository_prefix


def configure(path, prefix, root):
    prefix = validate_repository_prefix(prefix)
    if not is_release(root):
        raise ValueError('The image repository override requires a release bundle.')
    path = Path(path)
    settings = json.loads(path.read_text(encoding='utf-8-sig'))
    settings['image_repository_prefix'] = prefix
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(settings, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)
    print(f'Installation image repository: {prefix}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('prefix')
    args = parser.parse_args()
    try:
        configure(args.config, args.prefix, Path.cwd())
    except (ValueError, OSError) as error:
        parser.exit(1, f'{error}\n')
