"""Unit and optional real-FFmpeg integration tests for Stage 4.3.1 narration integration."""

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
from pipeline.render import main as render_cli_main
from pipeline.renderer.frame_renderer import write_manifest_atomic
from pipeline.renderer.frame_scheduler import frame_filename
from pipeline.video.assembler import assemble_video, validate_existing_video
from pipeline.video.ffprobe import FFprobeNotFoundError, probe_audio_file, validate_video_file
from pipeline.video.models import AudioEncodingSettings
from pipeline.video.narration import (
    NarrationError,
    build_narration_filter_complex,
    load_and_validate_narration,
    resolve_audio_encoding_settings,
)


def _write_wav(
    path: Path,
    duration_sec: float,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    freq_hz: float = 440.0,
    amplitude: float = 0.4,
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


def _create_narrated_lesson_fixture(
    root: Path,
    *,
    lesson_id: str = "narr-lesson",
    width: int = 320,
    height: int = 180,
    fps: int = 2,
    frame_count: int = 6,
    narration_entries: Optional[List[Dict[str, Any]]] = None,
    video_extra: Optional[Dict[str, Any]] = None,
) -> tuple[Path, Path]:
    duration = frame_count / float(fps)
    lesson_out = root / lesson_id
    frames_dir = lesson_out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(frame_count):
        color = ((idx * 35) % 255, (idx * 60 + 20) % 255, (idx * 90 + 60) % 255)
        Image.new("RGB", (width, height), color).save(
            frames_dir / frame_filename(idx, "jpg"), format="JPEG"
        )

    cfg_dir = root / "configs" / lesson_id
    cfg_dir.mkdir(parents=True, exist_ok=True)
    video_cfg: Dict[str, Any] = {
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
    }
    if video_extra:
        video_cfg.update(video_extra)

    cfg = {
        "schemaVersion": "1.0",
        "id": lesson_id,
        "title": "Narration Lesson",
        "subject": "mathematics",
        "video": video_cfg,
        "scenes": [
            {"id": "s1", "start": 0.0, "duration": duration, "components": [], "animations": []}
        ],
        "audio": {"narration": narration_entries if narration_entries is not None else []},
    }
    cfg_path = cfg_dir / "lesson.config.json"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8", newline="\n")

    render_manifest = {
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
    write_manifest_atomic(lesson_out / "render_manifest.json", render_manifest)
    return lesson_out, cfg_path


def _audio_probe_json(
    *,
    duration: str = "0.600000",
    codec_name: str = "pcm_s16le",
    sample_rate: str = "16000",
    channels: int = 1,
    include_audio: bool = True,
) -> Dict[str, Any]:
    streams = []
    if include_audio:
        streams.append(
            {
                "codec_type": "audio",
                "codec_name": codec_name,
                "sample_rate": sample_rate,
                "channels": channels,
                "channel_layout": "mono" if channels == 1 else "stereo",
                "duration": duration,
            }
        )
    return {"format": {"format_name": "wav", "duration": duration}, "streams": streams}


def _video_probe_json(
    *,
    width: int = 320,
    height: int = 180,
    fps: str = "2/1",
    duration: str = "3.000000",
    nb_frames: str = "6",
    include_audio: bool = True,
    audio_codec: str = "aac",
    audio_sample_rate: str = "48000",
    audio_channels: int = 2,
    audio_duration: str = "3.000000",
) -> Dict[str, Any]:
    streams: List[Dict[str, Any]] = [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": width,
            "height": height,
            "pix_fmt": "yuv420p",
            "avg_frame_rate": fps,
            "r_frame_rate": fps,
            "duration": duration,
            "nb_frames": nb_frames,
        }
    ]
    if include_audio:
        streams.append(
            {
                "codec_type": "audio",
                "codec_name": audio_codec,
                "sample_rate": audio_sample_rate,
                "channels": audio_channels,
                "channel_layout": "stereo" if audio_channels == 2 else "mono",
                "duration": audio_duration,
                "bit_rate": "192000",
            }
        )
    return {"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": duration}, "streams": streams}


