"""Create setup settings once; reject silently changing their Docker target."""
import json
import sys
from pathlib import Path


def configure(path, context, distribution=None):
    path = Path(path)
    if path.exists():
        settings = json.loads(path.read_text(encoding='utf-8-sig'))
        if (settings.get('docker_context') != context
                or settings.get('wsl_distribution') != distribution):
            raise ValueError(f'{path} targets another Docker engine. Use its original setup options.')
        return
    root = Path(__file__).resolve().parents[2]
    settings = json.loads((root / 'deployment/swarm/development.json').read_text())
    settings['docker_context'] = context
    if distribution:
        settings['wsl_distribution'] = distribution
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as output:
        json.dump(settings, output, indent=2)


if __name__ == '__main__':
    configure(*sys.argv[1:])
