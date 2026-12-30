"""Unit tests for asset existence, narration timing, overflow, overlap, and silence warnings."""

from __future__ import annotations

import json
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from pipeline.config_loader import load_and_validate_lesson


def write_wav_segments(
    path: Path,
    segments: list[tuple[float, float]],
    sample_rate: int = 16000,
) -> None:
    """Create a deterministic mono 16-bit WAV file from (duration_sec, amplitude_0_to_1) pairs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for dur_sec, amp in segments:
            n_samples = int(round(dur_sec * sample_rate))
            for i in range(n_samples):
                if amp <= 0.0:
                    sample = 0
                else:
                    val = math.sin(2.0 * math.pi * 440.0 * (i / sample_rate))
                    sample = int(max(-1.0, min(1.0, val * amp)) * 32767)
                frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))


def minimal_lesson_config() -> dict:
    return {
        "schemaVersion": "1.0",
        "id": "test-lesson",
        "title": "Test Lesson",
        "subject": "mathematics",
        "video": {"width": 1920, "height": 1080, "fps": 30, "duration": 20.0},
        "assets": [],
        "scenes": [
            {"id": "s1", "start": 0.0, "duration": 10.0},
            {"id": "s2", "start": 10.0, "duration": 10.0},
        ],
        "audio": {
            "narration": [],
            "bgm": None,
            "sfx": [],
            "silenceDetection": {
                "enabled": True,
                "thresholdDb": -42.0,
                "minSilenceSeconds": 1.0,
                "maxAllowedPauseSeconds": 2.0,
            },
        },
        "subtitles": {"mode": "none"},
    }


class TestAssetsAndNarration(unittest.TestCase):
    def test_detects_missing_assets_and_audio(self) -> None:
        cfg = minimal_lesson_config()
        cfg["sceneEntry"] = "missing_scene.js"
        cfg["assets"] = [
            {"id": "diagram_svg", "type": "svg", "path": "assets/missing.svg", "required": True}
        ]
        cfg["scenes"][0]["components"] = [
            {"id": "c1", "type": "diagram", "assetRef": "nonexistent_ref"}
        ]
        cfg["audio"]["narration"] = [
            {"id": "n1", "sceneId": "s1", "file": "audio/missing_s1.wav", "start": 0.5}
        ]
        cfg["audio"]["bgm"] = {"file": "audio/missing_bgm.mp3"}
        cfg["audio"]["sfx"] = [{"id": "pop", "file": "audio/missing_pop.wav", "start": 1.0}]

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            codes = {i.code for i in report.errors}
            self.assertIn("MISSING_SCENE_ENTRY", codes)
            self.assertIn("MISSING_ASSET", codes)
            self.assertIn("UNKNOWN_ASSET_REF", codes)
            self.assertIn("MISSING_AUDIO_ASSET", codes)

    def test_require_audio_flag_rejects_unassigned_narration(self) -> None:
        cfg = minimal_lesson_config()
        cfg["audio"]["narration"] = [
            {"id": "n1", "sceneId": "s1", "file": None, "start": 0.5, "declaredDuration": 4.0}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            _, report_default = load_and_validate_lesson(cfg_path, require_audio=False)
            self.assertTrue(report_default.is_valid)
            self.assertIn("NARRATION_FILE_UNASSIGNED", {w.code for w in report_default.warnings})

            _, report_strict = load_and_validate_lesson(cfg_path, require_audio=True)
            self.assertFalse(report_strict.is_valid)
            self.assertIn("NARRATION_FILE_UNASSIGNED", {e.code for e in report_strict.errors})

    def test_detects_narration_overflow_without_accelerating_playback(self) -> None:
        cfg = minimal_lesson_config()
        cfg["audio"]["narration"] = [
            {"id": "n1", "sceneId": "s1", "file": "audio/s1.wav", "start": 3.0},
            {"id": "n2", "sceneId": "s2", "file": "audio/s2.wav", "start": 10.5},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # s1 is 0..10s, clip starts at 3.0s and lasts 8.5s -> ends at 11.5s (overflows by 1.5s & overlaps s2)
            write_wav_segments(root / "audio/s1.wav", [(8.5, 0.5)])
            # s2 is 10..20s (10s long), clip lasts 11.0s -> insufficient scene duration
            write_wav_segments(root / "audio/s2.wav", [(11.0, 0.5)])

            cfg_path = root / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            _, report = load_and_validate_lesson(cfg_path)

            self.assertFalse(report.is_valid)
            by_code = {i.code: i for i in report.errors}
            self.assertIn("NARRATION_OVERFLOW", by_code)
            self.assertIn("INSUFFICIENT_SCENE_DURATION", by_code)
            self.assertIn("NARRATION_OVERLAP", by_code)

            # Confirm playback speed is never modified
            self.assertFalse(by_code["NARRATION_OVERFLOW"].details["playback_speed_modified"])
            self.assertFalse(by_code["INSUFFICIENT_SCENE_DURATION"].details["playback_speed_modified"])
            self.assertIn("Extend scene", by_code["NARRATION_OVERFLOW"].recommendation or "")

    def test_configurable_silence_detection_emits_warning_only(self) -> None:
        cfg = minimal_lesson_config()
        cfg["audio"]["narration"] = [
            {"id": "n1", "sceneId": "s1", "file": "audio/paused.wav", "start": 0.5}
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1.5s speech + 3.0s silence + 1.5s speech = 6.0s total (fits in 10s scene, exceeds 2.0s max pause)
            write_wav_segments(root / "audio/paused.wav", [(1.5, 0.5), (3.0, 0.0), (1.5, 0.5)])
            cfg_path = root / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            # Enabled -> warning only, still valid
            _, report_warn = load_and_validate_lesson(cfg_path)
            self.assertTrue(report_warn.is_valid, f"Unexpected errors: {report_warn.errors}")
            self.assertIn("UNEXPECTED_SILENCE", {w.code for w in report_warn.warnings})

            # Raise maxAllowedPauseSeconds to 4.0s -> intentional pause accepted with zero silence warning
            cfg["audio"]["silenceDetection"]["maxAllowedPauseSeconds"] = 4.0
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            _, report_allowed = load_and_validate_lesson(cfg_path)
            self.assertTrue(report_allowed.is_valid)
            self.assertNotIn("UNEXPECTED_SILENCE", {w.code for w in report_allowed.warnings})

            # Disabled -> zero silence warnings
            cfg["audio"]["silenceDetection"]["maxAllowedPauseSeconds"] = 1.0
            cfg["audio"]["silenceDetection"]["enabled"] = False
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            _, report_disabled = load_and_validate_lesson(cfg_path)
            self.assertTrue(report_disabled.is_valid)
            self.assertNotIn("UNEXPECTED_SILENCE", {w.code for w in report_disabled.warnings})

    def test_rejects_path_traversal_for_all_lesson_file_references(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            # Create actual files outside the lesson directory to prove they are rejected and never read
            (parent / "outside-scene.js").write_text("export function x() {}\n", encoding="utf-8")
            (parent / "outside-file.txt").write_text("secret", encoding="utf-8")
            write_wav_segments(parent / "outside.wav", [(2.0, 0.5)])
            (parent / "outside.srt").write_text("NOT VALID SRT CONTENT\n", encoding="utf-8")

            lesson_dir = parent / "lessons" / "my_lesson"
            lesson_dir.mkdir(parents=True)

            cfg = minimal_lesson_config()
            cfg["sceneEntry"] = "../../outside-scene.js"
            cfg["assets"] = [
                {"id": "req_asset", "type": "data", "path": "../../outside-file.txt", "required": True},
                {"id": "opt_asset", "type": "data", "path": "../../outside-file.txt", "required": False},
            ]
            cfg["audio"]["narration"] = [
                {"id": "n1", "sceneId": "s1", "file": "../../outside.wav", "start": 0.5}
            ]
            cfg["audio"]["bgm"] = {"file": "../../outside.wav"}
            cfg["audio"]["sfx"] = [{"id": "sfx1", "file": "../../outside.wav", "start": 1.0}]
            cfg["subtitles"] = {"mode": "external_srt", "file": "../../outside.srt", "burnIn": False}

            cfg_path = lesson_dir / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            _, report = load_and_validate_lesson(cfg_path)

            self.assertFalse(report.is_valid)
            traversal_paths = {i.path for i in report.errors if i.code == "PATH_TRAVERSAL"}
            expected_paths = {
                "sceneEntry",
                "assets[0].path",
                "assets[1].path",
                "audio.narration[0].file",
                "audio.bgm.file",
                "audio.sfx[0].file",
                "subtitles.file",
            }
            self.assertEqual(traversal_paths, expected_paths)
            # Confirm no fallback missing/syntax errors leaked from reading outside files
            codes = {i.code for i in report.errors}
            self.assertNotIn("INVALID_SUBTITLE_SYNTAX", codes)
            self.assertNotIn("MISSING_SCENE_ENTRY", codes)
            self.assertNotIn("MISSING_ASSET", codes)
            self.assertNotIn("MISSING_AUDIO_ASSET", codes)
            self.assertNotIn("MISSING_SUBTITLE_FILE", codes)

    def test_rejects_absolute_and_sibling_prefix_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            outside_file = parent / "outside-file.txt"
            outside_file.write_text("secret", encoding="utf-8")

            lesson_dir = parent / "lesson1"
            lesson_dir.mkdir()
            sibling_dir = parent / "lesson1_evil"
            sibling_dir.mkdir()
            (sibling_dir / "secret.js").write_text("export function evil() {}\n", encoding="utf-8")

            cfg = minimal_lesson_config()
            cfg["sceneEntry"] = "../lesson1_evil/secret.js"
            cfg["assets"] = [
                {"id": "abs_asset", "type": "data", "path": str(outside_file.resolve()), "required": True}
            ]
            cfg_path = lesson_dir / "lesson.config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            traversal_paths = {i.path for i in report.errors if i.code == "PATH_TRAVERSAL"}
            self.assertEqual(traversal_paths, {"sceneEntry", "assets[0].path"})


if __name__ == "__main__":
    unittest.main()
