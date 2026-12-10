"""Adopt verified deployment records into the machine installation directory."""
import argparse
import json
from pathlib import Path
import shutil

from scripts.deployment import docker_operations as ops
from scripts.setup.target_config import configure


def verify_state(docker, state, stack):
    if state.get('state_version') != 1 or state.get('installation', {}).get('stack') != stack:
        raise ValueError('Previous state belongs to another installation or has an unsupported format.')
    info = json.loads(docker.run('info', '--format', '{{json .}}'))
    engine = info.get('ID')
    if not engine or (state.get('engine_id') and state['engine_id'] != engine):
        raise ValueError('Previous state belongs to another Docker engine.')
    if not state.get('secrets') or not state.get('volumes'):
        raise ValueError('Previous state lacks the secret and volume identities needed for verified migration.')
    for key, ref in state['secrets'].items():
        secret = docker.inspect('secret', ref['name'])
        if not secret or secret['Spec'].get('Labels', {}).get('rokorag.fingerprint') != ref['fingerprint']:
            raise ValueError(f'Previous secret reference does not match Docker: {key}.')
        if ref.get('id') and ref['id'] != secret['ID']:
            raise ValueError(f'Previous secret ID does not match Docker: {key}.')
    for name, created in state['volumes'].items():
        volume = docker.inspect('volume', name)
        if not volume or volume.get('CreatedAt') != created:
            raise ValueError(f'Previous data volume does not match Docker: {name}.')
    pairing = state.get('native_pairing', {})
    if pairing.get('secret_id'):
        secret = docker.inspect('secret', pairing['secret_name'])
        if not secret or secret['ID'] != pairing['secret_id']:
            raise ValueError('Previous Native controller identity does not match Docker.')
    return engine


def candidates(source, previous):
    if previous:
        config = Path(previous).resolve()
        # Historical state filenames used the absolute configuration path hash.
        for parent in config.parents:
            folder = parent / '.local/swarm'
            if folder.is_dir():
                exact = folder / (config.stem + '-' + ops.digest(str(config))[:12] + '.state.json')
                if exact.exists():
                    yield exact
                elif config.name == 'development.json':
                    yield from folder.glob('rokorag-development.state.json')
                break
        return
    if source:
        source = Path(source).resolve()
        # Only the extraction directory and its immediate project parent.
        for root in (source, source.parent):
            yield from (root / '.local/swarm').glob('*.state.json')


def migrate(path, context, distribution, source=None, previous_config=None, runtime_sid=None):
    path = Path(path)
    target = path.parent / 'state.json'
    if source and (Path(source) / 'release-manifest.json').is_file():
        from scripts.deployment import image_sources, release_artifacts
        manifest = release_artifacts.read_manifest(source)
        if manifest.get('imageDelivery') == 'registry-v1':
            if (target.exists() or previous_config or any(candidates(source, None))) and not (path.parent / 'image-sources').is_dir():
                raise ValueError('This release requires a fresh installation. The existing installation predates registry delivery.')
            image_sources.receipt(source, path.parent, capture=True)
    if not path.exists():
        old = Path(previous_config) if previous_config else Path(source) / '.local/setup/windows.json' if source and distribution else None
        if old and old.is_file():
            settings = ops.read_settings(old)
            if settings['docker_context'] != context or settings.get('wsl_distribution') != distribution:
                raise ValueError('Previous settings select another Docker target. Use its original setup options.')
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, path)
        else:
            configure(path, context, distribution)
    configure(path, context, distribution)
    if runtime_sid:
        from scripts.setup.runtime_wsl import configure as configure_runtime
        configure_runtime(path, runtime_sid)
    settings = ops.read_settings(path)
    if settings['stack'] != 'rokorag':
        raise ValueError('Setup currently manages the rokorag installation name; another stack requires a separate installation workflow.')
    docker = ops.Docker(settings)
    if target.exists():
        state = json.loads(target.read_text())
        info = json.loads(docker.run('info', '--format', '{{json .}}'))
        if state.get('engine_id') and state['engine_id'] != info.get('ID'):
            raise ValueError('Saved installation selects a different Docker engine. State was not changed.')
        return
    matches = []
    failures = []
    for candidate in dict.fromkeys(candidates(source, previous_config)):
        state = json.loads(candidate.read_text())
        if state.get('installation', {}).get('stack') != settings['stack']:
            continue
        try:
            engine = verify_state(docker, state, settings['stack'])
        except ValueError as error:
            failures.append(str(error))
            continue
        matches.append((candidate, state, engine))
    if len(matches) > 1:
        raise ValueError('Multiple matching deployment records were found. Supply -PreviousConfig for the original installation.')
    if not matches:
        if failures or previous_config:
            raise ValueError('Could not verify previous deployment state. ' + '; '.join(failures))
        return  # Fresh setup will refuse untracked secrets or application data.
    candidate, state, engine = matches[0]
    backup = path.parent / 'migration-backup'
    backup.mkdir(exist_ok=True)
    shutil.copy2(candidate, backup / candidate.name)
    # Preserve interrupted-operation journals alongside their relocated state.
    for companion in candidate.parent.glob(candidate.stem + '.*'):
        suffix = companion.name[len(candidate.stem):]
        if companion.is_file():
            shutil.copy2(companion, target.with_name(target.stem + suffix))
    state['installation'] = {key: settings[key] for key in ('stack', 'docker_context', 'wsl_distribution') if key in settings}
    state['engine_id'] = engine
    ops.write_json(target, state)
    print(f'Verified and migrated installation state from {candidate} to {target}. Original retained.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('context')
    parser.add_argument('distribution', nargs='?', default=None)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--previous-config', type=Path)
    parser.add_argument('--runtime-sid')
    args = parser.parse_args()
    try:
        migrate(args.path, args.context, args.distribution, args.source, args.previous_config, args.runtime_sid)
    except (ValueError, OSError, ops.DeploymentError) as error:
        parser.exit(1, f'Installation state: {error}\n')
