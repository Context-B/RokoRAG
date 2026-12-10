"""Describe exact resources selected by the rendered stack, before acquisition."""
from pathlib import Path
from shared.docling_models import specification, status
from scripts.deployment.release_artifacts import is_release, read_manifest, bundled_references


def resolve(root, docker, config, stack):
    manifest = read_manifest(root) if is_release(root) else {}
    bundled = bundled_references(manifest)
    artifacts = {item['reference']: item for variants in manifest.get('images', {}).values()
                 for item in variants.values()}
    if manifest.get('imageDelivery') == 'registry-v1':
        from scripts.deployment import image_sources
        from scripts.deployment.installation_paths import installation_directory
        sources = image_sources.receipt(root, installation_directory(config['stack']))
        artifacts = {image_sources.resolve(item, sources): item for item in artifacts.values()}
    grouped = {}
    for name, service in stack['services'].items():
        grouped.setdefault(service['image'], []).append(name)
    images = []
    for reference, services in sorted(grouped.items()):
        local = docker.inspect('image', reference) if docker else None
        artifact = artifacts.get(reference, {})
        cached = bool(local)
        images.append({'services': services, 'reference': reference,
            'source': 'bundle' if reference in bundled else 'registry or source build',
            'action': 'reuse' if cached else 'acquire',
            'installed_bytes': (local or {}).get('Size') or artifact.get('sizeBytes')})
    models = []
    required = [('rapidocr-latin', 'Latin OCR language support')]
    if config['settings'].get('DOCLING_AUDIO_ENABLED') == 'true':
        required.append(('whisper-tiny', 'audio transcription'))
    for model, purpose in required:
        spec = specification(model)
        state = status(model)
        models.append({'id': model, 'purpose': purpose,
            'revision': spec['revision'], 'bytes': state['total_bytes'],
            'action': 'reuse' if state['state'] == 'ready' else 'download',
            'sources': [item['url'] for item in spec['files']]})
    archive = manifest.get('imageArchive')
    bundle = None
    if archive:
        path = Path(root) / archive['path']
        bundle = {'path': archive['path'], 'bytes': path.stat().st_size,
                  'load_required': any(i['source'] == 'bundle' and i['action'] != 'reuse' for i in images),
                  'includes_unselected_images': True}
    return {'images': images, 'models': models, 'archive': bundle}


def describe(plan):
    print('\nResources selected for this installation:', flush=True)
    for item in plan['images']:
        size = f"{item['installed_bytes']/1024**3:.2f} GiB installed" if item['installed_bytes'] else 'size unknown'
        print(f"  {', '.join(item['services'])}: {item['action']} - {size}\n    {item['reference']} ({item['source']})", flush=True)
    for item in plan['models']:
        print(f"  {item['purpose']}: {item['action']} {item['bytes']/1024**2:.1f} MiB - {item['revision']}", flush=True)
    archive = plan['archive']
    if archive:
        print(f"Image archive: {archive['bytes']/1024**3:.2f} GiB. " +
              ('Import loads the complete archive, including unselected CPU/GPU/audio images.' if archive['load_required'] else 'Selected images are cached; archive import will be skipped.'), flush=True)
    needed = sum(i['installed_bytes'] or 0 for i in plan['images'] if i['action'] != 'reuse')
    print(f'Known uncached image storage: {needed/1024**3:.2f} GiB. Download and extraction staging require additional space. Unknown image sizes are excluded; this is not a complete minimum.', flush=True)
    print('Optional code/formula model: 611 MiB, downloaded only when enabled in the Console. Model cache: /var/lib/rokorag/models (preserved across upgrades and resets).', flush=True)
