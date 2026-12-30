"""Unit and optional real-FFmpeg integration tests for Stage 4.3.2 BGM and SFX mixing."""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from PIL import Image

from pipeline.assemble import main as assemble_cli_main
from pipeline.config_loader import load_and_validate_lesson
from pipeline.renderer.frame_renderer import write_manifest_atomic
from pipeline.renderer.frame_scheduler import frame_filename
from pipeline.video.assembler import assemble_video, build_ffmpeg_command, validate_existing_video
from pipeline.video.audio_tracks import (
    MASTER_LIMITER_LIMIT,
    MASTER_MIX_MULTI_BUS_POLICY,
    MASTER_MIX_SINGLE_BUS_POLICY,
    BgmSfxError,
    build_master_audio_filter_complex,
    load_and_validate_bgm_and_sfx,
)
from pipeline.video.models import AudioEncodingSettings, NarrationClipSpec, VideoEncodingSettings


def _write_wav(
    path: Path,
    duration_sec: float,
    *,
    sample_rate: int = 48000,
    channels: int = 2,
    freq_hz: float = 440.0,
    amplitude: float = 0.5,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(round(duration_sec * sample_rate))
    buf = bytearray()
    for i in range(n_samples):
        val = math.sin(2.0 * math.pi * freq_hz * (i / sample_rate)) * amplitude
        sample = int(max(-1.0, min(1.0, val)) * 32767)
        for _ in range(channels):
            buf.extend(struct.pack("<h", sample))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))
    return path


