# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
import unittest
import warnings


class DoclingContainerLoggingTests(unittest.TestCase):
    def test_audio_dependencies_do_not_download_weights(self):
        """
        GIVEN the Docling container logging fixtures used by this case.
        WHEN read_text() runs.
        THEN 'openai-whisper==20250625' appears in dockerfile and 'dnf install -y
          ffmpeg' appears in dockerfile.
        """
        dockerfile = (Path(__file__).parents[1] / 'deployment/Dockerfile.docling-audio').read_text()
        self.assertIn('openai-whisper==20250625', dockerfile)
        self.assertIn('dnf install -y ffmpeg', dockerfile)
        self.assertNotIn('load_model', dockerfile)
        self.assertNotIn('models download', dockerfile)

    def test_python_warning_is_rendered_as_one_log_record(self) -> None:
        """
        GIVEN the Docling container logging case configured with original showwarning
          and module path.
        WHEN importlib.util.spec_from_file_location() runs.
        THEN python warning is rendered as one log record.
        """
        original_showwarning = warnings.showwarning
        self.addCleanup(setattr, warnings, "showwarning", original_showwarning)
        module_path = (
            Path(__file__).parents[1] / "deployment" / "docling" / "sitecustomize.py"
        )
        spec = importlib.util.spec_from_file_location(
            "rokorag_docling_sitecustomize", module_path
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        output = io.StringIO()

        module.showwarning_single_line(
            RuntimeWarning("Mean of empty slice\nsource excerpt"),
            RuntimeWarning,
            "/opt/docling/base_models.py",
            556,
            file=output,
        )

        self.assertEqual(
            output.getvalue(),
            "WARNING /opt/docling/base_models.py:556: RuntimeWarning: "
            "Mean of empty slice source excerpt\n",
        )
        self.assertEqual(output.getvalue().count("\n"), 1)


if __name__ == "__main__":
    unittest.main()
