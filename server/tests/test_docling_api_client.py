# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.dataservices.docling_api_client import DoclingApiClient, DoclingApiResponse
from app.dataservices.docling_parser_service import DoclingParserService


class DoclingApiClientLoggingTests(unittest.TestCase):
    def setUp(self):
        patcher = patch('app.dataservices.docling_api_client.DoclingEnrichmentSettings.effective',
                        return_value={'code': False, 'formula': False})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_success_logs_single_line_summary_without_document_content(self) -> None:
        """
        GIVEN the Docling API client case configured with response body.
        WHEN client.convert_source() runs.
        THEN result.status equals 200 and [payload['event'] for payload in payloads]
          equals the expected value.
        """
        response_body = json.dumps(
            {
                "chunks": [
                    {
                        "filename": "document.pdf",
                        "text": "sensitive document content",
                    }
                ],
                "documents": [{"status": "success"}],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "document.pdf"
            path.write_bytes(b"pdf")
            client = DoclingApiClient()
            with (
                patch.object(
                    client,
                    "_post_multipart",
                    return_value=(200, response_body),
                ),
                patch("builtins.print") as print_message,
                patch('app.dataservices.docling_api_client.DoclingOcrSettings.effective', return_value=True),
            ):
                result = client.convert_source(str(path))

        self.assertEqual(result.status, 200)
        payloads = [json.loads(call.args[0]) for call in print_message.call_args_list]
        self.assertEqual(
            [payload["event"] for payload in payloads],
            ["docling_request_started", "docling_request_completed"],
        )
        self.assertTrue(all("\n" not in call.args[0] for call in print_message.call_args_list))
        self.assertEqual(payloads[1]["chunk_count"], 1)
        self.assertEqual(payloads[1]["document_count"], 1)
        self.assertNotIn("sensitive document content", json.dumps(payloads))

    def test_parse_completion_is_structured_info(self) -> None:
        """
        GIVEN the Docling API client case configured with parser.
        WHEN parser.parse() runs.
        THEN parse completion is structured info.
        """
        parser = DoclingParserService()
        parser.api_client = type(
            "FakeDoclingClient",
            (),
            {
                "convert_source": lambda _self, _path: DoclingApiResponse(
                    status=200,
                    body="body",
                    parsed={"chunks": [{"text": "chunk"}]},
                )
            },
        )()

        with patch("builtins.print") as print_message:
            result = parser.parse("/data/document.pdf")

        self.assertTrue(result.success)
        payload = json.loads(print_message.call_args.args[0])
        self.assertEqual(payload["level"], "info")
        self.assertEqual(payload["event"], "docling_parse_completed")
        self.assertEqual(payload["chunk_count"], 1)


if __name__ == "__main__":
    unittest.main()