def _create_fixture(
    root: Path,
    *,
    lesson_id: str = "bgm-sfx-lesson",
    width: int = 320,
    height: int = 180,
    fps: int = 2,
    frame_count: int = 6,
    narration: Optional[List[Dict[str, Any]]] = None,
    bgm: Any = None,
    sfx: Optional[List[Dict[str, Any]]] = None,
) -> tuple[Path, Path]:
    duration = frame_count / float(fps)
    lesson_out = root / lesson_id
    frames_dir = lesson_out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(frame_count):
        color = ((idx * 35) % 255, (idx * 65 + 20) % 255, (idx * 95 + 50) % 255)
        Image.new("RGB", (width, height), color).save(
            frames_dir / frame_filename(idx, "jpg"), format="JPEG"
        )

    cfg_dir = root / "configs" / lesson_id
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "schemaVersion": "1.0",
        "id": lesson_id,
        "title": "BGM and SFX Lesson",
        "subject": "mathematics",
        "video": {
            "width": width,
            "height": height,
            "fps": fps,
            "duration": duration,
            "codec": "libx264",
            "pixelFormat": "yuv420p",
            "crf": 20,
            "preset": "ultrafast",
            "audioCodec": "aac",
            "audioSampleRate": 48000,
            "audioBitrate": "192k",
        },
        "scenes": [
            {"id": "s1", "start": 0.0, "duration": duration, "components": [], "animations": []}
        ],
        "audio": {
            "narration": narration if narration is not None else [],
            "bgm": bgm,
            "sfx": sfx if sfx is not None else [],
        },
    }
    cfg_path = cfg_dir / "lesson.config.json"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8", newline="\n")

    manifest = {
        "lesson_id": lesson_id,
        "config_path": str(cfg_path),
        "player_html": "index.html",
        "fps": fps,
        "duration": duration,
        "total_expected_frames": frame_count,
        "resolution": {"width": width, "height": height},
        "capture_format": "jpg",
        "quality": 92,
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
    return lesson_out, cfg_path


def _mock_probe_factory(durations: Optional[Dict[str, str]] = None, fail_names: Optional[set[str]] = None):
    dmap = dict(durations or {})
    fails = set(fail_names or set())

    def _run(cmd, *args, **kwargs):
        cmd_list = [str(c) for c in cmd]
        exe = Path(cmd_list[0]).name.lower()
        if exe in ("git", "git.exe"):
            return subprocess.CompletedProcess(cmd_list, 0, stdout="deadbeef\n", stderr="")
        if "-version" in cmd_list:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{exe} mock 1.0\n", stderr="")
        target_name = Path(cmd_list[-1]).name
        if target_name in fails:
            return subprocess.CompletedProcess(cmd_list, 1, stdout="", stderr="corrupt audio")
        dur = dmap.get(target_name, "1.000000")
        payload = {
            "format": {"format_name": "wav", "duration": dur},
            "streams": [
                {
                    "codec_type": "audio",
                    "codec_name": "pcm_s16le",
                    "sample_rate": "48000",
                    "channels": 2,
                    "channel_layout": "stereo",
                    "duration": dur,
                }
            ],
        }
        return subprocess.CompletedProcess(cmd_list, 0, stdout=json.dumps(payload), stderr="")

    return _run


def _resolve_mock(name: str, **_kwargs) -> str:
    return f"/usr/bin/{name}"


class TestBgmSfxValidationAndPlanning(unittest.TestCase):
    def test_schema_accepts_bgm_object_array_sfx_fields_and_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_wav(root / "audio" / "bgm1.wav", 1.0)
            _write_wav(root / "audio" / "bgm2.wav", 1.0)
            _write_wav(root / "audio" / "sfx1.wav", 0.4)

            _, cfg_path = _create_fixture(
                root,
                lesson_id="schema-ok",
                bgm=[
                    {"id": "b1", "file": "audio/bgm1.wav", "start": 0, "end": 1.5, "volume": 0.2, "fadeIn": 0.2, "fadeOut": 0.2, "loop": True},
                    {"id": "b2", "file": "audio/bgm2.wav", "start": 1.5, "end": 3.0, "volumeDb": -12, "loop": False},
                ],
                sfx=[
                    {"id": "fx1", "sceneId": "s1", "file": "audio/sfx1.wav", "start": 0.5, "volume": 0.5, "fadeIn": 0.05, "fadeOut": 0.1}
                ],
            )
            # Copy wavs under cfg_dir for schema validator's lesson_dir check
            for name in ("bgm1.wav", "bgm2.wav", "sfx1.wav"):
                _write_wav(cfg_path.parent / "audio" / name, 1.0)
            _, report = load_and_validate_lesson(cfg_path)
            self.assertTrue(report.is_valid, msg=f"Unexpected errors: {report.errors}")

            # Path traversal inside BGM array rejected
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["audio"]["bgm"][0]["file"] = "../../outside.wav"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            _, bad_report = load_and_validate_lesson(cfg_path)
            self.assertFalse(bad_report.is_valid)
            self.assertIn("audio.bgm[0].file", {e.path for e in bad_report.errors if e.code == "PATH_TRAVERSAL"})

    def test_bgm_loop_trim_and_single_object_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, cfg_path = _create_fixture(
                root,
                bgm={"file": "audio/short.wav", "start": 0.0, "loop": True, "fadeIn": 0.2, "fadeOut": 0.3, "volume": 0.2},
            )
            _write_wav(cfg_path.parent / "audio" / "short.wav", 0.5)
            fm = {"config_path": str(cfg_path)}
            with mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=_mock_probe_factory({"short.wav": "0.500000"})):
                plan = load_and_validate_bgm_and_sfx(fm, expected_duration=3.0, sample_rate=48000)

            track = plan["bgm"]["tracks"][0]
            self.assertEqual(track.id, "bgm")
            self.assertTrue(track.loop)
            self.assertTrue(track.loops_applied)
            self.assertAlmostEqual(track.effective_end, 3.0)
            self.assertEqual(track.active_samples, 144000)

            # loop=False with short file stops at actual duration
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["audio"]["bgm"]["loop"] = False
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            with mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=_mock_probe_factory({"short.wav": "0.500000"})):
                plan_noloop = load_and_validate_bgm_and_sfx(fm, expected_duration=3.0, sample_rate=48000)
            t2 = plan_noloop["bgm"]["tracks"][0]
            self.assertFalse(t2.loops_applied)
            self.assertAlmostEqual(t2.effective_end, 0.5)

            # File longer than configured end is trimmed
            cfg["audio"]["bgm"]["end"] = 1.2
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            with mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=_mock_probe_factory({"short.wav": "5.000000"})):
                plan_trim = load_and_validate_bgm_and_sfx(fm, expected_duration=3.0, sample_rate=48000)
            t3 = plan_trim["bgm"]["tracks"][0]
            self.assertFalse(t3.loops_applied)
            self.assertAlmostEqual(t3.effective_end, 1.2)

    def test_rejects_invalid_bgm_and_sfx_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("both_volume_fields", {"file": "audio/a.wav", "volume": 0.2, "volumeDb": -10}, None),
                ("volume_gt_1", {"file": "audio/a.wav", "volume": 1.5}, None),
                ("volume_neg", {"file": "audio/a.wav", "volume": -0.1}, None),
                ("volume_db_pos", {"file": "audio/a.wav", "volumeDb": 3.0}, None),
                ("start_past_end", {"file": "audio/a.wav", "start": 3.0}, None),
                ("end_before_start", {"file": "audio/a.wav", "start": 1.5, "end": 1.0}, None),
                ("end_exceeds_video", {"file": "audio/a.wav", "start": 0.0, "end": 4.0}, None),
                ("fade_exceeds_active", {"file": "audio/a.wav", "start": 0.0, "end": 1.0, "fadeIn": 0.7, "fadeOut": 0.5}, None),
                ("negative_fade", {"file": "audio/a.wav", "fadeIn": -0.2}, None),
                ("dup_bgm_id", [{"id": "dup", "file": "audio/a.wav"}, {"id": "dup", "file": "audio/a.wav"}], None),
                ("missing_bgm", {"file": "audio/missing.wav"}, None),
                ("traversal_bgm", {"file": "../../escape.wav"}, None),
                ("dup_sfx_id", None, [{"id": "x", "file": "audio/a.wav", "start": 0.1}, {"id": "x", "file": "audio/a.wav", "start": 0.5}]),
                ("sfx_traversal", None, [{"id": "x", "file": "../../escape.wav", "start": 0.1}]),
                ("sfx_missing", None, [{"id": "x", "file": "audio/missing.wav", "start": 0.1}]),
                ("sfx_bad_fade", None, [{"id": "x", "file": "audio/a.wav", "start": 0.1, "fadeOut": 2.0}]),
            ]
            for label, bgm_cfg, sfx_cfg in cases:
                with self.subTest(case=label):
                    _, cfg_path = _create_fixture(root, lesson_id=label, bgm=bgm_cfg, sfx=sfx_cfg)
                    _write_wav(cfg_path.parent / "audio" / "a.wav", 1.0)
                    with mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                         mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=_mock_probe_factory({"a.wav": "1.000000"})):
                        with self.assertRaises(BgmSfxError):
                            load_and_validate_bgm_and_sfx(
                                {"config_path": str(cfg_path)},
                                expected_duration=3.0,
                                sample_rate=48000,
                            )

    def test_corrupt_bgm_and_sfx_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, cfg_path = _create_fixture(root, lesson_id="corrupt-bgm", bgm={"file": "audio/bad.wav"})
            (cfg_path.parent / "audio").mkdir(parents=True, exist_ok=True)
            (cfg_path.parent / "audio" / "bad.wav").write_bytes(b"garbage")
            with mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=_mock_probe_factory(fail_names={"bad.wav"})):
                with self.assertRaises(BgmSfxError):
                    load_and_validate_bgm_and_sfx(
                        {"config_path": str(cfg_path)}, expected_duration=3.0, sample_rate=48000
                    )

    def test_filter_graph_preserves_narration_and_applies_stream_loop(self) -> None:
        narr = NarrationClipSpec(
            id="n1", scene_id="s1", file="audio/n1.wav", resolved_path=Path("audio/n1.wav"),
            start=0.5, start_samples=24000, actual_duration=0.7, end=1.2,
            declared_duration=None, max_duration=None, text=None,
            source_codec="pcm_s16le", source_sample_rate=48000, source_channels=1,
        )
        # Narration-only stays single-bus without alimiter
        g_narr, m_narr = build_master_audio_filter_complex(
            narration_clips=[narr], sample_rate=48000, total_samples=144000
        )
        self.assertEqual(m_narr["policy"], MASTER_MIX_SINGLE_BUS_POLICY)
        self.assertFalse(m_narr["limiter_applied"])
        self.assertNotIn("alimiter", g_narr)

        # Multi-bus sums at unity and adds transparent peak limiter
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, cfg_path = _create_fixture(
                root,
                bgm={"id": "b1", "file": "audio/b.wav", "start": 0.0, "volume": 0.15, "loop": True, "fadeIn": 0.2, "fadeOut": 0.2},
                sfx=[
                    {"id": "x1", "file": "audio/x1.wav", "start": 0.4, "volume": 0.6},
                    {"id": "x2", "file": "audio/x2.wav", "start": 0.6, "volume": 0.6},
                ],
            )
            _write_wav(cfg_path.parent / "audio" / "b.wav", 0.5)
            _write_wav(cfg_path.parent / "audio" / "x1.wav", 0.8)
            _write_wav(cfg_path.parent / "audio" / "x2.wav", 0.8)
            with mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=_mock_probe_factory({"b.wav": "0.500000", "x1.wav": "0.800000", "x2.wav": "0.800000"})):
                extra = load_and_validate_bgm_and_sfx(
                    {"config_path": str(cfg_path)}, expected_duration=3.0, sample_rate=48000
                )

            self.assertEqual(extra["sfx"]["mixing"]["max_concurrent_items"], 2)
            self.assertEqual(extra["sfx"]["mixing"]["effective_per_item_gain"], 0.5)
            g_all, m_all = build_master_audio_filter_complex(
                narration_clips=[narr],
                bgm_tracks=extra["bgm"]["tracks"],
                sfx_clips=extra["sfx"]["clips"],
                sample_rate=48000,
                total_samples=144000,
            )
            self.assertEqual(m_all["policy"], MASTER_MIX_MULTI_BUS_POLICY)
            self.assertTrue(m_all["limiter_applied"])
            self.assertIn(f"alimiter=limit={MASTER_LIMITER_LIMIT}", g_all)
            self.assertIn("amix=inputs=3:duration=first:dropout_transition=0,volume=3,", g_all)

            cmd = build_ffmpeg_command(
                ffmpeg_binary="ffmpeg",
                frames_dir=root / "frames",
                capture_format="jpg",
                fps=2,
                total_frames=6,
                settings=VideoEncodingSettings(),
                output_path=root / "out.mp4",
                narration_clips=[narr],
                bgm_tracks=extra["bgm"]["tracks"],
                sfx_clips=extra["sfx"]["clips"],
                audio_settings=AudioEncodingSettings(),
                filter_complex=g_all,
            )
            loop_idx = cmd.index("-stream_loop")
            self.assertEqual(cmd[loop_idx + 1], "-1")
            self.assertEqual(cmd[loop_idx + 2], "-i")
            self.assertTrue(cmd[loop_idx + 3].endswith("b.wav"))


