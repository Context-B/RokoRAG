"""Run inside a selected Docling image with --network=none and runtime configs.

Not collected by pytest: requires upstream's installed runtime and baseline models.
"""
import io
import json
import os
from PIL import Image, ImageDraw, ImageFont
from fastapi.testclient import TestClient
from bounded_app import app

page = Image.new('RGB', (1000, 500), 'white')
draw = ImageDraw.Draw(page)
for y in (80, 150, 220, 290):
    draw.text((70, y), 'RokoRAG offline document test. Read this scanned text.',
              font=ImageFont.load_default(size=30), fill='black')
source = io.BytesIO()
page.save(source, format='PDF', resolution=100)
with TestClient(app) as client:
    assert client.get('/health').status_code == 200
    response = client.post('/v1/chunk/hierarchical/file',
        files={'files': ('sample.pdf', source.getvalue(), 'application/pdf')},
        data={'convert_do_ocr': 'true', 'convert_force_ocr': 'true',
              'include_converted_doc': 'true', 'convert_to_formats': 'json',
              'convert_ocr_engine': 'rapidocr', 'convert_ocr_preset': 'rapidocr',
              'convert_ocr_lang': os.environ.get('SMOKE_OCR_LANG', 'en'),
              'convert_do_picture_classification': 'false',
              'convert_do_code_enrichment': os.environ.get('SMOKE_ENRICH', 'false'),
              'convert_do_formula_enrichment': os.environ.get('SMOKE_ENRICH', 'false'),
              'convert_do_chart_extraction': 'false', 'convert_do_picture_description': 'false'})
    assert response.status_code == 200, response.text[:2000]
    body = response.json()
    assert all(document['status'] == 'success' for document in body['documents']), body
    assert 'offline document test' in ' '.join(chunk['text'] for chunk in body['chunks']), body
    print('Offline scanned-PDF conversion and OCR passed', flush=True)
