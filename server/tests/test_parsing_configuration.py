# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
from io import BytesIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4


from app.core.config import load_settings
from app.core.parsers import UnsupportedParserError
from app.services.parsing_service import ParsingService
from app.services.pipeline_steps import (
    EmbeddingCapacityBusy, _embed_local, _embed_local_batch, _iter_parsed_chunks,
)


class ParserConfigurationTests(unittest.TestCase):
    def test_rejects_unsupported_parser_when_configuration_loads(self) -> None:
        """
        GIVEN the parsing configuration scenario where configuration loads.
        WHEN load_settings() runs.
        THEN the assertions verify rejects unsupported parser when configuration loads.
        """
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "invalid.toml"
            config_path.write_text(
                '[file_types.extension_routes]\n".pdf" = ["typo_parser"]\n',
                encoding="utf-8",
            )

            with self.assertRaisesRegex(UnsupportedParserError, "typo_parser"):
                load_settings(config_path)

    def test_parsing_service_rejects_unknown_parser_without_placeholder(self) -> None:
        """
        GIVEN the parsing configuration fixtures used by this case.
        WHEN ParsingService().parse() runs.
        THEN parsing service rejects unknown parser without placeholder.
        """
        with tempfile.TemporaryDirectory() as directory:
            file_path = Path(directory) / "document.custom"
            file_path.write_text("real content", encoding="utf-8")

            with self.assertRaisesRegex(UnsupportedParserError, "unknown"):
                ParsingService().parse(str(file_path), parser_name="unknown")

    def test_invalid_parser_does_not_begin_document_persistence(self) -> None:
        """
        GIVEN the parsing configuration fixtures used by this case.
        WHEN str() runs.
        THEN invalid parser does not begin document persistence.
        """
        class FakePersistence:
            began = False

            def should_process(self, _file_path: str, _modified_ns: int | None) -> bool:
                return True

            def begin_embedding_generation(self, *_args, **_kwargs) -> None:
                self.began = True

        class FakeFileTypes:
            def get_parser_candidates(self, _file_path: str) -> list[str]:
                return ["unknown"]

        with tempfile.TemporaryDirectory() as directory:
            file_path = Path(directory) / "document.custom"
            file_path.write_text("real content", encoding="utf-8")
            persistence = FakePersistence()
            request = {
                "event": {"file_path": str(file_path), "source_modified_ns": 1},
                "profile": {
                    "route_type": "local_fastembed",
                    "model_reference": "test-model",
                    "vector_dimensions": 3,
                },
                "generation_id": str(uuid4()),
            }

            with (
                patch("app.services.pipeline_steps.PersistenceService", return_value=persistence),
                patch("app.services.pipeline_steps.FileTypeService", return_value=FakeFileTypes()),
                self.assertRaises(UnsupportedParserError),
            ):
                list(_iter_parsed_chunks(request, lambda _details: None))

            self.assertFalse(persistence.began)


class LocalEmbeddingRequestTests(unittest.TestCase):
    def test_multiple_chunks_are_sent_and_returned_as_one_ordered_batch(self) -> None:
        """
        GIVEN the parsing configuration case configured with context.
        WHEN _embed_local_batch() runs.
        THEN multiple chunks are sent and returned as one ordered batch.
        """
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            @staticmethod
            def read() -> bytes:
                return json.dumps({"embeddings": [[0.1, 0.2], [0.3, 0.4]]}).encode()

        context = {"embedding_request_id": "generation-1:0", "generation_id": "generation-1",
                   "file_path": "/data/document.pdf", "chunk_index": 0, "chunk_count": 2}
        with patch("app.services.pipeline_steps.urlopen", return_value=FakeResponse()) as open_request:
            vectors = _embed_local_batch(["first", "second"], "test-model", 2, context)

        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])
        self.assertEqual(json.loads(open_request.call_args.args[0].data)["texts"], ["first", "second"])

    def test_capacity_response_is_distinguished_from_a_service_failure(self) -> None:
        """
        GIVEN the parsing configuration case configured with error.
        WHEN _embed_local() runs.
        THEN capacity response is distinguished from a service failure.
        """
        error = HTTPError("http://fastembed/embed", 503, "busy",
                          {"X-ROKORAG-Embedding-Busy": "1"}, None)
        with patch("app.services.pipeline_steps.urlopen", side_effect=error):
            with self.assertRaises(EmbeddingCapacityBusy):
                _embed_local("private content", "test-model", 3, {
                    "embedding_request_id": "generation-1:0", "generation_id": "generation-1",
                    "file_path": "/data/document.pdf", "chunk_index": 0,
                })

    def test_service_error_includes_response_detail_and_preserves_http_cause(self) -> None:
        """
        GIVEN the parsing configuration case configured with error.
        WHEN _embed_local() runs.
        THEN service error includes response detail and preserves HTTP cause.
        """
        error = HTTPError(
            "http://fastembed/embed",
            503,
            "Service Unavailable",
            {"X-ROKORAG-Embedding-Recovering": "1"},
            BytesIO(json.dumps({"detail": "RuntimeError: CUDA session is invalid"}).encode()),
        )
        with patch("app.services.pipeline_steps.urlopen", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, "CUDA session is invalid") as raised:
                _embed_local("private content", "test-model", 3, {
                    "embedding_request_id": "generation-1:0", "generation_id": "generation-1",
                    "file_path": "/data/document.pdf", "chunk_index": 0,
                })
        self.assertIs(raised.exception.__cause__, error)

    def test_correlation_context_is_sent_without_becoming_a_log(self) -> None:
        """
        GIVEN the parsing configuration case configured with context.
        WHEN _embed_local() runs.
        THEN correlation context is sent without becoming a log.
        """
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            @staticmethod
            def read() -> bytes:
                return json.dumps({"embeddings": [[0.1, 0.2, 0.3]]}).encode()

        context = {
            "embedding_request_id": "generation-1:0",
            "generation_id": "generation-1",
            "workflow_id": "workflow-1",
            "file_path": "/data/document.pdf",
            "chunk_index": 0,
            "chunk_count": 1,
        }
        with patch(
            "app.services.pipeline_steps.urlopen",
            return_value=FakeResponse(),
        ) as open_request:
            vector = _embed_local("private content", "test-model", 3, context)

        self.assertEqual(vector, [0.1, 0.2, 0.3])
        body = json.loads(open_request.call_args.args[0].data)
        self.assertEqual(body["context"], context)


if __name__ == "__main__":
    unittest.main()
