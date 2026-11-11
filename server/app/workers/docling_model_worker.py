"""Prepare requested optional models without Native credentials or Docker access."""
import logging
import time
from app.services.docling_enrichment_settings import DoclingEnrichmentSettings
from shared.docling_models import prepare


def main():
    while True:
        try:
            if any(DoclingEnrichmentSettings().effective().values()):
                prepare('code-formula')
        except Exception:
            logging.exception('Optional model preparation failed; retrying in 30 seconds')
        time.sleep(30)


if __name__ == '__main__':
    main()