def _make_mock_run(
    *,
    audio_durations: Optional[Dict[str, str]] = None,
    video_probe: Optional[Dict[str, Any]] = None,
    ffmpeg_rc: int = 0,
    ffmpeg_stderr: str = "",
    ffprobe_audio_rc: int = 0,
    ffprobe_video_rc: int = 0,
    captured_commands: Optional[List[List[str]]] = None,
):
    dur_map = dict(audio_durations or {})
    vid_json = video_probe if video_probe is not None else _video_probe_json()

    def _run(cmd, *args, **kwargs):
        cmd_list = [str(c) for c in cmd]
        if captured_commands is not None:
            captured_commands.append(cmd_list)
        exe = Path(cmd_list[0]).name.lower()
        if exe in ("git", "git.exe"):
            return subprocess.CompletedProcess(cmd_list, 0, stdout="deadbeef\n", stderr="")
        if "-version" in cmd_list:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{exe} mock 1.0\n", stderr="")
        if "ffprobe" in exe:
            target = cmd_list[-1]
            if target.lower().endswith(".wav") or target.lower().endswith(".mp3"):
                if ffprobe_audio_rc != 0:
                    return subprocess.CompletedProcess(cmd_list, ffprobe_audio_rc, stdout="", stderr="corrupt audio")
                dur = dur_map.get(Path(target).name, "0.600000")
                return subprocess.CompletedProcess(
                    cmd_list, 0, stdout=json.dumps(_audio_probe_json(duration=dur)), stderr=""
                )
            if ffprobe_video_rc != 0:
                return subprocess.CompletedProcess(cmd_list, ffprobe_video_rc, stdout="", stderr="corrupt mp4")
            return subprocess.CompletedProcess(cmd_list, 0, stdout=json.dumps(vid_json), stderr="")
        # FFmpeg
        if ffmpeg_rc == 0:
            Path(cmd_list[-1]).write_bytes(b"fake-narrated-mp4")
        return subprocess.CompletedProcess(cmd_list, ffmpeg_rc, stdout="", stderr=ffmpeg_stderr)

    return _run


def _resolve_mock(name: str, **_kwargs) -> str:
    return f"/usr/bin/{name}"


