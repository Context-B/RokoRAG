# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from fastembed_service.observability import log_embedding


class FastEmbedLoggingTests(unittest.TestCase):
    def test_completion_log_is_correlated_without_text_or_vectors(self) -> None:
        """
        GIVEN the FastEmbed logging case configured with context.
        WHEN log_embedding() runs.
        THEN completion log is correlated without text or vectors.
        """
        context = {
            "embedding_request_id": "generation-1:4",
            "generation_id": "generation-1",
            "bulk_job_id": "job-1",
            "workflow_id": "workflow-1",
            "file_path": "/data/document.pdf",
            "chunk_index": 4,
            "chunk_count": 10,
            "text": "private document content",
            "vector": [0.123456, 0.234567, 0.345678],
        }
        with patch("builtins.print") as print_message:
            log_embedding(
                "info",
                "fastembed_request_completed",
                context=context,
                model_name="test-model",
                dimensions=3,
                text_count=1,
                duration_ms=12.3456,
            )

        print_message.assert_called_once()
        raw_log = print_message.call_args.args[0]
        payload = json.loads(raw_log)
        self.assertEqual(payload["event"], "fastembed_request_completed")
        self.assertEqual(payload["bulk_job_id"], "job-1")
        self.assertEqual(payload["workflow_id"], "workflow-1")
        self.assertEqual(payload["chunk_index"], 4)
        self.assertEqual(payload["model_name"], "test-model")
        self.assertEqual(payload["duration_ms"], 12.346)
        self.assertNotIn("private document content", raw_log)
        self.assertNotIn("0.123456", raw_log)


if __name__ == "__main__":
    unittest.main()
