"""Reviewed upstream runtime identities, independent of optional model weights."""
GPU = 'ghcr.io/docling-project/docling-serve@sha256:a8a3f8bb7b4da118fd5921519819080defc4e742e4626c5f39b1628ff31f3348'
CPU = 'ghcr.io/docling-project/docling-serve-cpu@sha256:7e07522e0240c1db3ff5b837ffa969c2ecd5a71664c0e0369f5a69fc169e30ba'


def image(settings, variant=None):
    gpu = variant == 'gpu' if variant else bool(settings.get('DOCLING_GPU_UUID'))
    return settings.get('DOCLING_IMAGE' if gpu else 'DOCLING_CPU_IMAGE') or (GPU if gpu else CPU)