_HAS_REAL_FFMPEG = (
    (bool(os.environ.get("MATHPRO_FFMPEG_BINARY")) or shutil.which("ffmpeg") is not None)
    and (bool(os.environ.get("MATHPRO_FFPROBE_BINARY")) or shutil.which("ffprobe") is not None)
)


def _decode_stats(mp4_path: Path, windows: List[tuple[float, float]]) -> List[Dict[str, float]]:
    ffmpeg_bin = os.environ.get("MATHPRO_FFMPEG_BINARY") or shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
    out: List[Dict[str, float]] = []
    for start_s, dur_s in windows:
        proc = subprocess.run(
            [
                ffmpeg_bin, "-v", "error",
                "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}",
                "-i", str(mp4_path),
                "-vn", "-ac", "2", "-ar", "48000", "-f", "s16le", "-",
            ],
            capture_output=True,
            check=True,
        )
        samples = struct.unpack(f"<{len(proc.stdout) // 2}h", proc.stdout)
        if not samples:
            out.append({"peak": 0.0, "rms": 0.0, "clipped": 0})
            continue
        peak = max(abs(s) for s in samples) / 32767.0
        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32767.0
        clipped = sum(1 for s in samples if abs(s) >= 32767)
        out.append({"peak": peak, "rms": rms, "clipped": clipped})
    return out


