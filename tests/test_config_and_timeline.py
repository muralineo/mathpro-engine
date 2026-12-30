"""Unit tests for lesson schema loading, baseline preservation, and timeline validation."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from pipeline.config_loader import ENGINE_ROOT, load_and_validate_lesson
from pipeline.validators import (
    compute_frame_schedule,
    frame_index_to_time,
    verify_baseline_manifest,
)


PYTHAGOREAN_CONFIG = ENGINE_ROOT / "lessons" / "pythagorean_theorem" / "lesson.config.json"


class TestConfigAndTimeline(unittest.TestCase):
    def test_baseline_project_preserved_untouched(self) -> None:
        baseline_dir = ENGINE_ROOT / "baseline" / "pythagorean_theorem_3d"
        manifest_path = ENGINE_ROOT / "baseline" / "pythagorean_theorem_3d.sha256.json"
        expected_files = {
            "README.md",
            "index.html",
            "mux_narration.py",
            "package.json",
            "render_preview.py",
            "render_video.py",
        }
        actual_files = {p.name for p in baseline_dir.iterdir() if p.is_file()}
        self.assertEqual(expected_files, actual_files)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(expected_files, set(manifest["files"].keys()))
        self.assertEqual([], verify_baseline_manifest(manifest_path, baseline_dir))

    def test_baseline_integrity_detects_content_tampering(self) -> None:
        baseline_dir = ENGINE_ROOT / "baseline" / "pythagorean_theorem_3d"
        manifest_path = ENGINE_ROOT / "baseline" / "pythagorean_theorem_3d.sha256.json"
        with tempfile.TemporaryDirectory() as tmp:
            temp_baseline = Path(tmp) / "pythagorean_theorem_3d"
            shutil.copytree(baseline_dir, temp_baseline)
            self.assertEqual([], verify_baseline_manifest(manifest_path, temp_baseline))

            tampered = temp_baseline / "package.json"
            tampered.write_bytes(tampered.read_bytes() + b" ")
            errors = verify_baseline_manifest(manifest_path, temp_baseline)
            self.assertEqual(len(errors), 1)
            self.assertIn("package.json", errors[0])
            self.assertIn("SHA-256 mismatch", errors[0])

    def test_valid_pythagorean_lesson_loads_successfully(self) -> None:
        config, report = load_and_validate_lesson(PYTHAGOREAN_CONFIG)
        self.assertIsNotNone(config)
        self.assertTrue(report.is_valid, f"Unexpected errors: {report.errors}")
        self.assertEqual(report.lesson_id, "pythagorean-theorem-3d")
        self.assertEqual(report.summary["scene_count"], 5)
        self.assertEqual(report.summary["frames"]["total_frames"], 1650)
        self.assertEqual(report.summary["frames"]["fps"], 30)
        self.assertEqual(report.summary["subtitles"]["mode"], "explicit_cues")
        self.assertEqual(report.summary["subtitles"]["cue_count"], 5)

    def test_deterministic_frame_calculations(self) -> None:
        sched = compute_frame_schedule(55.0, 30)
        self.assertEqual(sched["total_frames"], 1650)
        self.assertAlmostEqual(sched["frame_interval"], 1.0 / 30.0)
        self.assertAlmostEqual(frame_index_to_time(0, 30), 0.0)
        self.assertAlmostEqual(frame_index_to_time(90, 30), 3.0)
        with self.assertRaises(ValueError):
            frame_index_to_time(-1, 30)
        with self.assertRaises(ValueError):
            compute_frame_schedule(0.0, 30)

    def _write_temp_config(self, tmpdir: Path, payload: dict) -> Path:
        scene_file = tmpdir / "scene.js"
        scene_file.write_text("export function buildLessonScene() {}\n", encoding="utf-8")
        cfg_path = tmpdir / "lesson.config.json"
        cfg_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return cfg_path

    def test_schema_rejects_missing_required_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_temp_config(Path(tmp), {"schemaVersion": "1.0", "id": "bad"})
            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            codes = {i.code for i in report.errors}
            self.assertIn("SCHEMA_VALIDATION_ERROR", codes)

    def test_detects_overlapping_scenes_and_duration_overflow(self) -> None:
        base = json.loads(PYTHAGOREAN_CONFIG.read_text(encoding="utf-8"))
        mutated = copy.deepcopy(base)
        # Overlap scene 2 with scene 1 (scene1 ends at 7.0)
        mutated["scenes"][1]["start"] = 5.5
        # Push scene 5 past video.duration (55.0)
        mutated["scenes"][4]["duration"] = 15.0

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_temp_config(Path(tmp), mutated)
            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            codes = {i.code for i in report.errors}
            self.assertIn("SCENE_OVERLAP", codes)
            self.assertIn("SCENE_EXCEEDS_VIDEO_DURATION", codes)

    def test_detects_duplicate_scene_id_and_out_of_bounds_cues(self) -> None:
        base = json.loads(PYTHAGOREAN_CONFIG.read_text(encoding="utf-8"))
        mutated = copy.deepcopy(base)
        mutated["scenes"][1]["id"] = mutated["scenes"][0]["id"]
        mutated["scenes"][0]["animations"].append(
            {"target": "main-title", "type": "fade_in", "at": 9.5, "duration": 1.0}
        )
        mutated["scenes"][0]["camera"]["keyframes"].append({"at": 8.0, "duration": 1.0})

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_temp_config(Path(tmp), mutated)
            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            codes = {i.code for i in report.errors}
            self.assertIn("DUPLICATE_SCENE_ID", codes)
            self.assertIn("ANIMATION_OUT_OF_BOUNDS", codes)
            self.assertIn("CAMERA_KEYFRAME_OUT_OF_BOUNDS", codes)

    def test_scene_gap_emits_warning_not_error(self) -> None:
        base = json.loads(PYTHAGOREAN_CONFIG.read_text(encoding="utf-8"))
        mutated = copy.deepcopy(base)
        # Shrink scene 1 duration to 6.0 so there is a 1.0s gap before scene 2 (starts 7.0)
        mutated["scenes"][0]["duration"] = 6.0
        mutated["scenes"][0]["camera"]["keyframes"][0]["duration"] = 6.0
        mutated["scenes"][0]["animations"][-1]["at"] = 5.0
        mutated["audio"]["narration"][0]["declaredDuration"] = 5.0
        mutated["audio"]["narration"][0]["maxDuration"] = 5.0

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_temp_config(Path(tmp), mutated)
            _, report = load_and_validate_lesson(cfg_path)
            self.assertTrue(report.is_valid, f"Unexpected errors: {report.errors}")
            warning_codes = {i.code for i in report.warnings}
            self.assertIn("SCENE_GAP", warning_codes)

    def test_detects_duplicate_component_ids_within_scene_only(self) -> None:
        base = json.loads(PYTHAGOREAN_CONFIG.read_text(encoding="utf-8"))

        # Duplicate within the same scene -> error with exact JSON path
        dup_same = copy.deepcopy(base)
        dup_same["scenes"][0]["components"].insert(
            1, {"id": dup_same["scenes"][0]["components"][0]["id"], "type": "custom"}
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_temp_config(Path(tmp), dup_same)
            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            dup_errors = [i for i in report.errors if i.code == "DUPLICATE_COMPONENT_ID"]
            self.assertEqual(len(dup_errors), 1)
            self.assertEqual(dup_errors[0].path, "scenes[0].components[1].id")

        # Same component ID reused across different scenes -> valid
        dup_other = copy.deepcopy(base)
        shared_id = dup_other["scenes"][0]["components"][0]["id"]
        dup_other["scenes"][1]["components"].append({"id": shared_id, "type": "custom"})
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_temp_config(Path(tmp), dup_other)
            _, report = load_and_validate_lesson(cfg_path)
            self.assertTrue(report.is_valid, f"Unexpected errors: {report.errors}")
            self.assertNotIn("DUPLICATE_COMPONENT_ID", {i.code for i in report.errors})

    def test_detects_unknown_animation_targets(self) -> None:
        base = json.loads(PYTHAGOREAN_CONFIG.read_text(encoding="utf-8"))
        mutated = copy.deepcopy(base)
        mutated["scenes"][0]["animations"].insert(
            0, {"target": "nonexistent-comp", "type": "fade_in", "at": 0.5, "duration": 1.0}
        )
        # Reference a component ID that only exists in scene 0 from scene 1
        scene0_only_id = mutated["scenes"][0]["components"][0]["id"]
        mutated["scenes"][1]["animations"].insert(
            0, {"target": scene0_only_id, "type": "fade_in", "at": 0.5, "duration": 1.0}
        )

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = self._write_temp_config(Path(tmp), mutated)
            _, report = load_and_validate_lesson(cfg_path)
            self.assertFalse(report.is_valid)
            target_errors = [i for i in report.errors if i.code == "UNKNOWN_ANIMATION_TARGET"]
            self.assertEqual(len(target_errors), 2)
            self.assertEqual(
                {e.path for e in target_errors},
                {"scenes[0].animations[0].target", "scenes[1].animations[0].target"},
            )


if __name__ == "__main__":
    unittest.main()
