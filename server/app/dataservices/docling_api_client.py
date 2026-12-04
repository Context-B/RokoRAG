"""Send files to the Docling service selected by format and stream extracted chunks.

DoclingApiClient reads pipeline settings, performs HTTP requests, and spools
responses to temporary storage while producing chunks for indexing workers.
"""
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import http.client
import json
import mimetypes
import uuid
import os
import tempfile
import threading
import random

import ijson
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError

from app.core.config import settings
from shared.docling_audio import AUDIO_EXTENSIONS, audio_enabled
from app.services.docling_ocr_settings import DoclingOcrSettings
from app.services.docling_enrichment_settings import DoclingEnrichmentSettings, OPTIONS
from app.services.docling_timeout_settings import DoclingTimeoutSettings


@dataclass(slots=True)
class DoclingApiResponse:
    status: int
    body: str
    parsed: object | None
    unsupported: bool = False


class ParserBusy(Exception):
    """The admission gate has not started processing this input."""


class NoExtractableText(ValueError):
    """Conversion completed, but produced no text to index."""


class DoclingApiClient:
    @staticmethod
    def _service_url(source_format):
        if source_format == 'audio':
            if not audio_enabled():
                raise ValueError('Audio transcription is disabled. Enable transcription in Pipeline config when audio support is installed.')
            return os.environ.get('ROKORAG_AUDIO_URL', 'http://docling-audio:5001')
        return settings.docling_url

    @staticmethod
    def _require_models(choices):
        if any(choices.values()):
            from shared.docling_models import status
            state = status('code-formula')['state']
            if state != 'ready':
                raise ParserBusy('Code/formula model is ' + state)

    def iter_chunks(self, canonical_path: str, *, stop=None, check=lambda: None, progress=lambda _: None,
                    ocr_context: dict | None = None):
        """Spool one response, then read bounded text fields; never load its JSON tree."""
        path = Path(canonical_path)
        source_format = self._resolve_from_format(path)
        if source_format is None:
            raise ValueError('Unsupported Docling format')
        do_ocr = DoclingOcrSettings().effective()
        enrichments = DoclingEnrichmentSettings().effective()
        service_url = self._service_url(source_format)
        if source_format == 'audio':
            enrichments = dict.fromkeys(OPTIONS, False)
        if ocr_context is not None:
            ocr_context['ocr_requested'] = do_ocr
        fields = self._build_multipart_fields(source_format, do_ocr=do_ocr, enrichments=enrichments)
        with tempfile.TemporaryFile() as artifact:
            stop = stop or threading.Event()
            while True:
                check()
                progress({'stage': 'Parsing'})
                try:
                    self._require_models(enrichments)
                    status, _ = self._post_multipart(
                        service_url.rstrip('/') + '/v1/chunk/hierarchical/file', path, fields, artifact)
                except ParserBusy as error:
                    progress({'stage': str(error) or 'Waiting for parser'})
                    stop.wait(random.uniform(1, 3))
                    check()
                    if stop.is_set():
                        raise InterruptedError('Parser wait stopped')
                    continue
                if status != 200:
                    raise HTTPError(settings.docling_url, status, 'Docling conversion failed', {}, None)
                artifact.seek(0)
                partial = False
                for document_status in ijson.items(artifact, 'documents.item.status'):
                    if document_status == 'partial_success':
                        partial = True
                    elif document_status != 'success':
                        raise ValueError(f'Docling conversion status: {document_status}')
                artifact.seek(0)
                found = False
                for text in ijson.items(artifact, 'chunks.item.text'):
                    if not text.strip():
                        continue
                    found = True
                    for offset in range(0, len(text), 8192):
                        yield text[offset:offset + 8192]
                if enrichments['code'] or enrichments['formula']:
                    artifact.seek(0)
                    for item in ijson.items(artifact, 'documents.item.content.json_content.texts.item'):
                        for text in self._text_enrichment_text(item, enrichments):
                            found = True
                            for offset in range(0, len(text), 8192):
                                yield text[offset:offset + 8192]
                # Let the runner save useful chunks before marking the generation incomplete.
                if partial:
                    raise ValueError('Docling conversion status: partial_success (conversion incomplete)')
                if found:
                    return
                if source_format == 'pdf' and settings.docling_empty_pdf_ocr_fallback and fields['convert_do_ocr'] and not fields['convert_force_ocr']:
                    fields['convert_force_ocr'] = True
                    artifact.seek(0)
                    artifact.truncate()
                    continue
                raise NoExtractableText('Docling returned no chunk text')

    def convert_source(self, canonical_path: str) -> DoclingApiResponse:
        path = Path(canonical_path)
        if not path.exists():
            message = f"missing file: {canonical_path}"
            self._log(
                "error",
                "docling_input_rejected",
                file_path=canonical_path,
                error=message,
            )
            return DoclingApiResponse(status=0, body=message, parsed=None)

        from_format = self._resolve_from_format(path)
        if from_format is None:
            message = f"unsupported Docling format: {path.suffix.lower() or path.name}"
            self._log(
                "error",
                "docling_input_rejected",
                file_path=str(path),
                error=message,
            )
            return DoclingApiResponse(status=0, body=message, parsed=None, unsupported=True)

        endpoint = self._resolve_endpoint()
        try:
            url = f"{self._service_url(from_format).rstrip('/')}{endpoint}"
        except ValueError as error:
            return DoclingApiResponse(status=0, body=str(error), parsed=None, unsupported=True)
        enrichments = (dict.fromkeys(OPTIONS, False) if from_format == 'audio'
                       else DoclingEnrichmentSettings().effective())
        self._require_models(enrichments)
        fields = self._build_multipart_fields(
            from_format, do_ocr=DoclingOcrSettings().effective(),
            enrichments=enrichments)

        self._log(
            "info",
            "docling_request_started",
            file_path=str(path),
            file_size_bytes=path.stat().st_size,
            source_format=from_format,
            endpoint=endpoint,
        )

        try:
            status, response_body = self._post_multipart(url, path, fields)
            parsed = self._parse_body(response_body)
            self._log(
                "info",
                "docling_request_completed",
                file_path=str(path),
                status=status,
                response_bytes=len(response_body.encode("utf-8")),
                **self._response_counts(parsed),
            )
            return DoclingApiResponse(status=status, body=response_body, parsed=parsed)
        except HTTPError as exc:
            response_body = exc.read().decode("utf-8", errors="replace")
            parsed = self._parse_body(response_body)
            self._log(
                "error",
                "docling_request_failed",
                file_path=str(path),
                status=exc.code,
                response_bytes=len(response_body.encode("utf-8")),
                error=self._error_summary(parsed, response_body),
            )
            return DoclingApiResponse(status=exc.code, body=response_body, parsed=parsed)
        except URLError as exc:
            message = str(exc)
            self._log(
                "error",
                "docling_connection_failed",
                file_path=str(path),
                error=message,
            )
            return DoclingApiResponse(status=0, body=message, parsed=None)

    @staticmethod
    def _log(level: str, event: str, **details: object) -> None:
        print(
            json.dumps(
                {"level": level, "event": event, **details},
                ensure_ascii=False,
                default=str,
            ),
            flush=True,
        )

    @staticmethod
    def _response_counts(parsed: object | None) -> dict[str, int]:
        if not isinstance(parsed, dict):
            return {}
        chunks = parsed.get("chunks")
        documents = parsed.get("documents")
        return {
            "chunk_count": len(chunks) if isinstance(chunks, list) else 0,
            "document_count": len(documents) if isinstance(documents, list) else 0,
        }

    @staticmethod
    def _error_summary(parsed: object | None, response_body: str) -> str:
        if isinstance(parsed, dict):
            for key in ("detail", "error", "message"):
                value = parsed.get(key)
                if value:
                    return str(value)[:2000]
        return response_body[:2000]

    @staticmethod
    def _resolve_endpoint() -> str:
        if settings.docling_chunker == "hierarchical":
            return "/v1/chunk/hierarchical/file"
        return "/v1/convert/file"

    def _post_multipart(self, url: str, path: Path, fields: dict[str, object], artifact=None) -> tuple[int, str]:
        boundary = f"----rokorag-{uuid.uuid4().hex}"
        split_url = urlsplit(url)
        if split_url.scheme not in {"http", "https"}:
            raise URLError(f"unsupported Docling URL scheme: {split_url.scheme}")

        body_prefix, body_suffix = self._build_multipart_parts(boundary, path, fields)
        content_length = len(body_prefix) + path.stat().st_size + len(body_suffix)
        connection_class = http.client.HTTPSConnection if split_url.scheme == "https" else http.client.HTTPConnection
        connection = connection_class(split_url.hostname, split_url.port,
                                      timeout=DoclingTimeoutSettings().effective())
        target = split_url.path or "/"
        if split_url.query:
            target = f"{target}?{split_url.query}"

        try:
            connection.putrequest("POST", target)
            connection.putheader("Host", split_url.netloc)
            connection.putheader("Accept", "application/json")
            connection.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            connection.putheader("Content-Length", str(content_length))
            connection.endheaders()
            connection.send(body_prefix)

            with path.open("rb") as file:
                while chunk := file.read(1024 * 1024):
                    connection.send(chunk)

            connection.send(body_suffix)
            response = connection.getresponse()
            if response.status == 503 and response.getheader('X-ROKORAG-Parser-Busy') == '1':
                raise ParserBusy()
            if artifact is not None:
                limit = int(os.environ.get('DOCLING_ARTIFACT_BYTES', str(1024 ** 3)))
                total = token = 0
                quoted = escaped = False
                while block := response.read(64 * 1024):
                    total += len(block)
                    if total > limit:
                        raise ValueError('Docling response exceeds DOCLING_ARTIFACT_BYTES')
                    # Bound scalar strings before the JSON parser allocates them.
                    for byte in block:
                        if quoted:
                            token += 1
                            if token > 256 * 1024:
                                raise ValueError('Docling returned an oversized JSON string')
                            if escaped:
                                escaped = False
                            elif byte == 92:
                                escaped = True
                            elif byte == 34:
                                quoted = False
                        elif byte == 34:
                            quoted, token = True, 0
                    artifact.write(block)
                return response.status, ''
            response_body = response.read().decode("utf-8", errors="replace")
            return response.status, response_body
        finally:
            connection.close()

    @staticmethod
    def _build_multipart_parts(boundary: str, path: Path, fields: dict[str, object]) -> tuple[bytes, bytes]:
        prefix_parts: list[bytes] = []
        for name, value in fields.items():
            values = value if isinstance(value, list) else [value]
            for item in values:
                prefix_parts.append(
                    (
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                        f"{DoclingApiClient._format_form_value(item)}\r\n"
                    ).encode("utf-8")
                )

        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        prefix_parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="files"; filename="{path.name}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8")
        )
        suffix = f"\r\n--{boundary}--\r\n".encode("utf-8")
        return b"".join(prefix_parts), suffix

    @staticmethod
    def _format_form_value(value: object) -> str:
        if isinstance(value, bool):
            return str(value).lower()
        return str(value)

    @staticmethod
    def _parse_body(body: str) -> object | None:
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _resolve_from_format(path: Path) -> str | None:
        suffix = path.suffix.lower()
        if suffix in AUDIO_EXTENSIONS:
            return "audio"
        format_map = {
            ".pdf": "pdf",
            ".docx": "docx",
            ".pptx": "pptx",
            ".xlsx": "xlsx",
            ".odt": "odt",
            ".ods": "ods",
            ".odp": "odp",
            ".epub": "epub",
            ".md": "md",
            ".markdown": "md",
            ".qmd": "md",
            ".rmd": "md",
            ".adoc": "asciidoc",
            ".asciidoc": "asciidoc",
            ".html": "html",
            ".htm": "html",
            ".xhtml": "html",
            ".csv": "csv",
            ".png": "image",
            ".jpg": "image",
            ".jpeg": "image",
            ".tif": "image",
            ".tiff": "image",
            ".bmp": "image",
            ".webp": "image",
            ".vtt": "vtt",
            ".tex": "latex",
            ".eml": "email",
            ".msg": "email",
        }
        return format_map.get(suffix)

    @staticmethod
    def _build_multipart_fields(from_format: str, *, do_ocr: bool | None = None,
                                enrichments: dict[str, bool] | None = None) -> dict[str, object]:
        enrichments = enrichments or dict.fromkeys(OPTIONS, False)
        include_document = any(enrichments.values())
        fields = {
            "include_converted_doc": include_document,
            "target_type": "inbody",
            "convert_from_formats": [from_format],
            "convert_image_export_mode": "placeholder",
            "convert_do_ocr": settings.docling_do_ocr if do_ocr is None else do_ocr,
            "convert_force_ocr": settings.docling_force_ocr if do_ocr is not False else False,
            "convert_ocr_engine": settings.docling_ocr_engine,
            "convert_ocr_lang": settings.docling_ocr_lang,
            "convert_ocr_preset": settings.docling_ocr_engine,
            "convert_pdf_backend": "docling_parse",
            "convert_table_mode": settings.docling_table_mode,
            "convert_table_cell_matching": True,
            "convert_pipeline": settings.docling_pipeline,
            "convert_page_range": [1, 9223372036854775807],
            "convert_abort_on_error": False,
            "convert_do_table_structure": True,
            "convert_include_images": True,
            "convert_include_page_images": False,
            "convert_images_scale": 2.0,
            "convert_md_page_break_placeholder": "",
            "convert_do_code_enrichment": enrichments['code'],
            "convert_do_formula_enrichment": enrichments['formula'],
            "convert_do_picture_classification": False,
            "convert_do_chart_extraction": False,
            "convert_do_picture_description": False,
            "convert_picture_description_area_threshold": 0.05,
            "chunking_use_markdown_tables": False,
            "chunking_use_markdown_images": False,
            "chunking_include_raw_text": False,
        }
        if include_document:
            fields['convert_to_formats'] = ['json']
        return fields

    @staticmethod
    def _text_enrichment_text(item: dict, choices: dict[str, bool]):
        if not isinstance(item, dict):
            return
        label, value = item.get('label'), item.get('text')
        if not isinstance(value, str) or not value.strip():
            return
        if label == 'code' and choices['code']:
            language = item.get('code_language')
            prefix = 'Code' + (f' ({language[:80]})' if isinstance(language, str) and language else '')
            yield f'{prefix}: {value[:32768]}\n'
        elif label == 'formula' and choices['formula']:
            yield f'Formula: {value[:32768]}\n'