@unittest.skipUnless(
    _HAS_REAL_FFMPEG,
    "FFmpeg and FFprobe not found on PATH (or via MATHPRO_FFMPEG_BINARY / MATHPRO_FFPROBE_BINARY).",
)
class TestBgmSfxRealFFmpegIntegration(unittest.TestCase):
    def test_bgm_alone_loop_and_fades(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lesson_out, cfg_path = _create_fixture(
                root,
                lesson_id="real-bgm-loop",
                bgm={"id": "pad", "file": "audio/loop.wav", "start": 0.0, "volume": 0.5, "loop": True, "fadeIn": 0.6, "fadeOut": 0.6},
            )
            _write_wav(cfg_path.parent / "audio" / "loop.wav", 0.5, freq_hz=220.0, amplitude=0.8)
            manifest = assemble_video(lesson_out)
            self.assertEqual(manifest.status, "succeeded", msg=manifest.error)
            self.assertTrue(manifest.bgm["enabled"])
            self.assertTrue(manifest.bgm["tracks"][0]["loops_applied"])
            self.assertFalse(manifest.narration["enabled"])
            self.assertEqual(manifest.audio_mix["policy"], MASTER_MIX_SINGLE_BUS_POLICY)
            self.assertTrue(validate_existing_video(lesson_out).valid)

            # Fade-in (0.0..0.25) < middle (1.2..1.8) > fade-out (2.75..2.98)
            stats = _decode_stats(lesson_out / "real-bgm-loop.mp4", [(0.0, 0.25), (1.2, 0.6), (2.75, 0.23)])
            self.assertLess(stats[0]["rms"], stats[1]["rms"] * 0.5, msg=f"Fade-in not observed: {stats}")
            self.assertLess(stats[2]["rms"], stats[1]["rms"] * 0.5, msg=f"Fade-out not observed: {stats}")
            self.assertGreaterEqual(stats[1]["peak"], 0.34, msg=f"BGM volume unexpected: {stats[1]}")
            self.assertLessEqual(stats[1]["peak"], 0.46, msg=f"BGM volume unexpected: {stats[1]}")
            self.assertEqual(stats[1]["clipped"], 0)

    def test_narration_bgm_and_overlapping_sfx_with_fades_and_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Narration + BGM
            nb_out, nb_cfg = _create_fixture(
                root,
                lesson_id="real-narr-bgm",
                narration=[{"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 1.2}],
                bgm={"id": "bg", "file": "audio/bg.wav", "start": 0.0, "volume": 0.15, "loop": True, "fadeIn": 0.1, "fadeOut": 0.1},
            )
            _write_wav(nb_cfg.parent / "audio" / "n1.wav", 0.7, freq_hz=440.0, amplitude=0.6)
            _write_wav(nb_cfg.parent / "audio" / "bg.wav", 0.8, freq_hz=200.0, amplitude=0.8)
            m_nb = assemble_video(nb_out)
            self.assertEqual(m_nb.status, "succeeded", msg=m_nb.error)
            self.assertEqual(m_nb.audio_mix["policy"], MASTER_MIX_MULTI_BUS_POLICY)
            self.assertTrue(m_nb.audio_mix["limiter_applied"])
            nb_stats = _decode_stats(nb_out / "real-narr-bgm.mp4", [(0.3, 0.5), (1.35, 0.4), (0.0, 3.0)])
            # BGM audible during narration silence gap, narration clearly louder, zero clipping
            self.assertGreater(nb_stats[0]["rms"], 0.04, msg=f"Expected BGM in gap: {nb_stats[0]}")
            self.assertGreater(nb_stats[1]["rms"], nb_stats[0]["rms"] * 3.0, msg=f"Narration drowned: {nb_stats}")
            self.assertEqual(nb_stats[2]["clipped"], 0)

            # Narration + BGM + 2 overlapping high-amplitude SFX with fadeOut
            full_out, full_cfg = _create_fixture(
                root,
                lesson_id="real-full-mix",
                narration=[{"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 0.5}],
                bgm={"id": "bg", "file": "audio/bg.wav", "start": 0.0, "volume": 0.25, "loop": True},
                sfx=[
                    {"id": "s1", "sceneId": "s1", "file": "audio/s1.wav", "start": 0.6, "volume": 0.8, "fadeOut": 0.4},
                    {"id": "s2", "sceneId": "s1", "file": "audio/s2.wav", "start": 0.7, "volume": 0.8, "fadeIn": 0.05, "fadeOut": 0.4},
                ],
            )
            _write_wav(full_cfg.parent / "audio" / "n1.wav", 1.2, freq_hz=440.0, amplitude=0.75)
            _write_wav(full_cfg.parent / "audio" / "bg.wav", 1.0, freq_hz=200.0, amplitude=0.75)
            _write_wav(full_cfg.parent / "audio" / "s1.wav", 0.9, freq_hz=880.0, amplitude=0.9)
            _write_wav(full_cfg.parent / "audio" / "s2.wav", 0.9, freq_hz=660.0, amplitude=0.9)
            m_full = assemble_video(full_out)
            self.assertEqual(m_full.status, "succeeded", msg=m_full.error)
            self.assertEqual(len(m_full.sfx["overlaps"]), 1)
            self.assertEqual(m_full.audio_mix["bus_count"], 3)
            self.assertTrue(validate_existing_video(full_out).valid)
            f_stats = _decode_stats(full_out / "real-full-mix.mp4", [(0.1, 0.3), (0.8, 0.3), (2.2, 0.5), (0.0, 3.0)])
            self.assertGreater(f_stats[1]["rms"], f_stats[0]["rms"], msg=f"SFX+narration energy missing: {f_stats}")
            self.assertLess(f_stats[2]["rms"], f_stats[1]["rms"], msg=f"SFX fade-out decay missing: {f_stats}")
            self.assertLessEqual(f_stats[3]["peak"], 0.98, msg=f"Limiter failed to prevent clipping: {f_stats[3]}")
            self.assertEqual(f_stats[3]["clipped"], 0, msg=f"Unexpected clipping in full mix: {f_stats[3]}")

            # Failed re-assembly (missing BGM) preserves previous valid MP4 byte-for-byte
            final_mp4 = full_out / "real-full-mix.mp4"
            saved_bytes = final_mp4.read_bytes()
            cfg = json.loads(full_cfg.read_text(encoding="utf-8"))
            cfg["audio"]["bgm"]["file"] = "audio/deleted.wav"
            full_cfg.write_text(json.dumps(cfg, indent=2), encoding="utf-8", newline="\n")
            with self.assertRaises(BgmSfxError):
                assemble_video(full_out)
            self.assertEqual(final_mp4.read_bytes(), saved_bytes)
            disk = json.loads((full_out / "video_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["last_attempt"]["status"], "failed")
            self.assertEqual(disk["current_output"]["origin"], "preserved_from_previous_attempt")
            self.assertTrue(disk["current_output"]["verified"])

            # --silent forces silent mode ignoring missing BGM? No, --silent skips loading BGM/SFX!
            silent_rc = assemble_cli_main([str(full_out), "--silent"])
            self.assertEqual(silent_rc, 0)
            silent_disk = json.loads((full_out / "video_manifest.json").read_text(encoding="utf-8"))
            self.assertFalse(silent_disk["bgm"]["enabled"])
            self.assertFalse(silent_disk["sfx"]["enabled"])
            self.assertFalse(silent_disk["narration"]["enabled"])


if __name__ == "__main__":
    unittest.main()
