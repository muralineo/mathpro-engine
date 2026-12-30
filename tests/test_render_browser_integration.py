"""Opt-in real Headless Chrome integration test for Stage 4.1.

Skipped by default during normal unit test runs. Enable explicitly with:
    MATHPRO_RUN_BROWSER_TESTS=1 python -m unittest tests/test_render_browser_integration.py -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageStat

from pipeline.config_loader import ENGINE_ROOT
from pipeline.renderer.frame_renderer import render_lesson

RUN_BROWSER_TESTS = os.environ.get("MATHPRO_RUN_BROWSER_TESTS", "").strip() == "1"


@unittest.skipUnless(
    RUN_BROWSER_TESTS,
    "Set MATHPRO_RUN_BROWSER_TESTS=1 to run real Headless Chrome rendering test.",
)
class TestRenderBrowserIntegration(unittest.TestCase):
    def test_demo_renders_real_frames_with_parallel_workers(self) -> None:
        config_path = ENGINE_ROOT / "demo" / "demo.config.json"
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "output"
            manifest = render_lesson(
                config_path,
                output_dir=out_dir,
                fps=1,
                width=640,
                height=360,
                workers=2,
                timeout_seconds=45.0,
                capture_format="jpg",
                quality=90,
            )

            self.assertEqual(manifest.status, "succeeded", msg=f"Render failed: {manifest.error}")
            self.assertEqual(manifest.rendered_frame_count, 24)
            self.assertEqual(manifest.total_expected_frames, 24)
            self.assertEqual(manifest.worker_count, 2)
            self.assertEqual(manifest.failed_frame_indices, [])

            manifest_path = out_dir / manifest.lesson_id / "render_manifest.json"
            self.assertTrue(manifest_path.is_file())
            disk = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(disk["status"], "succeeded")

            sample_frame = out_dir / manifest.lesson_id / "frames" / "frame_00004.jpg"
            self.assertTrue(sample_frame.is_file())
            with Image.open(sample_frame) as img:
                self.assertEqual(img.size, (640, 360))
                stat = ImageStat.Stat(img.convert("RGB"))
                # Verify real WebGL + 2D scene content (not a blank single-color frame)
                self.assertGreater(max(stat.stddev), 5.0)


if __name__ == "__main__":
    unittest.main()