class TestNarrationUnit(unittest.TestCase):
    def test_single_clip_command_timing_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entries = [
                {"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 0.5, "text": "Hello"}
            ]
            lesson_out, cfg_path = _create_narrated_lesson_fixture(root, narration_entries=entries)
            _write_wav(cfg_path.parent / "audio" / "n1.wav", 0.6)

            captured: List[List[str]] = []
            fake_run = _make_mock_run(audio_durations={"n1.wav": "0.600000"}, captured_commands=captured)
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=fake_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                manifest = assemble_video(lesson_out)

            self.assertEqual(manifest.status, "succeeded")
            self.assertTrue(manifest.narration["enabled"])
            self.assertEqual(manifest.narration["mode"], "narration")
            self.assertEqual(len(manifest.narration["clips"]), 1)
            clip = manifest.narration["clips"][0]
            self.assertEqual(clip["start_samples"], 24000)
            self.assertIsNone(clip["declared_duration"])
            self.assertIsNone(clip["max_duration"])
            self.assertEqual(manifest.current_output["probe"]["audio_codec_name"], "aac")
            self.assertEqual(manifest.current_output["probe"]["audio_sample_rate"], 48000)
            self.assertEqual(manifest.current_output["probe"]["audio_channels"], 2)

            ff_cmd = next(c for c in captured if "ffmpeg" in c[0] and "-version" not in c)
            self.assertIn("-filter_complex", ff_cmd)
            fc = ff_cmd[ff_cmd.index("-filter_complex") + 1]
            self.assertIn("adelay=24000S:all=1", fc)
            self.assertIn("apad=whole_len=144000", fc)
            self.assertIn("atrim=start_sample=0:end_sample=144000", fc)
            self.assertNotIn("atempo", fc)
            self.assertNotIn("-an", ff_cmd)
            self.assertEqual(ff_cmd[ff_cmd.index("-c:a") + 1], "aac")
            self.assertEqual(ff_cmd[ff_cmd.index("-ar") + 1], "48000")
            self.assertEqual(ff_cmd[ff_cmd.index("-b:a") + 1], "192k")

    def test_multiple_sequential_clips_with_intentional_silence_and_overlaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Sequential with gap (0.2..0.8, gap 0.8..2.0, 2.0..2.6)
            seq_entries = [
                {"id": "late", "sceneId": "s1", "file": "audio/b.wav", "start": 2.0},
                {"id": "early", "sceneId": "s1", "file": "audio/a.wav", "start": 0.2},
            ]
            lesson_out, cfg_path = _create_narrated_lesson_fixture(root, lesson_id="seq", narration_entries=seq_entries)
            _write_wav(cfg_path.parent / "audio" / "a.wav", 0.6)
            _write_wav(cfg_path.parent / "audio" / "b.wav", 0.6)

            captured: List[List[str]] = []
            fake_run = _make_mock_run(captured_commands=captured)
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=fake_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                m_seq = assemble_video(lesson_out)

            self.assertEqual(m_seq.status, "succeeded")
            self.assertEqual([c["id"] for c in m_seq.narration["clips"]], ["early", "late"])
            self.assertEqual(m_seq.narration["overlaps"], [])
            ff_cmd = next(c for c in captured if "ffmpeg" in c[0] and "-version" not in c)
            fc = ff_cmd[ff_cmd.index("-filter_complex") + 1]
            self.assertIn("adelay=9600S:all=1", fc)
            self.assertIn("adelay=96000S:all=1", fc)
            self.assertIn("amix=inputs=2:duration=first:dropout_transition=0,volume=2", fc)

            # Overlapping clips (0.2..1.4 and 0.8..2.0) -> overlap recorded & mixed
            ov_entries = [
                {"id": "o1", "sceneId": "s1", "file": "audio/o1.wav", "start": 0.2},
                {"id": "o2", "sceneId": "s1", "file": "audio/o2.wav", "start": 0.8},
            ]
            ov_out, ov_cfg = _create_narrated_lesson_fixture(root, lesson_id="ov", narration_entries=ov_entries)
            _write_wav(ov_cfg.parent / "audio" / "o1.wav", 1.2)
            _write_wav(ov_cfg.parent / "audio" / "o2.wav", 1.2)
            ov_run = _make_mock_run(audio_durations={"o1.wav": "1.200000", "o2.wav": "1.200000"})
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=ov_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=ov_run):
                m_ov = assemble_video(ov_out)

            self.assertEqual(m_ov.status, "succeeded")
            self.assertEqual(len(m_ov.narration["overlaps"]), 1)
            self.assertAlmostEqual(m_ov.narration["overlaps"][0]["overlap_seconds"], 0.6, places=4)

    def test_rejects_missing_traversal_corrupt_overflow_and_invalid_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Missing narration file preserves existing MP4 & records failed manifest
            lesson_out, cfg_path = _create_narrated_lesson_fixture(
                root, lesson_id="missing", narration_entries=[{"id": "n1", "sceneId": "s1", "file": "audio/nope.wav", "start": 0.2}]
            )
            existing = lesson_out / "missing.mp4"
            existing.write_bytes(b"valid-prior-mp4")
            fake_run = _make_mock_run()
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                with self.assertRaises(NarrationError):
                    assemble_video(lesson_out)
            self.assertEqual(existing.read_bytes(), b"valid-prior-mp4")
            disk = json.loads((lesson_out / "video_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["last_attempt"]["status"], "failed")
            self.assertEqual(disk["current_output"]["origin"], "preserved_from_previous_attempt")

            # 2. Path traversal rejected
            trav_out, _ = _create_narrated_lesson_fixture(
                root, lesson_id="trav", narration_entries=[{"id": "n1", "sceneId": "s1", "file": "../../escape.wav", "start": 0.2}]
            )
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock):
                with self.assertRaises(NarrationError) as ctx:
                    assemble_video(trav_out)
            self.assertIn("outside", str(ctx.exception).lower())

            # 3. Corrupt audio file rejected
            bad_out, bad_cfg = _create_narrated_lesson_fixture(
                root, lesson_id="corrupt", narration_entries=[{"id": "n1", "sceneId": "s1", "file": "audio/bad.wav", "start": 0.2}]
            )
            (bad_cfg.parent / "audio").mkdir(parents=True, exist_ok=True)
            (bad_cfg.parent / "audio" / "bad.wav").write_bytes(b"not-audio")
            bad_run = _make_mock_run(ffprobe_audio_rc=1)
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=bad_run):
                with self.assertRaises(NarrationError) as ctx:
                    assemble_video(bad_out)
            self.assertIn("corrupt", str(ctx.exception).lower())

            # 4. Actual duration exceeds maxDuration (no speedup)
            max_out, max_cfg = _create_narrated_lesson_fixture(
                root, lesson_id="overmax",
                narration_entries=[{"id": "n1", "sceneId": "s1", "file": "audio/long.wav", "start": 0.2, "maxDuration": 0.5}],
            )
            _write_wav(max_cfg.parent / "audio" / "long.wav", 1.2)
            over_run = _make_mock_run(audio_durations={"long.wav": "1.200000"})
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=over_run):
                with self.assertRaises(NarrationError) as ctx:
                    assemble_video(max_out)
            self.assertIn("maxduration", str(ctx.exception).lower())
            self.assertIn("not be sped up", str(ctx.exception).lower())

            # 5. Invalid start times (negative, >= duration, bool)
            for label, bad_start in [("neg", -0.5), ("past", 3.0), ("bool", True)]:
                st_out, st_cfg = _create_narrated_lesson_fixture(
                    root, lesson_id=f"start-{label}",
                    narration_entries=[{"id": "n1", "sceneId": "s1", "file": "audio/a.wav", "start": bad_start}],
                )
                _write_wav(st_cfg.parent / "audio" / "a.wav", 0.5)
                with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                     mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock):
                    with self.assertRaises(NarrationError):
                        assemble_video(st_out)

    def test_ffmpeg_and_ffprobe_failure_preserve_previous_valid_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lesson_out, cfg_path = _create_narrated_lesson_fixture(
                root, lesson_id="keep-narr",
                narration_entries=[{"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 0.2}],
            )
            _write_wav(cfg_path.parent / "audio" / "n1.wav", 0.6)
            existing = lesson_out / "keep-narr.mp4"
            existing.write_bytes(b"original-narrated-mp4")

            # FFmpeg fails
            ff_fail = _make_mock_run(ffmpeg_rc=1, ffmpeg_stderr="audio mux error")
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=ff_fail), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=ff_fail):
                m_ff = assemble_video(lesson_out)
            self.assertEqual(m_ff.status, "failed")
            self.assertTrue(m_ff.preserved_existing_output)
            self.assertEqual(existing.read_bytes(), b"original-narrated-mp4")
            self.assertEqual(m_ff.current_output["origin"], "preserved_from_previous_attempt")

            # FFprobe fails on output candidate
            pr_fail = _make_mock_run(ffprobe_video_rc=1)
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=pr_fail), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=pr_fail):
                m_pr = assemble_video(lesson_out)
            self.assertEqual(m_pr.status, "failed")
            self.assertTrue(m_pr.preserved_existing_output)
            self.assertEqual(existing.read_bytes(), b"original-narrated-mp4")
            self.assertFalse(m_pr.current_output["verified"])

    def test_ffprobe_audio_validation_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "out.mp4"
            video.write_bytes(b"mp4-bytes")
            expected_audio = AudioEncodingSettings(audio_codec="aac", sample_rate=48000, bitrate="192k", channels=2)
            cases = [
                ("missing_audio", _video_probe_json(include_audio=False), "missing"),
                ("wrong_codec", _video_probe_json(audio_codec="mp3"), "audio codec"),
                ("wrong_rate", _video_probe_json(audio_sample_rate="44100"), "sample rate"),
                ("wrong_channels", _video_probe_json(audio_channels=1), "channel count"),
                ("wrong_duration", _video_probe_json(audio_duration="1.200000"), "audio duration"),
            ]
            for label, probe, expected_err in cases:
                with self.subTest(case=label):
                    fake_run = _make_mock_run(video_probe=probe)
                    with mock.patch("pipeline.video.ffprobe.resolve_binary", return_value="/usr/bin/ffprobe"), \
                         mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                        res = validate_video_file(
                            video, expected_width=320, expected_height=180,
                            expected_fps=2, expected_frame_count=6, expected_duration=3.0,
                            expected_audio=expected_audio,
                        )
                    self.assertFalse(res.valid)
                    self.assertIn(expected_err, " ".join(res.errors).lower())

    def test_silent_backward_compatibility_and_cli_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Unassigned clips fall back to silent unless require_narration=True
            unassigned_out, _ = _create_narrated_lesson_fixture(
                root, lesson_id="unassigned",
                narration_entries=[{"id": "n1", "sceneId": "s1", "file": None, "start": 0.2}],
            )
            fake_run = _make_mock_run(video_probe=_video_probe_json(include_audio=False))
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.assembler.subprocess.run", side_effect=fake_run), \
                 mock.patch("pipeline.video.ffprobe.subprocess.run", side_effect=fake_run):
                m_silent = assemble_video(unassigned_out)
            self.assertEqual(m_silent.status, "succeeded")
            self.assertFalse(m_silent.narration["enabled"])
            self.assertEqual(m_silent.narration["mode"], "silent_unassigned")

            # CLI --require-narration rejects unassigned with exit code 2
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock):
                rc = assemble_cli_main([str(unassigned_out), "--require-narration"])
            self.assertEqual(rc, 2)

            # Mutually exclusive --silent and --require-narration
            with self.assertRaises(SystemExit) as ctx:
                assemble_cli_main([str(unassigned_out), "--silent", "--require-narration"])
            self.assertEqual(ctx.exception.code, 2)
            with self.assertRaises(SystemExit) as ctx2:
                render_cli_main([str(root / "configs" / "unassigned" / "lesson.config.json"), "--silent", "--require-narration"])
            self.assertEqual(ctx2.exception.code, 2)


