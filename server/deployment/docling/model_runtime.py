"""Overlay external optional weights without hiding upstream baseline models."""
import json
import os
from pathlib import Path


def configure():
    baseline = Path(os.environ.get('DOCLING_SERVE_ARTIFACTS_PATH', '/opt/app-root/src/.cache/docling/models'))
    cache = Path(os.environ.get('ROKORAG_MODEL_CACHE', '/var/lib/rokorag/models'))
    manifest = json.loads(Path('/opt/rokorag-python/docling-models.json').read_text())['models']
    view = Path('/tmp/rokorag-models')
    view.mkdir(exist_ok=True)
    for path in baseline.iterdir():
        if path.name == 'RapidOcr':
            continue
        link = view / path.name
        if not link.is_symlink():
            link.symlink_to(path, target_is_directory=path.is_dir())
    # Merge the small Latin-language supplement; retain every upstream OCR file.
    for path in (baseline / 'RapidOcr').rglob('*'):
        if not path.is_file():
            continue
        link = view / 'RapidOcr' / path.relative_to(baseline / 'RapidOcr')
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink():
            link.symlink_to(path)
    supplement = manifest['rapidocr-latin']
    for item in supplement['files']:
        link = view / 'RapidOcr' / item['path']
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink():
            link.symlink_to(cache / 'rapidocr-latin' / supplement['revision'] / item['path'])
    model = manifest['code-formula']
    link = view / model['directory']
    if not link.is_symlink():
        link.symlink_to(cache / 'code-formula' / model['revision'], target_is_directory=True)
    os.environ['DOCLING_SERVE_ARTIFACTS_PATH'] = str(view)
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'
    if os.environ.get('ROKORAG_AUDIO_SERVICE') == 'true':
        model = manifest['whisper-tiny']
        weights = cache / 'whisper-tiny' / model['revision']
        if not (weights / 'ready.json').is_file():
            raise RuntimeError('Whisper tiny is not prepared; rerun setup to download and verify it')
        # Whisper uses XDG_CACHE_HOME/whisper; do not permit implicit downloads.
        whisper_view = Path('/tmp/rokorag-audio-cache')
        whisper_view.mkdir(exist_ok=True)
        link = whisper_view / 'whisper'
        if not link.is_symlink():
            link.symlink_to(weights, target_is_directory=True)
        os.environ['XDG_CACHE_HOME'] = str(whisper_view)


configure()
