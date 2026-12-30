"""Unit tests for external SRT/VTT subtitles, explicit cues, and CLI validator."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from pipeline.config_loader import ENGINE_ROOT, load_and_validate_lesson
from pipeline.validate import main as validate_cli_main


def base_config() -> dict:
    return {
        "schemaVersion": "1.0",
        "id": "subtitle-test",
        "title": "Subtitle Test",
        "subject": "science",
        "video": {"width": 1920, "height": 1080, "fps": 30, "duration": 15.0},
        "scenes": [{"id": "s1", "start": 0.0, "duration": 15.0}],
        "subtitles": {"mode": "none"},
    }


class TestSubtitlesAndCLI(unittest.TestCase):
    def test_valid_external_srt_passes(self) -> None:
        cfg = base_config()
        cfg["subtitles"] = {"mode": "external_srt", "file": "subs/lesson.srt", "burnIn": False}
        srt_text = (
            "1\n"
            "00:00:00,500 --> 00:00:04,000\n"
            "First caption line.\n\n"
            "2\n"
            "00:00:04,500 --> 00:00:10,000\n"
            "Second caption line.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "subs").mkdir()
            (root / "subs/lesson.srt").write_text(srt_text, encoding="utf-8")
            cfg_path = root / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            _, report = load_and_validate_lesson(cfg_path)
            self.assertTrue(report.is_valid, f"Unexpected errors: {report.errors}")
            self.assertEqual(report.summary["subtitles"]["cue_count"], 2)

    def test_valid_external_vtt_and_invalid_vtt_header(self) -> None:
        cfg = base_config()
        cfg["subtitles"] = {"mode": "external_vtt", "file": "subs/lesson.vtt", "burnIn": True}
        vtt_text = (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:05.000\n"
            "Hello from WebVTT.\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "subs").mkdir()
            vtt_path = root / "subs/lesson.vtt"
            vtt_path.write_text(vtt_text, encoding="utf-8")
            cfg_path = root / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            _, report = load_and_validate_lesson(cfg_path)
            self.assertTrue(report.is_valid, f"Unexpected errors: {report.errors}")

            # Remove WEBVTT header
            vtt_path.write_text("00:00:01.000 --> 00:00:05.000\nBroken.\n", encoding="utf-8")
            _, bad_report = load_and_validate_lesson(cfg_path)
            self.assertFalse(bad_report.is_valid)
            self.assertIn("INVALID_SUBTITLE_SYNTAX", {e.code for e in bad_report.errors})

    def test_explicit_cues_detects_overlap_and_bounds(self) -> None:
        cfg = base_config()
        cfg["subtitles"] = {
            "mode": "explicit_cues",
            "cues": [
                {"start": 2.0, "end": 6.0, "text": "Cue 1"},
                {"start": 5.0, "end": 18.0, "text": "Cue 2 overlaps and exceeds duration"},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            codes = {e.code for e in report.errors}
            self.assertIn("SUBTITLE_OVERLAP", codes)
            self.assertIn("SUBTITLE_EXCEEDS_VIDEO_DURATION", codes)

    def test_cli_validator_json_and_exit_codes(self) -> None:
        pyth_cfg = str(ENGINE_ROOT / "lessons" / "pythagorean_theorem" / "lesson.config.json")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = validate_cli_main([pyth_cfg, "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed["valid"])
        self.assertEqual(parsed["lesson_id"], "pythagorean-theorem-3d")

        buf_err = io.StringIO()
        with redirect_stdout(buf_err):
            bad_code = validate_cli_main(["/nonexistent/lesson.config.json"])
        self.assertEqual(bad_code, 1)


if __name__ == "__main__":
    unittest.main()