_HAS_REAL_FFMPEG = (
    (bool(os.environ.get("MATHPRO_FFMPEG_BINARY")) or shutil.which("ffmpeg") is not None)
    and (bool(os.environ.get("MATHPRO_FFPROBE_BINARY")) or shutil.which("ffprobe") is not None)
)


def _decode_rms_windows(mp4_path: Path, windows: List[tuple[float, float]]) -> List[float]:
    ffmpeg_bin = os.environ.get("MATHPRO_FFMPEG_BINARY") or shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
    rms_values: List[float] = []
    for start_s, dur_s in windows:
        proc = subprocess.run(
            [
                ffmpeg_bin, "-v", "error",
                "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}",
                "-i", str(mp4_path),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
            ],
            capture_output=True,
            check=True,
        )
        samples = struct.unpack(f"<{len(proc.stdout) // 2}h", proc.stdout)
        if not samples:
            rms_values.append(0.0)
        else:
            rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32767.0
            rms_values.append(rms)
    return rms_values


@unittest.skipUnless(
    _HAS_REAL_FFMPEG,
    "FFmpeg and FFprobe not found on PATH (or via MATHPRO_FFMPEG_BINARY / MATHPRO_FFPROBE_BINARY).",
)
class TestNarrationRealFFmpegIntegration(unittest.TestCase):
    def test_real_ffmpeg_single_sequential_gap_overlap_and_preserve(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Single clip
            s_out, s_cfg = _create_narrated_lesson_fixture(
                root, lesson_id="real-single",
                narration_entries=[{"id": "c1", "sceneId": "s1", "file": "audio/c1.wav", "start": 0.5}],
            )
            _write_wav(s_cfg.parent / "audio" / "c1.wav", 0.7, sample_rate=24000, channels=1, freq_hz=440.0)
            m_single = assemble_video(s_out)
            self.assertEqual(m_single.status, "succeeded", msg=m_single.error)
            self.assertEqual(m_single.actual_codec, "h264")
            self.assertEqual(m_single.current_output["probe"]["audio_codec_name"], "aac")
            self.assertEqual(m_single.current_output["probe"]["audio_sample_rate"], 48000)
            self.assertEqual(m_single.current_output["probe"]["audio_channels"], 2)
            self.assertTrue(validate_existing_video(s_out).valid)

            # 2. Sequential clips with intentional silence gap: 0.2..0.8, silence 0.8..2.0, 2.0..2.6
            g_out, g_cfg = _create_narrated_lesson_fixture(
                root, lesson_id="real-gap",
                narration_entries=[
                    {"id": "g1", "sceneId": "s1", "file": "audio/g1.wav", "start": 0.2},
                    {"id": "g2", "sceneId": "s1", "file": "audio/g2.wav", "start": 2.0},
                ],
            )
            _write_wav(g_cfg.parent / "audio" / "g1.wav", 0.6, sample_rate=16000, channels=1, freq_hz=440.0)
            _write_wav(g_cfg.parent / "audio" / "g2.wav", 0.6, sample_rate=16000, channels=1, freq_hz=660.0)
            m_gap = assemble_video(g_out)
            self.assertEqual(m_gap.status, "succeeded", msg=m_gap.error)
            rms = _decode_rms_windows(g_out / "real-gap.mp4", [(0.3, 0.3), (1.1, 0.6), (2.1, 0.3)])
            self.assertGreater(rms[0], 0.1, msg=f"Expected tone during clip 1, got RMS={rms[0]}")
            self.assertLess(rms[1], 0.01, msg=f"Expected silence during gap, got RMS={rms[1]}")
            self.assertGreater(rms[2], 0.1, msg=f"Expected tone during clip 2, got RMS={rms[2]}")

            # 3. Overlapping clips (0.2..1.4 and 0.8..2.0)
            o_out, o_cfg = _create_narrated_lesson_fixture(
                root, lesson_id="real-overlap",
                narration_entries=[
                    {"id": "o1", "sceneId": "s1", "file": "audio/o1.wav", "start": 0.2},
                    {"id": "o2", "sceneId": "s1", "file": "audio/o2.wav", "start": 0.8},
                ],
            )
            _write_wav(o_cfg.parent / "audio" / "o1.wav", 1.2, sample_rate=48000, channels=2, freq_hz=330.0, amplitude=0.25)
            _write_wav(o_cfg.parent / "audio" / "o2.wav", 1.2, sample_rate=48000, channels=2, freq_hz=550.0, amplitude=0.25)
            m_ov = assemble_video(o_out)
            self.assertEqual(m_ov.status, "succeeded", msg=m_ov.error)
            self.assertEqual(len(m_ov.narration["overlaps"]), 1)
            self.assertTrue(validate_existing_video(o_out).valid)

            # 4. Failed re-assembly (forced missing clip) preserves valid narrated MP4 byte-for-byte
            final_mp4 = o_out / "real-overlap.mp4"
            saved_bytes = final_mp4.read_bytes()
            cfg_data = json.loads(o_cfg.read_text(encoding="utf-8"))
            cfg_data["audio"]["narration"][0]["file"] = "audio/deleted.wav"
            o_cfg.write_text(json.dumps(cfg_data, indent=2), encoding="utf-8", newline="\n")
            with self.assertRaises(NarrationError):
                assemble_video(o_out)
            self.assertEqual(final_mp4.read_bytes(), saved_bytes)
            disk = json.loads((o_out / "video_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["last_attempt"]["status"], "failed")
            self.assertEqual(disk["current_output"]["origin"], "preserved_from_previous_attempt")
            self.assertTrue(disk["current_output"]["verified"])
            self.assertEqual(disk["current_output"]["probe"]["audio_codec_name"], "aac")


if __name__ == "__main__":
    unittest.main()
