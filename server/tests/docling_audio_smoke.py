"""Run in the audio image, with networking disabled and a synthetic speech WAV."""
from pathlib import Path
from fastapi.testclient import TestClient
from bounded_app import app

with TestClient(app) as client:
    source = Path('/repo/.local/docling-audio-smoke.wav')
    response = client.post('/v1/chunk/hierarchical/file',
        files={'files': ('speech.wav', source.read_bytes(), 'audio/wav')},
        data={'convert_from_formats': 'audio', 'convert_do_ocr': 'false',
              'convert_do_code_enrichment': 'false', 'convert_do_formula_enrichment': 'false',
              'convert_do_picture_classification': 'false', 'convert_do_chart_extraction': 'false'})
    assert response.status_code == 200, response.text[:2000]
    body = response.json()
    assert all(document['status'] == 'success' for document in body['documents']), body
    text = ' '.join(chunk['text'] for chunk in body['chunks']).lower()
    assert 'quick brown fox' in text, body
    print('Offline audio transcription passed', flush=True)
