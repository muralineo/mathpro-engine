"""Unit and optional real-FFmpeg integration tests for Stage 4.2 video assembly."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from PIL import Image

from pipeline.assemble import main as assemble_cli_main
from pipeline.render import main as render_cli_main
from pipeline.renderer.frame_renderer import write_manifest_atomic
from pipeline.renderer.frame_scheduler import frame_filename
from pipeline.video.assembler import (
    SourceFrameError,
    VideoConfigError,
    assemble_video,
    build_ffmpeg_command,
    load_and_verify_source_frames,
    resolve_encoding_settings,
    validate_existing_video,
)
from pipeline.video.ffprobe import (
    FFmpegNotFoundError,
    FFprobeNotFoundError,
    parse_rational_rate,
    validate_video_file,
)


def _create_valid_frame_render(
    root: Path,
    *,
    lesson_id: str = "sample-lesson",
    width: int = 320,
    height: int = 180,
    fps: int = 2,
    frame_count: int = 6,
    capture_format: str = "jpg",
    include_config: bool = True,
    config_video_overrides: Optional[Dict[str, Any]] = None,
) -> Path:
    lesson_out = root / lesson_id
    frames_dir = lesson_out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    duration = frame_count / float(fps)

    for idx in range(frame_count):
        color = ((idx * 40) % 255, (idx * 70 + 30) % 255, (idx * 100 + 80) % 255)
        img = Image.new("RGB", (width, height), color)
        fmt = "JPEG" if capture_format == "jpg" else "PNG"
        img.save(frames_dir / frame_filename(idx, capture_format), format=fmt)

    config_path: Optional[str] = None
    if include_config:
        cfg_dir = root / "configs" / lesson_id
        cfg_dir.mkdir(parents=True, exist_ok=True)
        video_cfg: Dict[str, Any] = {
            "width": width,
            "height": height,
            "fps": fps,
            "duration": duration,
        }
        if config_video_overrides:
            video_cfg.update(config_video_overrides)
        cfg = {
            "schemaVersion": "1.0",
            "id": lesson_id,
            "title": "Sample Lesson",
            "subject": "mathematics",
            "video": video_cfg,
            "scenes": [
                {"id": "s1", "start": 0.0, "duration": duration, "components": [], "animations": []}
            ],
        }
        cfg_file = cfg_dir / "lesson.config.json"
        cfg_file.write_text(json.dumps(cfg, indent=2), encoding="utf-8", newline="\n")
        config_path = str(cfg_file)

    manifest = {
        "lesson_id": lesson_id,
        "config_path": config_path,
        "player_html": "index.html",
        "fps": fps,
        "duration": duration,
        "total_expected_frames": frame_count,
        "resolution": {"width": width, "height": height},
        "capture_format": capture_format,
        "quality": 92 if capture_format == "jpg" else None,
        "worker_count": 1,
        "requested_workers": 1,
        "started_at": "2026-01-01T00:00:00+00:00",
        "finished_at": "2026-01-01T00:00:01+00:00",
        "elapsed_seconds": 1.0,
        "status": "succeeded",
        "rendered_frame_count": frame_count,
        "failed_frame_indices": [],
        "validation": {
            "valid": True,
            "expected_frames": frame_count,
            "found_frames": frame_count,
            "valid_frames": frame_count,
            "missing_indices": [],
            "corrupt_indices": [],
            "dimension_mismatch_indices": [],
            "unexpected_files": [],
            "errors": [],
        },
        "workers": [],
        "console_diagnostics": [],
        "git_commit_sha": "deadbeef",
        "error": None,
    }
    write_manifest_atomic(lesson_out / "render_manifest.json", manifest)
    return lesson_out


def _probe_payload(
    *,
    format_name: str = "mov,mp4,m4a,3gp,3g2,mj2",
    codec_name: str = "h264",
    width: int = 320,
    height: int = 180,
    pix_fmt: str = "yuv420p",
    avg_frame_rate: str = "2/1",
    r_frame_rate: str = "2/1",
    duration: Optional[str] = "3.000000",
    nb_frames: Optional[str] = "6",
    include_video_stream: bool = True,
) -> Dict[str, Any]:
    fmt: Dict[str, Any] = {"format_name": format_name}
    if duration is not None:
        fmt["duration"] = duration
    streams: List[Dict[str, Any]] = []
    if include_video_stream:
        stream: Dict[str, Any] = {
            "codec_type": "video",
            "codec_name": codec_name,
            "width": width,
            "height": height,
            "pix_fmt": pix_fmt,
            "avg_frame_rate": avg_frame_rate,
            "r_frame_rate": r_frame_rate,
        }
        if duration is not None:
            stream["duration"] = duration
        if nb_frames is not None:
            stream["nb_frames"] = nb_frames
        streams.append(stream)
    return {"format": fmt, "streams": streams}


def _make_mock_subprocess_run(
    *,
    ffmpeg_rc: int = 0,
    ffmpeg_stderr: str = "",
    write_output_bytes: bytes = b"fake-mp4-data",
    probe_json: Optional[Dict[str, Any]] = None,
    probe_rc: int = 0,
    probe_stderr: str = "",
    packet_count: Optional[int] = None,
    captured_commands: Optional[List[List[str]]] = None,
):
    payload = probe_json if probe_json is not None else _probe_payload()

    def _fake_run(cmd, *args, **kwargs):
        cmd_list = [str(c) for c in cmd]
        if captured_commands is not None:
            captured_commands.append(cmd_list)
        exe = Path(cmd_list[0]).name.lower()
        if exe in ("git", "git.exe"):
            return subprocess.CompletedProcess(cmd_list, 0, stdout="deadbeef\n", stderr="")
        if "-version" in cmd_list:
            label = "ffmpeg version mock 1.0" if "ffmpeg" in exe else "ffprobe version mock 1.0"
            return subprocess.CompletedProcess(cmd_list, 0, stdout=label + "\n", stderr="")
        if "ffprobe" in exe:
            if "-count_packets" in cmd_list:
                if packet_count is None:
                    return subprocess.CompletedProcess(cmd_list, 0, stdout='{"streams": [{}]}', stderr="")
                return subprocess.CompletedProcess(
                    cmd_list,
                    0,
                    stdout=json.dumps({"streams": [{"nb_read_packets": str(packet_count)}]}),
                    stderr="",
                )
            if probe_rc != 0:
                return subprocess.CompletedProcess(cmd_list, probe_rc, stdout="", stderr=probe_stderr)
            return subprocess.CompletedProcess(cmd_list, 0, stdout=json.dumps(payload), stderr="")
        # FFmpeg invocation
        if ffmpeg_rc == 0 and write_output_bytes:
            Path(cmd_list[-1]).write_bytes(write_output_bytes)
        return subprocess.CompletedProcess(cmd_list, ffmpeg_rc, stdout="", stderr=ffmpeg_stderr)

    return _fake_run


class TestVideoHelpersAndValidation(unittest.TestCase):
    def test_parse_rational_rate(self) -> None:
        self.assertAlmostEqual(parse_rational_rate("30/1"), 30.0)
        self.assertAlmostEqual(parse_rational_rate("24000/1001"), 24000 / 1001, places=5)
        self.assertAlmostEqual(parse_rational_rate("24"), 24.0)
        for bad in (None, "", "N/A", "0/0", "-30/1", "30/0", "bad", True):
            self.assertIsNone(parse_rational_rate(bad))

    def test_source_frame_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Missing manifest
            with self.assertRaises(SourceFrameError):
                load_and_verify_source_frames(root / "nonexistent")

            # Failed status manifest
            lesson_out = _create_valid_frame_render(root)
            mf_path = lesson_out / "render_manifest.json"
            data = json.loads(mf_path.read_text(encoding="utf-8"))
            data["status"] = "failed"
            write_manifest_atomic(mf_path, data)
            with self.assertRaises(SourceFrameError):
                load_and_verify_source_frames(lesson_out)

            # Status succeeded, but missing a frame on disk
            data["status"] = "succeeded"
            write_manifest_atomic(mf_path, data)
            (lesson_out / "frames" / "frame_00003.jpg").unlink()
            with self.assertRaises(SourceFrameError):
                load_and_verify_source_frames(lesson_out)

    def test_resolve_encoding_settings_defaults_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lesson_out = _create_valid_frame_render(
                Path(tmp),
                config_video_overrides={"codec": "libx265", "crf": 22, "preset": "slow"},
            )
            mf, _, _ = load_and_verify_source_frames(lesson_out)
            settings = resolve_encoding_settings(mf)
            self.assertEqual(settings.codec, "libx265")
            self.assertEqual(settings.crf, 22)
            self.assertEqual(settings.preset, "slow")
            self.assertEqual(settings.pixel_format, "yuv420p")

            override = resolve_encoding_settings(mf, codec="libx264", crf=16, preset="fast")
            self.assertEqual((override.codec, override.crf, override.preset), ("libx264", 16, "fast"))

            with self.assertRaises(VideoConfigError):
                resolve_encoding_settings(mf, codec="mpeg4")
            with self.assertRaises(VideoConfigError):
                resolve_encoding_settings(mf, preset="turbo")
            with self.assertRaises(VideoConfigError):
                resolve_encoding_settings(mf, pixel_format="rgb24")
            with self.assertRaises(VideoConfigError):
                resolve_encoding_settings(mf, crf=52)

            odd_mf = dict(mf)
            odd_mf["resolution"] = {"width": 321, "height": 180}
            with self.assertRaises(VideoConfigError):
                resolve_encoding_settings(odd_mf, pixel_format="yuv420p")

    def test_ffprobe_validation_rejects_bad_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "out.mp4"
            video_path.write_bytes(b"corrupt")

            cases = [
                ("corrupt_mp4", {"probe_rc": 1, "probe_stderr": "Invalid data found"}, "invalid data"),
                ("wrong_container", {"probe_json": _probe_payload(format_name="matroska,webm")}, "container"),
                ("wrong_codec", {"probe_json": _probe_payload(codec_name="vp9")}, "codec"),
                ("wrong_resolution", {"probe_json": _probe_payload(width=640, height=360)}, "resolution"),
                ("wrong_pix_fmt", {"probe_json": _probe_payload(pix_fmt="yuv444p")}, "pixel format"),
                ("wrong_fps", {"probe_json": _probe_payload(avg_frame_rate="24/1", r_frame_rate="24/1")}, "frame rate"),
                ("vfr_divergence", {"probe_json": _probe_payload(avg_frame_rate="2/1", r_frame_rate="30/1")}, "variable"),
                ("missing_fps", {"probe_json": _probe_payload(avg_frame_rate="0/0", r_frame_rate="N/A")}, "unavailable"),
                ("wrong_duration", {"probe_json": _probe_payload(duration="5.000000")}, "duration"),
                ("wrong_frame_count", {"probe_json": _probe_payload(nb_frames="5")}, "frame count"),
                ("no_video_stream", {"probe_json": _probe_payload(include_video_stream=False)}, "no video stream"),
            ]
            for name, mock_kwargs, expected_text in cases:
                with self.subTest(case=name):
                    fake_run = _make_mock_subprocess_run(**mock_kwargs)
                    with mock.patch("pipeline.video.ffprobe.resolve_binary", return_value="/usr/bin/ffprobe"), \
                         mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                        res = validate_video_file(
                            video_path,
                            expected_width=320,
                            expected_height=180,
                            expected_fps=2,
                            expected_frame_count=6,
                            expected_duration=3.0,
                        )
                    self.assertFalse(res.valid)
                    self.assertIn(expected_text, " ".join(res.errors).lower())

    def test_ffprobe_frame_count_fallback_and_unavailable_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "out.mp4"
            video_path.write_bytes(b"mp4-bytes")

            # Fallback nb_read_packets matches
            with mock.patch("pipeline.video.ffprobe.resolve_binary", return_value="/usr/bin/ffprobe"), \
                 mock.patch(
                     "pipeline.video.ffprobe.subprocess.run",
                     side_effect=_make_mock_subprocess_run(
                         probe_json=_probe_payload(nb_frames=None),
                         packet_count=6,
                     ),
                 ):
                res = validate_video_file(
                    video_path, expected_width=320, expected_height=180,
                    expected_fps=2, expected_frame_count=6, expected_duration=3.0,
                )
            self.assertTrue(res.valid)
            self.assertEqual(res.actual["frame_count"], 6)
            self.assertEqual(res.actual["frame_count_source"], "nb_read_packets")

            # Neither nb_frames nor nb_read_packets available: explicit warning + derived check passes
            with mock.patch("pipeline.video.ffprobe.resolve_binary", return_value="/usr/bin/ffprobe"), \
                 mock.patch(
                     "pipeline.video.ffprobe.subprocess.run",
                     side_effect=_make_mock_subprocess_run(
                         probe_json=_probe_payload(nb_frames=None),
                         packet_count=None,
                     ),
                 ):
                res_warn = validate_video_file(
                    video_path, expected_width=320, expected_height=180,
                    expected_fps=2, expected_frame_count=6, expected_duration=3.0,
                )
            self.assertTrue(res_warn.valid)
            self.assertTrue(any("FRAME_COUNT_UNAVAILABLE" in w for w in res_warn.warnings))

            # Unavailable count with inconsistent duration fails
            with mock.patch("pipeline.video.ffprobe.resolve_binary", return_value="/usr/bin/ffprobe"), \
                 mock.patch(
                     "pipeline.video.ffprobe.subprocess.run",
                     side_effect=_make_mock_subprocess_run(
                         probe_json=_probe_payload(nb_frames=None, duration="9.0"),
                         packet_count=None,
                     ),
                 ):
                res_bad = validate_video_file(
                    video_path, expected_width=320, expected_height=180,
                    expected_fps=2, expected_frame_count=6, expected_duration=3.0,
                )
            self.assertFalse(res_bad.valid)
            self.assertFalse(res_bad.checks["frame_count"])

    def test_missing_ffprobe_raises_when_called_directly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "out.mp4"
            video_path.write_bytes(b"mp4")
            with mock.patch("pipeline.video.ffprobe.shutil.which", return_value=None):
                with self.assertRaises(FFprobeNotFoundError):
                    validate_video_file(
                        video_path, expected_width=320, expected_height=180,
                        expected_fps=2, expected_frame_count=6, expected_duration=3.0,
                    )


class TestVideoAssemblerAndAtomicPromotion(unittest.TestCase):
    def _mock_resolve(self, name: str, **_kwargs) -> str:
        return f"/usr/bin/{name}"

    def test_successful_assembly_command_atomic_promote_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lesson_out = _create_valid_frame_render(Path(tmp), lesson_id="demo-vid", fps=2, frame_count=6)
            captured: List[List[str]] = []
            fake_run = _make_mock_subprocess_run(captured_commands=captured)
            orig_render_manifest = (lesson_out / "render_manifest.json").read_text(encoding="utf-8")

            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=fake_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run), \
                 mock.patch("pipeline.video.assembler.os.replace", wraps=os.replace) as rep:
                manifest = assemble_video(lesson_out)

            self.assertEqual(manifest.status, "succeeded")
            self.assertEqual(manifest.assembly_status, "succeeded")
            self.assertEqual(manifest.validation_status, "succeeded")
            self.assertTrue(manifest.promoted)
            self.assertFalse(manifest.preserved_existing_output)
            self.assertEqual(rep.call_count, 2)
            replaced_targets = {Path(call.args[1]).name for call in rep.call_args_list}
            self.assertEqual(replaced_targets, {"demo-vid.mp4", "video_manifest.json"})

            final_mp4 = lesson_out / "demo-vid.mp4"
            self.assertTrue(final_mp4.is_file())
            self.assertEqual(final_mp4.read_bytes(), b"fake-mp4-data")
            self.assertEqual([p for p in lesson_out.iterdir() if ".tmp." in p.name], [])

            ffmpeg_cmds = [c for c in captured if "ffmpeg" in c[0] and "-version" not in c]
            self.assertEqual(len(ffmpeg_cmds), 1)
            cmd = ffmpeg_cmds[0]
            self.assertIn("-start_number", cmd)
            self.assertIn("-framerate", cmd)
            self.assertIn("-frames:v", cmd)
            self.assertIn("-vsync", cmd)
            self.assertIn("-an", cmd)
            self.assertIn("+faststart", cmd)
            self.assertIn(".tmp.", cmd[-1])  # wrote to sibling temp path

            vm_path = lesson_out / "video_manifest.json"
            self.assertTrue(vm_path.is_file())
            disk = json.loads(vm_path.read_text(encoding="utf-8"))
            self.assertEqual(disk["status"], "succeeded")
            self.assertEqual(disk["lesson_id"], "demo-vid")
            self.assertEqual(disk["actual_frame_count"], 6)
            self.assertEqual(disk["actual_codec"], "h264")
            self.assertEqual(disk["last_attempt"]["status"], "succeeded")
            self.assertEqual(disk["last_attempt"]["assembly_status"], "succeeded")
            self.assertEqual(disk["last_attempt"]["validation_status"], "succeeded")
            self.assertTrue(disk["last_attempt"]["promoted"])
            self.assertIsNone(disk["last_attempt"]["error"])
            self.assertEqual(disk["last_attempt"]["candidate_probe"]["width"], 320)
            self.assertTrue(disk["current_output"]["exists"])
            self.assertEqual(disk["current_output"]["origin"], "promoted_by_last_attempt")
            self.assertTrue(disk["current_output"]["promoted_by_last_attempt"])
            self.assertFalse(disk["current_output"]["preserved_from_previous_attempt"])
            self.assertTrue(disk["current_output"]["verified"])
            self.assertEqual(disk["current_output"]["file_size_bytes"], len(b"fake-mp4-data"))
            self.assertEqual(disk["current_output"]["probe"]["codec_name"], "h264")
            self.assertIsNone(disk["current_output"]["probe_error"])
            self.assertEqual((lesson_out / "logs" / "ffmpeg.log").is_file(), True)
            self.assertEqual((lesson_out / "logs" / "video.log").is_file(), True)
            # Stage 4.1 render_manifest.json untouched
            self.assertEqual((lesson_out / "render_manifest.json").read_text(encoding="utf-8"), orig_render_manifest)

    def test_missing_ffmpeg_preserves_existing_output_and_records_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lesson_out = _create_valid_frame_render(Path(tmp), lesson_id="keep-mp4")
            existing = lesson_out / "keep-mp4.mp4"
            existing.write_bytes(b"good-existing-video")

            def _missing_ffmpeg(name: str, **_kwargs) -> str:
                if name == "ffmpeg":
                    raise FFmpegNotFoundError("ffmpeg missing")
                return "/usr/bin/ffprobe"

            # Case A: FFmpeg missing, FFprobe available -> preserved MP4 is verified
            probe_run = _make_mock_subprocess_run()
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_missing_ffmpeg), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=probe_run):
                manifest = assemble_video(lesson_out)

            self.assertEqual(manifest.status, "failed")
            self.assertFalse(manifest.promoted)
            self.assertTrue(manifest.preserved_existing_output)
            self.assertEqual(existing.read_bytes(), b"good-existing-video")
            self.assertIn("ffmpeg missing", manifest.error or "")
            self.assertEqual(manifest.last_attempt["status"], "failed")
            self.assertIsNone(manifest.last_attempt["candidate_probe"])
            self.assertTrue(manifest.current_output["exists"])
            self.assertEqual(manifest.current_output["origin"], "preserved_from_previous_attempt")
            self.assertTrue(manifest.current_output["preserved_from_previous_attempt"])
            self.assertFalse(manifest.current_output["promoted_by_last_attempt"])
            self.assertEqual(manifest.current_output["file_size_bytes"], len(b"good-existing-video"))
            self.assertTrue(manifest.current_output["verified"])
            self.assertEqual(manifest.current_output["probe"]["width"], 320)
            self.assertEqual(manifest.actual_resolution, {"width": 320, "height": 180})

            # Case B: FFmpeg missing AND FFprobe unavailable -> preserved MP4 unverified with probe_error
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_missing_ffmpeg), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=FFprobeNotFoundError("ffprobe unavailable")):
                manifest_unverified = assemble_video(lesson_out)

            self.assertEqual(manifest_unverified.status, "failed")
            self.assertTrue(manifest_unverified.preserved_existing_output)
            self.assertFalse(manifest_unverified.current_output["verified"])
            self.assertIsNone(manifest_unverified.current_output["probe"])
            self.assertIn("ffprobe unavailable", manifest_unverified.current_output["probe_error"] or "")
            self.assertIsNone(manifest_unverified.probe)
            self.assertIsNone(manifest_unverified.actual_resolution)

    def test_ffmpeg_failure_and_validation_failure_preserve_existing_mp4_and_cleanup_temp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lesson_out = _create_valid_frame_render(Path(tmp), lesson_id="preserve-vid")
            existing = lesson_out / "preserve-vid.mp4"
            existing.write_bytes(b"original-valid-mp4")

            # 1. FFmpeg exits nonzero -> preserved MP4 probed cleanly, candidate_probe is None
            fail_run = _make_mock_subprocess_run(ffmpeg_rc=1, ffmpeg_stderr="encoder error boom")
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=fail_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fail_run):
                m1 = assemble_video(lesson_out)

            self.assertEqual(m1.status, "failed")
            self.assertEqual(m1.assembly_status, "failed")
            self.assertTrue(m1.preserved_existing_output)
            self.assertEqual(existing.read_bytes(), b"original-valid-mp4")
            self.assertIn("encoder error boom", m1.error or "")
            self.assertIn("encoder error boom", (lesson_out / "logs" / "ffmpeg.log").read_text(encoding="utf-8"))
            self.assertEqual([p for p in lesson_out.iterdir() if ".tmp." in p.name], [])
            self.assertEqual(m1.last_attempt["status"], "failed")
            self.assertEqual(m1.last_attempt["validation_status"], "skipped")
            self.assertIsNone(m1.last_attempt["candidate_probe"])
            self.assertEqual(m1.current_output["origin"], "preserved_from_previous_attempt")
            self.assertTrue(m1.current_output["verified"])
            self.assertEqual(m1.current_output["file_size_bytes"], len(b"original-valid-mp4"))
            self.assertEqual(m1.current_output["probe"]["width"], 320)
            self.assertEqual(m1.probe["codec_name"], "h264")

            # 2. FFmpeg succeeds, FFprobe rejects temporary candidate (100x100 vp9),
            #    while preserved final MP4 is genuinely 320x180 h264 -> metadata MUST NOT mix!
            candidate_payload = _probe_payload(width=100, height=100, codec_name="vp9", nb_frames="2")
            preserved_payload = _probe_payload(width=320, height=180, codec_name="h264", nb_frames="6")

            def _path_aware_run(cmd, *args, **kwargs):
                cmd_list = [str(c) for c in cmd]
                exe = Path(cmd_list[0]).name.lower()
                if exe in ("git", "git.exe"):
                    return subprocess.CompletedProcess(cmd_list, 0, stdout="deadbeef\n", stderr="")
                if "-version" in cmd_list:
                    return subprocess.CompletedProcess(cmd_list, 0, stdout="mock version 1.0\n", stderr="")
                if "ffprobe" in exe:
                    target = cmd_list[-1]
                    chosen = candidate_payload if ".tmp." in target else preserved_payload
                    return subprocess.CompletedProcess(cmd_list, 0, stdout=json.dumps(chosen), stderr="")
                Path(cmd_list[-1]).write_bytes(b"bad-candidate-bytes")
                return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=_path_aware_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=_path_aware_run):
                m2 = assemble_video(lesson_out)

            self.assertEqual(m2.status, "failed")
            self.assertEqual(m2.assembly_status, "succeeded")
            self.assertEqual(m2.validation_status, "failed")
            self.assertFalse(m2.promoted)
            self.assertTrue(m2.preserved_existing_output)
            self.assertEqual(existing.read_bytes(), b"original-valid-mp4")
            self.assertEqual([p for p in lesson_out.iterdir() if ".tmp." in p.name], [])

            # Candidate diagnostics live strictly in last_attempt
            self.assertEqual(m2.last_attempt["status"], "failed")
            self.assertEqual(m2.last_attempt["validation_status"], "failed")
            self.assertEqual(m2.last_attempt["candidate_probe"]["width"], 100)
            self.assertEqual(m2.last_attempt["candidate_probe"]["codec_name"], "vp9")
            # current_output and top-level actual_* / probe strictly reflect the preserved MP4
            self.assertTrue(m2.current_output["exists"])
            self.assertEqual(m2.current_output["origin"], "preserved_from_previous_attempt")
            self.assertTrue(m2.current_output["verified"])
            self.assertEqual(m2.current_output["file_size_bytes"], len(b"original-valid-mp4"))
            self.assertEqual(m2.current_output["probe"]["width"], 320)
            self.assertEqual(m2.current_output["probe"]["codec_name"], "h264")
            self.assertEqual(m2.current_output["probe"]["frame_count"], 6)
            self.assertEqual(m2.actual_resolution, {"width": 320, "height": 180})
            self.assertEqual(m2.actual_codec, "h264")
            self.assertEqual(m2.probe["width"], 320)

    def test_validation_failure_without_existing_mp4_reports_no_current_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lesson_out = _create_valid_frame_render(Path(tmp), lesson_id="no-prior-vid")
            bad_probe_run = _make_mock_subprocess_run(probe_json=_probe_payload(width=100, height=100))
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=self._mock_resolve), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=bad_probe_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=bad_probe_run):
                manifest = assemble_video(lesson_out)

            self.assertEqual(manifest.status, "failed")
            self.assertEqual(manifest.last_attempt["candidate_probe"]["width"], 100)
            self.assertFalse(manifest.current_output["exists"])
            self.assertEqual(manifest.current_output["origin"], "none")
            self.assertEqual(manifest.current_output["file_size_bytes"], 0)
            self.assertFalse(manifest.current_output["verified"])
            self.assertIsNone(manifest.current_output["probe"])
            self.assertIsNone(manifest.probe)
            self.assertIsNone(manifest.actual_resolution)
            self.assertEqual(manifest.file_size_bytes, 0)

    def test_missing_ffprobe_during_assembly_preserves_existing_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lesson_out = _create_valid_frame_render(Path(tmp), lesson_id="no-probe")
            existing = lesson_out / "no-probe.mp4"
            existing.write_bytes(b"still-safe")

            def _missing_probe(name: str, **_kwargs) -> str:
                if name == "ffprobe":
                    raise FFprobeNotFoundError("ffprobe missing")
                return "/usr/bin/ffmpeg"

            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_missing_probe), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_missing_probe):
                manifest = assemble_video(lesson_out)

            self.assertEqual(manifest.status, "failed")
            self.assertTrue(manifest.preserved_existing_output)
            self.assertEqual(existing.read_bytes(), b"still-safe")
            self.assertIn("ffprobe missing", manifest.error or "")
            self.assertEqual(manifest.last_attempt["status"], "failed")
            self.assertIsNone(manifest.last_attempt["candidate_probe"])
            self.assertTrue(manifest.current_output["exists"])
            self.assertEqual(manifest.current_output["origin"], "preserved_from_previous_attempt")
            self.assertFalse(manifest.current_output["verified"])
            self.assertIsNone(manifest.current_output["probe"])
            self.assertIn("ffprobe missing", manifest.current_output["probe_error"] or "")
            self.assertIsNone(manifest.probe)


class TestVideoCLI(unittest.TestCase):
    def test_assemble_cli_exit_codes_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Missing source -> exit 2
            code_missing = assemble_cli_main([str(root / "missing")])
            self.assertEqual(code_missing, 2)

            # Invalid CRF -> SystemExit(2)
            with self.assertRaises(SystemExit) as ctx:
                assemble_cli_main([str(root), "--crf", "99"])
            self.assertEqual(ctx.exception.code, 2)

            # Valid assembly + validate-only with mocks
            lesson_out = _create_valid_frame_render(root, lesson_id="cli-vid")
            fake_run = _make_mock_subprocess_run()
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=lambda n, **_: f"/usr/bin/{n}"), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=lambda n, **_: f"/usr/bin/{n}"), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=fake_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = assemble_cli_main([str(lesson_out), "--json"])
                self.assertEqual(rc, 0)
                self.assertEqual(json.loads(buf.getvalue())["status"], "succeeded")

                val_buf = io.StringIO()
                with mock.patch("sys.stdout", val_buf):
                    val_rc = assemble_cli_main([str(lesson_out), "--validate-only", "--json"])
                self.assertEqual(val_rc, 0)
                self.assertTrue(json.loads(val_buf.getvalue())["valid"])

    def test_render_cli_stage42_flags_and_mutual_exclusivity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lesson_out = _create_valid_frame_render(root, lesson_id="combo-vid")
            cfg_path = root / "configs" / "combo-vid" / "lesson.config.json"
            orig_manifest = (lesson_out / "render_manifest.json").read_text(encoding="utf-8")

            # Mutually exclusive flags must fail with exit 2 and NOT clobber render_manifest.json
            with self.assertRaises(SystemExit) as ctx:
                render_cli_main([str(cfg_path), "--output-dir", str(root), "--assemble-only", "--validate-video"])
            self.assertEqual(ctx.exception.code, 2)
            self.assertEqual((lesson_out / "render_manifest.json").read_text(encoding="utf-8"), orig_manifest)

            # --assemble-only skips browser rendering
            fake_run = _make_mock_subprocess_run()
            with mock.patch("pipeline.render.render_lesson") as mock_render, \
                 mock.patch("pipeline.video.assembler.resolve_binary", side_effect=lambda n, **_: f"/usr/bin/{n}"), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=lambda n, **_: f"/usr/bin/{n}"), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=fake_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    rc = render_cli_main([str(cfg_path), "--output-dir", str(root), "--assemble-only", "--json"])
                mock_render.assert_not_called()
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["status"], "succeeded")


_HAS_REAL_FFMPEG = (
    (bool(os.environ.get("MATHPRO_FFMPEG_BINARY")) or shutil.which("ffmpeg") is not None)
    and (bool(os.environ.get("MATHPRO_FFPROBE_BINARY")) or shutil.which("ffprobe") is not None)
)


@unittest.skipUnless(
    _HAS_REAL_FFMPEG,
    "FFmpeg and FFprobe not found on PATH (or via MATHPRO_FFMPEG_BINARY / MATHPRO_FFPROBE_BINARY).",
)
class TestVideoAssemblyRealFFmpegIntegration(unittest.TestCase):
    def test_real_ffmpeg_assemble_validate_and_preserve_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lesson_out = _create_valid_frame_render(
                Path(tmp),
                lesson_id="real-ffmpeg-test",
                width=320,
                height=180,
                fps=2,
                frame_count=6,
                capture_format="jpg",
            )
            manifest = assemble_video(lesson_out, crf=20, preset="ultrafast")
            self.assertEqual(manifest.status, "succeeded", msg=f"Assembly failed: {manifest.error}")
            self.assertTrue(manifest.promoted)
            self.assertGreater(manifest.file_size_bytes, 0)
            self.assertEqual(manifest.actual_codec, "h264")
            self.assertEqual(manifest.actual_pixel_format, "yuv420p")
            self.assertEqual(manifest.actual_resolution, {"width": 320, "height": 180})
            self.assertEqual(manifest.actual_frame_count, 6)
            self.assertEqual(manifest.last_attempt["status"], "succeeded")
            self.assertEqual(manifest.current_output["origin"], "promoted_by_last_attempt")
            self.assertTrue(manifest.current_output["verified"])

            val = validate_existing_video(lesson_out)
            self.assertTrue(val.valid, msg=f"Validation errors: {val.errors}")

            # Verify preservation and real FFprobe re-verification when re-assembly fails validation
            final_mp4 = lesson_out / "real-ffmpeg-test.mp4"
            original_bytes = final_mp4.read_bytes()
            with mock.patch("pipeline.video.assembler.validate_video_file") as bad_val:
                bad_val.return_value.valid = False
                bad_val.return_value.errors = ["forced validation mismatch"]
                bad_val.return_value.ffprobe_version = manifest.ffprobe_version
                bad_val.return_value.actual = {"width": 999, "height": 999, "codec_name": "vp9"}
                bad_val.return_value.to_dict.return_value = {"valid": False, "errors": ["forced validation mismatch"]}
                failed = assemble_video(lesson_out, crf=22, preset="ultrafast")

            self.assertEqual(failed.status, "failed")
            self.assertEqual(failed.last_attempt["status"], "failed")
            self.assertEqual(failed.last_attempt["candidate_probe"]["width"], 999)
            self.assertTrue(failed.preserved_existing_output)
            self.assertEqual(failed.current_output["origin"], "preserved_from_previous_attempt")
            self.assertTrue(failed.current_output["verified"])
            self.assertEqual(failed.current_output["file_size_bytes"], len(original_bytes))
            self.assertEqual(failed.current_output["probe"]["width"], 320)
            self.assertEqual(failed.current_output["probe"]["codec_name"], "h264")
            self.assertEqual(failed.current_output["probe"]["frame_count"], 6)
            self.assertEqual(failed.actual_resolution, {"width": 320, "height": 180})
            self.assertEqual(failed.actual_codec, "h264")
            self.assertEqual(final_mp4.read_bytes(), original_bytes)


if __name__ == "__main__":
    unittest.main()
