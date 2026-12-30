"""Unit and optional real-FFmpeg integration tests for Stage 4.3.3 audio ducking,
two-pass loudnorm normalization, and EBU R128 audio quality reporting.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import tracemalloc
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
from pipeline.video.assembler import assemble_video, validate_existing_video
from pipeline.video.audio_quality import (
    AAC_TRUE_PEAK_OVERSHOOT_TOLERANCE_DB,
    DUCKING_CONTROL_SOURCE,
    DUCKING_POLICY,
    NORMALIZATION_PROCESSING_MODE,
    _PCM_READ_CHUNK_BYTES,
    _scan_f32le_chunk,
    AudioDuckingError,
    AudioNormalizationConfigError,
    AudioNormalizationExecutionError,
    append_loudnorm_pass1_filter,
    append_loudnorm_pass2_filter,
    build_ducking_manifest,
    build_ducking_volume_expression,
    check_ffmpeg_filter_available,
    evaluate_audio_quality,
    load_and_validate_ducking,
    load_and_validate_normalization,
    measure_audio_quality,
    merge_narration_intervals,
    parse_ebur128_summary,
    parse_loudnorm_json,
)
from pipeline.video.audio_tracks import build_master_audio_filter_complex
from pipeline.video.models import (
    AudioDuckingSettings,
    AudioNormalizationSettings,
    BgmTrackSpec,
    NarrationClipSpec,
    SfxClipSpec,
)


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
    lesson_id: str = "aq-lesson",
    width: int = 320,
    height: int = 180,
    fps: int = 2,
    frame_count: int = 12,  # 6.0s default for clean attack/hold/release windows
    narration: Optional[List[Dict[str, Any]]] = None,
    bgm: Any = None,
    sfx: Optional[List[Dict[str, Any]]] = None,
    ducking: Any = None,
    normalization: Any = None,
) -> tuple[Path, Path]:
    duration = frame_count / float(fps)
    lesson_out = root / lesson_id
    frames_dir = lesson_out / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(frame_count):
        color = ((idx * 21) % 255, (idx * 43 + 20) % 255, (idx * 67 + 50) % 255)
        Image.new("RGB", (width, height), color).save(
            frames_dir / frame_filename(idx, "jpg"), format="JPEG"
        )

    cfg_dir = root / "configs" / lesson_id
    cfg_dir.mkdir(parents=True, exist_ok=True)
    audio_cfg: Dict[str, Any] = {
        "narration": narration if narration is not None else [],
        "bgm": bgm,
        "sfx": sfx if sfx is not None else [],
    }
    if ducking is not None:
        audio_cfg["ducking"] = ducking
    if normalization is not None:
        audio_cfg["normalization"] = normalization

    cfg = {
        "schemaVersion": "1.0",
        "id": lesson_id,
        "title": "Audio Quality Lesson",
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
        "audio": audio_cfg,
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


def _narr_clip(cid: str, start: float, end: float) -> NarrationClipSpec:
    return NarrationClipSpec(
        id=cid,
        scene_id="s1",
        file=f"audio/{cid}.wav",
        resolved_path=Path(f"audio/{cid}.wav"),
        start=start,
        start_samples=int(round(start * 48000)),
        actual_duration=end - start,
        end=end,
        declared_duration=None,
        max_duration=None,
        text=None,
        source_codec="pcm_s16le",
        source_sample_rate=48000,
        source_channels=2,
    )


def _bgm_track(tid: str, start: float = 0.0, end: float = 6.0, volume: float = 0.3) -> BgmTrackSpec:
    dur = end - start
    return BgmTrackSpec(
        id=tid,
        file=f"audio/{tid}.wav",
        resolved_path=Path(f"audio/{tid}.wav"),
        start=start,
        configured_end=end,
        effective_end=end,
        start_samples=int(round(start * 48000)),
        active_samples=int(round(dur * 48000)),
        actual_duration=dur,
        volume=volume,
        volume_db=round(20.0 * math.log10(volume), 4),
        loop=False,
        loops_applied=False,
        fade_in=0.0,
        fade_out=0.0,
        source_codec="pcm_s16le",
        source_sample_rate=48000,
        source_channels=2,
    )


def _sfx_clip(sid: str, start: float = 1.0, end: float = 1.8, volume: float = 0.6) -> SfxClipSpec:
    dur = end - start
    return SfxClipSpec(
        id=sid,
        scene_id="s1",
        file=f"audio/{sid}.wav",
        resolved_path=Path(f"audio/{sid}.wav"),
        start=start,
        configured_end=end,
        effective_end=end,
        start_samples=int(round(start * 48000)),
        active_samples=int(round(dur * 48000)),
        actual_duration=dur,
        trimmed_to_timeline=False,
        volume=volume,
        volume_db=round(20.0 * math.log10(volume), 4),
        fade_in=0.0,
        fade_out=0.0,
        source_codec="pcm_s16le",
        source_sample_rate=48000,
        source_channels=2,
    )


def _sample_loudnorm_stderr(
    *,
    input_i: str = "-22.50",
    input_tp: str = "-10.10",
    input_lra: str = "4.20",
    input_thresh: str = "-32.50",
    output_i: str = "-16.02",
    output_tp: str = "-3.60",
    output_lra: str = "4.10",
    output_thresh: str = "-26.02",
    norm_type: str = "linear",
    target_offset: str = "0.02",
) -> str:
    payload = {
        "input_i": input_i,
        "input_tp": input_tp,
        "input_lra": input_lra,
        "input_thresh": input_thresh,
        "output_i": output_i,
        "output_tp": output_tp,
        "output_lra": output_lra,
        "output_thresh": output_thresh,
        "normalization_type": norm_type,
        "target_offset": target_offset,
    }
    return f"[Parsed_loudnorm_0 @ 0xabc]\n{json.dumps(payload, indent=2)}\n"


def _sample_ebur128_stderr(
    *,
    integrated: str = "-16.1",
    lra: str = "4.0",
    sample_peak: str = "-3.6",
    true_peak: str = "-3.4",
) -> str:
    return (
        "[Parsed_ebur128_0 @ 0xabc] Summary:\n\n"
        "  Integrated loudness:\n"
        f"    I:         {integrated} LUFS\n"
        "    Threshold: -26.1 LUFS\n\n"
        "  Loudness range:\n"
        f"    LRA:         {lra} LU\n\n"
        "  Sample peak:\n"
        f"    Peak:      {sample_peak} dBFS\n\n"
        "  True peak:\n"
        f"    Peak:      {true_peak} dBFS\n"
    )


def _resolve_mock(name: str, **_kwargs) -> str:
    return f"/usr/bin/{name}"


class TestDuckingUnit(unittest.TestCase):
    def test_schema_and_load_ducking_enabled_disabled_omitted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Omitted -> disabled by default
            _, cfg_omitted = _create_fixture(root, lesson_id="d-omit")
            s_omit = load_and_validate_ducking({"config_path": str(cfg_omitted)})
            self.assertFalse(s_omit.enabled)

            # Explicitly disabled
            _, cfg_off = _create_fixture(
                root, lesson_id="d-off", ducking={"enabled": False, "duckingDb": -15, "attack": 0.1, "release": 0.5}
            )
            s_off = load_and_validate_ducking({"config_path": str(cfg_off)})
            self.assertFalse(s_off.enabled)
            self.assertEqual(s_off.ducking_db, -15.0)

            # Enabled with defaults
            _, cfg_on = _create_fixture(root, lesson_id="d-on", ducking={"enabled": True})
            s_on = load_and_validate_ducking({"config_path": str(cfg_on)})
            self.assertTrue(s_on.enabled)
            self.assertEqual(s_on.ducking_db, -12.0)
            self.assertEqual(s_on.attack, 0.2)
            self.assertEqual(s_on.release, 0.8)

            # Schema validates cleanly
            _, report = load_and_validate_lesson(cfg_on)
            self.assertTrue(report.is_valid, msg=f"Unexpected errors: {report.errors}")

    def test_rejects_invalid_ducking_params(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_cases = [
                ("not_dict", "bad"),
                ("unknown_key", {"enabled": True, "extra": 1}),
                ("bad_enabled", {"enabled": "yes"}),
                ("db_positive", {"enabled": True, "duckingDb": 2.0}),
                ("db_too_low", {"enabled": True, "duckingDb": -70.0}),
                ("db_bool", {"enabled": True, "duckingDb": False}),
                ("attack_neg", {"enabled": True, "attack": -0.1}),
                ("attack_huge", {"enabled": True, "attack": 9.0}),
                ("attack_bool", {"enabled": True, "attack": True}),
                ("release_neg", {"enabled": True, "release": -0.2}),
                ("release_huge", {"enabled": True, "release": 15.0}),
                ("release_str", {"enabled": True, "release": "fast"}),
            ]
            for label, d_cfg in bad_cases:
                with self.subTest(case=label):
                    _, cfg_path = _create_fixture(root, lesson_id=f"d-{label}", ducking=d_cfg)
                    with self.assertRaises(AudioDuckingError):
                        load_and_validate_ducking({"config_path": str(cfg_path)})

    def test_interval_merging_expression_and_bus_isolation(self) -> None:
        # Overlapping + touching clips merge into one span; gap stays separate
        clips = [
            _narr_clip("c3", 4.0, 5.0),
            _narr_clip("c1", 1.0, 2.2),
            _narr_clip("c2", 1.8, 3.0),
            _narr_clip("c2b", 3.0, 3.2),
        ]
        merged = merge_narration_intervals(clips)
        self.assertEqual(merged, [(1.0, 3.2), (4.0, 5.0)])

        expr = build_ducking_volume_expression(merged, ducking_db=-12.0, attack=0.2, release=0.8)
        self.assertTrue(expr.startswith("min("))
        self.assertIn("if(lt(t,1),", expr)
        self.assertIn("if(lt(t,4),", expr)
        # Empty intervals or 0 dB return unity "1"
        self.assertEqual(build_ducking_volume_expression([], ducking_db=-12.0, attack=0.2, release=0.8), "1")
        self.assertEqual(build_ducking_volume_expression(merged, ducking_db=0.0, attack=0.2, release=0.8), "1")

        # Multiple BGM tracks + narration + SFX -> ducking only wraps [bgm_raw]...[bgm_bus]
        duck = AudioDuckingSettings(enabled=True, ducking_db=-12.0, attack=0.2, release=0.8)
        graph, mix_meta = build_master_audio_filter_complex(
            narration_clips=[_narr_clip("n1", 1.0, 2.5)],
            bgm_tracks=[_bgm_track("b1", 0.0, 3.0), _bgm_track("b2", 2.5, 6.0)],
            sfx_clips=[_sfx_clip("s1", 1.2, 1.8)],
            sample_rate=48000,
            total_samples=288000,
            ducking_settings=duck,
        )
        self.assertEqual(mix_meta["bus_count"], 3)
        self.assertIn("[bgm_raw]volume='", graph)
        self.assertIn(":eval=frame,", graph)
        self.assertIn("[bgm_bus]", graph)
        self.assertIn("[narr_bus]", graph)
        self.assertIn("[sfx_bus]", graph)
        # Narration and SFX buses never contain eval=frame ducking
        for seg in graph.split(";"):
            if seg.endswith("[narr_bus]") or seg.endswith("[sfx_bus]"):
                self.assertNotIn("eval=frame", seg)

        # Disabled ducking leaves graph without bgm_raw
        graph_off, _ = build_master_audio_filter_complex(
            narration_clips=[_narr_clip("n1", 1.0, 2.5)],
            bgm_tracks=[_bgm_track("b1", 0.0, 6.0)],
            sfx_clips=[_sfx_clip("s1", 1.2, 1.8)],
            sample_rate=48000,
            total_samples=288000,
            ducking_settings=AudioDuckingSettings(enabled=False),
        )
        self.assertNotIn("bgm_raw", graph_off)
        self.assertNotIn("eval=frame", graph_off)

        # No narration -> ducking manifest inactive
        m_no_narr = build_ducking_manifest(
            duck, narration_clips=(), bgm_tracks=[_bgm_track("b1", 0.0, 6.0)]
        )
        self.assertTrue(m_no_narr["enabled"])
        self.assertFalse(m_no_narr["active"])
        self.assertEqual(m_no_narr["policy"], "inactive_no_narration")
        self.assertEqual(m_no_narr["validation_status"], "inactive")

        # Active ducking manifest shape
        m_active = build_ducking_manifest(
            duck, narration_clips=clips, bgm_tracks=[_bgm_track("b1", 0.0, 6.0)]
        )
        self.assertTrue(m_active["active"])
        self.assertEqual(m_active["policy"], DUCKING_POLICY)
        self.assertEqual(m_active["control_source"], DUCKING_CONTROL_SOURCE)
        self.assertTrue(m_active["narration_unaffected"])
        self.assertTrue(m_active["sfx_unaffected"])
        self.assertEqual(len(m_active["narration_intervals"]), 2)


class TestNormalizationAndQualityUnit(unittest.TestCase):
    def test_load_and_reject_invalid_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, cfg_omit = _create_fixture(root, lesson_id="n-omit")
            self.assertFalse(load_and_validate_normalization({"config_path": str(cfg_omit)}).enabled)

            _, cfg_off = _create_fixture(root, lesson_id="n-off", normalization={"enabled": False})
            self.assertFalse(load_and_validate_normalization({"config_path": str(cfg_off)}).enabled)

            _, cfg_on = _create_fixture(
                root, lesson_id="n-on", normalization={"enabled": True, "targetLufs": -16.0, "truePeak": -1.5, "lra": 11.0}
            )
            s_on = load_and_validate_normalization({"config_path": str(cfg_on)})
            self.assertTrue(s_on.enabled)
            self.assertEqual(s_on.target_lufs, -16.0)

            bad_cases = [
                ("not_dict", []),
                ("unknown_key", {"enabled": True, "mode": "fast"}),
                ("bad_enabled", {"enabled": 1}),
                ("lufs_low", {"enabled": True, "targetLufs": -80}),
                ("lufs_high", {"enabled": True, "targetLufs": -2}),
                ("lufs_bool", {"enabled": True, "targetLufs": True}),
                ("tp_low", {"enabled": True, "truePeak": -12}),
                ("tp_high", {"enabled": True, "truePeak": 0.5}),
                ("lra_low", {"enabled": True, "lra": 0.5}),
                ("lra_high", {"enabled": True, "lra": 25}),
            ]
            for label, n_cfg in bad_cases:
                with self.subTest(case=label):
                    _, bad_path = _create_fixture(root, lesson_id=f"n-{label}", normalization=n_cfg)
                    with self.assertRaises(AudioNormalizationConfigError):
                        load_and_validate_normalization({"config_path": str(bad_path)})

    def test_loudnorm_json_and_filter_builders(self) -> None:
        parsed = parse_loudnorm_json(_sample_loudnorm_stderr())
        self.assertAlmostEqual(parsed["input_i"], -22.50)
        self.assertEqual(parsed["normalization_type"], "linear")

        with self.assertRaises(AudioNormalizationExecutionError):
            parse_loudnorm_json("no json here")
        with self.assertRaises(AudioNormalizationExecutionError):
            parse_loudnorm_json(_sample_loudnorm_stderr(input_i="-inf"))
        with self.assertRaises(AudioNormalizationExecutionError):
            parse_loudnorm_json('{"input_i": "-20.0", "output_i": ')

        settings = AudioNormalizationSettings(enabled=True, target_lufs=-16.0, true_peak=-1.5, lra=11.0)
        p1 = append_loudnorm_pass1_filter("[0:a]aresample=48000[aout]", settings=settings)
        self.assertIn(
            "[aout_pre];[aout_pre]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            "loudnorm=I=-16.00:TP=-1.50:LRA=11.00:print_format=json[aout_ln]",
            p1,
        )

        p2 = append_loudnorm_pass2_filter(
            "[1:a]aresample=48000[aout]",
            settings=settings,
            measured=parsed,
            sample_rate=48000,
            total_samples=288000,
            channel_layout="stereo",
        )
        self.assertIn("measured_I=-22.50", p2)
        self.assertIn("linear=true:print_format=json,aresample=48000,", p2)
        self.assertIn("atrim=start_sample=0:end_sample=288000", p2)

    def test_ebur128_parser_and_quality_evaluation(self) -> None:
        summary = parse_ebur128_summary(_sample_ebur128_stderr(integrated="-16.2", lra="3.5", sample_peak="-1.9", true_peak="-1.2"))
        self.assertAlmostEqual(summary["integrated_loudness"], -16.2)
        self.assertAlmostEqual(summary["sample_peak"], -1.9)
        self.assertAlmostEqual(summary["true_peak"], -1.2)
        with self.assertRaises(ValueError):
            parse_ebur128_summary("no summary block")

        norm = AudioNormalizationSettings(enabled=True, target_lufs=-16.0, true_peak=-1.5, lra=11.0)
        # Mild AAC true-peak overshoot (-1.2 dBTP vs -1.5 dBTP, within +1.0 dB tolerance and <= 0.0 dBTP)
        q_ok = evaluate_audio_quality(
            {
                "available": True,
                "integrated_loudness": -16.2,
                "loudness_range": 3.5,
                "true_peak": -1.2,
                "sample_peak": -1.4,
                "clipped_samples": 0,
                "duration": 6.0,
                "sample_rate": 48000,
                "channel_layout": "stereo",
            },
            normalization_settings=norm,
            normalization_active=True,
        )
        self.assertEqual(q_ok["validation_status"], "succeeded")
        self.assertTrue(any("overshoot" in w.lower() for w in q_ok["warnings"]))

        # Excessive true peak (> ceiling) and clipping fail
        ceiling = min(0.0, norm.true_peak + AAC_TRUE_PEAK_OVERSHOOT_TOLERANCE_DB)
        q_bad = evaluate_audio_quality(
            {
                "available": True,
                "integrated_loudness": -19.5,
                "loudness_range": 4.0,
                "true_peak": ceiling + 0.3,
                "sample_peak": 0.0,
                "clipped_samples": 12,
                "duration": 6.0,
                "sample_rate": 48000,
                "channel_layout": "stereo",
            },
            normalization_settings=norm,
            normalization_active=True,
        )
        self.assertEqual(q_bad["validation_status"], "failed")
        self.assertFalse(q_bad["checks"]["integrated_loudness_within_target"])
        self.assertFalse(q_bad["checks"]["true_peak_within_ceiling"])
        self.assertFalse(q_bad["checks"]["no_clipped_samples"])

        # Unavailable measurements fail when normalization is active
        q_unavail = evaluate_audio_quality(
            {"available": False, "integrated_loudness": None, "true_peak": None, "clipped_samples": None},
            normalization_settings=norm,
            normalization_active=True,
        )
        self.assertEqual(q_unavail["validation_status"], "failed")

    def test_missing_loudnorm_filter_pass1_and_pass2_failures_preserve_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lesson_out, cfg_path = _create_fixture(
                root,
                lesson_id="ln-fail",
                narration=[{"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 0.5}],
                normalization={"enabled": True, "targetLufs": -16.0, "truePeak": -1.5, "lra": 11.0},
            )
            _write_wav(cfg_path.parent / "audio" / "n1.wav", 1.0)
            existing = lesson_out / "ln-fail.mp4"
            existing.write_bytes(b"prior-valid-mp4-bytes")

            def _mock_probe_and_ffmpeg(cmd, *args, **kwargs):
                cmd_list = [str(c) for c in cmd]
                exe = Path(cmd_list[0]).name.lower()
                if exe in ("git", "git.exe"):
                    return subprocess.CompletedProcess(cmd_list, 0, stdout="deadbeef\n", stderr="")
                if "-version" in cmd_list:
                    return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{exe} mock\n", stderr="")
                if "-filters" in cmd_list:
                    return subprocess.CompletedProcess(cmd_list, 0, stdout=" ... volume A->A\n", stderr="")
                if "ffprobe" in exe:
                    payload = {
                        "format": {"format_name": "wav", "duration": "1.000000"},
                        "streams": [{"codec_type": "audio", "codec_name": "pcm_s16le", "sample_rate": "48000", "channels": 2, "channel_layout": "stereo", "duration": "1.000000"}],
                    }
                    return subprocess.CompletedProcess(cmd_list, 0, stdout=json.dumps(payload), stderr="")
                # FFmpeg Pass 1 vs Pass 2
                if "-f" in cmd_list and "null" in cmd_list:
                    return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr=_sample_loudnorm_stderr())
                return subprocess.CompletedProcess(cmd_list, 1, stdout="", stderr="pass2 boom")

            # Case 1: missing loudnorm capability
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("subprocess.run", side_effect=_mock_probe_and_ffmpeg):
                self.assertFalse(check_ffmpeg_filter_available("/usr/bin/ffmpeg", "loudnorm"))
                m1 = assemble_video(lesson_out)
            self.assertEqual(m1.status, "failed")
            self.assertEqual(m1.audio_normalization["validation_status"], "failed")
            self.assertEqual(existing.read_bytes(), b"prior-valid-mp4-bytes")
            self.assertEqual(m1.current_output["origin"], "preserved_from_previous_attempt")
            self.assertNotIn("audio_quality", m1.current_output)
            self.assertEqual(list(lesson_out.glob(".*.tmp.*.mp4")), [])

            # Case 2: Pass 2 fails after Pass 1 succeeds
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.audio_quality.check_ffmpeg_filter_available", return_value=True), \
                 mock.patch("subprocess.run", side_effect=_mock_probe_and_ffmpeg):
                m2 = assemble_video(lesson_out)
            self.assertEqual(m2.status, "failed")
            self.assertEqual(m2.assembly_status, "failed")
            self.assertEqual(m2.audio_normalization["processing_mode"], NORMALIZATION_PROCESSING_MODE)
            self.assertIsNotNone(m2.audio_normalization["measured_input"])
            self.assertEqual(m2.audio_normalization["validation_status"], "failed")
            self.assertEqual(existing.read_bytes(), b"prior-valid-mp4-bytes")
            self.assertEqual(list(lesson_out.glob(".*.tmp.*.mp4")), [])

            # Case 3: Invalid ducking/normalization config exits CLI code 2
            bad_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            bad_cfg["audio"]["normalization"]["targetLufs"] = 5.0
            cfg_path.write_text(json.dumps(bad_cfg), encoding="utf-8")
            with mock.patch("pipeline.video.assembler.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("pipeline.video.ffprobe.resolve_binary", side_effect=_resolve_mock), \
                 mock.patch("subprocess.run", side_effect=_mock_probe_and_ffmpeg):
                rc = assemble_cli_main([str(lesson_out)])
            self.assertEqual(rc, 2)
            bad_disk = json.loads((lesson_out / "video_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(bad_disk["audio_normalization"]["validation_status"], "failed")
            self.assertIn("targetLufs", bad_disk["last_attempt"]["error"])


_HAS_REAL_FFMPEG = (
    (bool(os.environ.get("MATHPRO_FFMPEG_BINARY")) or shutil.which("ffmpeg") is not None)
    and (bool(os.environ.get("MATHPRO_FFPROBE_BINARY")) or shutil.which("ffprobe") is not None)
)


def _decode_window_rms_db(mp4_path: Path, start_s: float, dur_s: float) -> float:
    ffmpeg_bin = os.environ.get("MATHPRO_FFMPEG_BINARY") or shutil.which("ffmpeg")
    assert ffmpeg_bin is not None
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
    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32767.0
    return 20.0 * math.log10(max(rms, 1e-9))


@unittest.skipUnless(
    _HAS_REAL_FFMPEG,
    "FFmpeg and FFprobe not found on PATH (or via MATHPRO_FFMPEG_BINARY / MATHPRO_FFPROBE_BINARY).",
)
class TestAudioQualityRealFFmpegIntegration(unittest.TestCase):
    def test_bgm_ducking_reduction_restore_and_overlapping_narration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Single narration [1.8, 3.2], attack=0.2, release=0.8 -> fully ducked [2.0, 3.2], restored >= 4.0
            lesson_out, cfg_path = _create_fixture(
                root,
                lesson_id="real-duck-single",
                frame_count=12,  # 6.0s
                narration=[{"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 1.8}],
                bgm={"id": "bg", "file": "audio/bg.wav", "start": 0.0, "volume": 0.4, "loop": True},
                ducking={"enabled": True, "duckingDb": -12.0, "attack": 0.2, "release": 0.8},
            )
            # Use silent narration WAV so measured window [2.2, 3.0] directly isolates ducked BGM!
            _write_wav(cfg_path.parent / "audio" / "n1.wav", 1.4, freq_hz=440.0, amplitude=0.0)
            _write_wav(cfg_path.parent / "audio" / "bg.wav", 1.0, freq_hz=220.0, amplitude=0.7)

            m = assemble_video(lesson_out)
            self.assertEqual(m.status, "succeeded", msg=m.error)
            self.assertTrue(m.audio_ducking["active"])
            self.assertEqual(m.audio_ducking["policy"], DUCKING_POLICY)
            mp4 = lesson_out / "real-duck-single.mp4"
            pre_db = _decode_window_rms_db(mp4, 0.4, 0.8)
            during_db = _decode_window_rms_db(mp4, 2.2, 0.8)
            post_db = _decode_window_rms_db(mp4, 4.4, 0.8)
            drop_db = pre_db - during_db
            self.assertGreater(drop_db, 9.5, msg=f"Expected ~12dB ducking drop, got {drop_db:.2f}dB")
            self.assertLess(abs(post_db - pre_db), 1.5, msg=f"BGM did not restore: pre={pre_db:.2f}, post={post_db:.2f}")

            # Overlapping narration clips [1.4, 2.8] and [2.4, 3.6] -> merged [1.4, 3.6], NOT -24 dB
            ov_out, ov_cfg = _create_fixture(
                root,
                lesson_id="real-duck-overlap",
                frame_count=12,
                narration=[
                    {"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 1.4},
                    {"id": "n2", "sceneId": "s1", "file": "audio/n2.wav", "start": 2.4},
                ],
                bgm=[
                    {"id": "bg1", "file": "audio/bg1.wav", "start": 0.0, "volume": 0.35, "loop": True},
                    {"id": "bg2", "file": "audio/bg2.wav", "start": 0.0, "volume": 0.25, "loop": True},
                ],
                ducking={"enabled": True, "duckingDb": -12.0, "attack": 0.2, "release": 0.6},
            )
            _write_wav(ov_cfg.parent / "audio" / "n1.wav", 1.4, amplitude=0.0)
            _write_wav(ov_cfg.parent / "audio" / "n2.wav", 1.2, amplitude=0.0)
            _write_wav(ov_cfg.parent / "audio" / "bg1.wav", 1.0, freq_hz=220.0, amplitude=0.7)
            _write_wav(ov_cfg.parent / "audio" / "bg2.wav", 1.0, freq_hz=330.0, amplitude=0.6)
            m_ov = assemble_video(ov_out)
            self.assertEqual(m_ov.status, "succeeded", msg=m_ov.error)
            self.assertEqual(len(m_ov.audio_ducking["narration_intervals"]), 1)
            ov_mp4 = ov_out / "real-duck-overlap.mp4"
            ov_pre = _decode_window_rms_db(ov_mp4, 0.3, 0.6)
            ov_mid = _decode_window_rms_db(ov_mp4, 2.5, 0.6)
            ov_post = _decode_window_rms_db(ov_mp4, 4.6, 0.6)
            ov_drop = ov_pre - ov_mid
            self.assertGreater(ov_drop, 9.5, msg=f"Multi-BGM duck drop too small: {ov_drop:.2f}dB")
            self.assertLess(ov_drop, 15.0, msg=f"Overlapping narration double-ducked BGM: {ov_drop:.2f}dB")
            self.assertLess(abs(ov_post - ov_pre), 1.5, msg=f"Multi-BGM did not restore: {ov_pre:.2f} vs {ov_post:.2f}")

    def test_sfx_unaffected_by_ducking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            common = {
                "frame_count": 10,
                "narration": [{"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 1.0}],
                "bgm": {"id": "bg", "file": "audio/bg.wav", "start": 0.0, "volume": 0.05, "loop": True},
                "sfx": [{"id": "fx", "sceneId": "s1", "file": "audio/fx.wav", "start": 1.5, "volume": 0.8}],
            }
            off_out, off_cfg = _create_fixture(root, lesson_id="sfx-no-duck", ducking={"enabled": False}, **common)
            on_out, on_cfg = _create_fixture(
                root, lesson_id="sfx-with-duck", ducking={"enabled": True, "duckingDb": -18.0, "attack": 0.1, "release": 0.4}, **common
            )
            for cfg_path in (off_cfg, on_cfg):
                _write_wav(cfg_path.parent / "audio" / "n1.wav", 1.8, amplitude=0.0)
                _write_wav(cfg_path.parent / "audio" / "bg.wav", 1.0, freq_hz=180.0, amplitude=0.5)
                _write_wav(cfg_path.parent / "audio" / "fx.wav", 0.8, freq_hz=880.0, amplitude=0.8)

            self.assertEqual(assemble_video(off_out).status, "succeeded")
            self.assertEqual(assemble_video(on_out).status, "succeeded")
            rms_off = _decode_window_rms_db(off_out / "sfx-no-duck.mp4", 1.6, 0.5)
            rms_on = _decode_window_rms_db(on_out / "sfx-with-duck.mp4", 1.6, 0.5)
            self.assertLess(abs(rms_on - rms_off), 1.0, msg=f"SFX affected by ducking: off={rms_off:.2f}dB, on={rms_on:.2f}dB")

    def test_two_pass_loudnorm_full_mix_and_failed_silent_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            full_out, full_cfg = _create_fixture(
                root,
                lesson_id="real-loudnorm",
                frame_count=12,  # 6.0s
                narration=[{"id": "n1", "sceneId": "s1", "file": "audio/n1.wav", "start": 0.8}],
                bgm={"id": "bg", "file": "audio/bg.wav", "start": 0.0, "volume": 0.25, "loop": True, "fadeIn": 0.2, "fadeOut": 0.3},
                sfx=[{"id": "fx", "sceneId": "s1", "file": "audio/fx.wav", "start": 3.5, "volume": 0.5, "fadeOut": 0.2}],
                ducking={"enabled": True, "duckingDb": -12.0, "attack": 0.2, "release": 0.6},
                normalization={"enabled": True, "targetLufs": -16.0, "truePeak": -1.5, "lra": 11.0},
            )
            _write_wav(full_cfg.parent / "audio" / "n1.wav", 2.0, freq_hz=440.0, amplitude=0.35)
            _write_wav(full_cfg.parent / "audio" / "bg.wav", 1.0, freq_hz=220.0, amplitude=0.3)
            _write_wav(full_cfg.parent / "audio" / "fx.wav", 0.7, freq_hz=880.0, amplitude=0.45)

            m = assemble_video(full_out)
            self.assertEqual(m.status, "succeeded", msg=m.error)
            self.assertTrue(validate_existing_video(full_out).valid)
            self.assertEqual(m.audio_normalization["processing_mode"], NORMALIZATION_PROCESSING_MODE)
            self.assertEqual(m.audio_normalization["validation_status"], "succeeded")
            self.assertIsNotNone(m.audio_normalization["measured_input"])
            self.assertIsNotNone(m.audio_normalization["measured_output"])
            self.assertIsNotNone(m.audio_normalization["applied_gain"])
            q = m.audio_quality
            self.assertEqual(q["validation_status"], "succeeded")
            self.assertLessEqual(abs(q["integrated_loudness"] - (-16.0)), 1.5, msg=f"Quality: {q}")
            self.assertLessEqual(q["true_peak"], 0.0, msg=f"True peak exceeded 0 dBTP: {q}")
            self.assertIsNotNone(q["sample_peak"])
            self.assertEqual(q["clipped_samples"], 0, msg=f"Unexpected clipping: {q}")
            self.assertEqual(q["sample_rate"], 48000)
            self.assertEqual(q["channel_layout"], "stereo")
            self.assertAlmostEqual(q["duration"], 6.0, delta=0.15)
            self.assertEqual(m.current_output["audio_quality"]["integrated_loudness"], q["integrated_loudness"])

            # Completely silent audio with normalization enabled fails Pass 1 (-inf) and preserves MP4
            mp4 = full_out / "real-loudnorm.mp4"
            saved_bytes = mp4.read_bytes()
            _write_wav(full_cfg.parent / "audio" / "n1.wav", 2.0, amplitude=0.0)
            _write_wav(full_cfg.parent / "audio" / "bg.wav", 1.0, amplitude=0.0)
            _write_wav(full_cfg.parent / "audio" / "fx.wav", 0.7, amplitude=0.0)

            m_fail = assemble_video(full_out)
            self.assertEqual(m_fail.status, "failed")
            self.assertEqual(m_fail.audio_normalization["validation_status"], "failed")
            self.assertEqual(mp4.read_bytes(), saved_bytes)
            disk = json.loads((full_out / "video_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["last_attempt"]["status"], "failed")
            self.assertEqual(disk["current_output"]["origin"], "preserved_from_previous_attempt")
            self.assertTrue(disk["current_output"]["verified"])
            self.assertNotIn("audio_quality", disk["current_output"])
            self.assertEqual(list(full_out.glob(".*.tmp.*.mp4")), [])


class _ChunkedReader:
    """Minimal binary stream returning pre-split or generated chunks and recording read sizes."""

    def __init__(self, chunks) -> None:
        self._iter = iter(chunks)
        self.read_sizes: List[int] = []
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        if self.closed:
            raise ValueError("I/O operation on closed stream")
        try:
            return next(self._iter)
        except StopIteration:
            return b""

    def close(self) -> None:
        self.closed = True


class _FakePopen:
    """Minimal subprocess.Popen double for streaming measure_audio_quality() tests."""

    def __init__(
        self,
        stdout_stream: _ChunkedReader,
        stderr_bytes: bytes,
        *,
        returncode: int = 0,
        initially_running: bool = False,
        timeout_on_first_wait: bool = False,
    ) -> None:
        self.stdout = stdout_stream
        self.stderr = _ChunkedReader([stderr_bytes]) if stderr_bytes else _ChunkedReader([])
        self._final_returncode = returncode
        self._running = initially_running
        self._timeout_on_first_wait = timeout_on_first_wait
        self.terminate_called = False
        self.kill_called = False
        self.wait_calls: List[Optional[float]] = []

    def poll(self) -> Optional[int]:
        return None if self._running else self._final_returncode

    def wait(self, timeout: Optional[float] = None) -> int:
        self.wait_calls.append(timeout)
        if self._timeout_on_first_wait:
            self._timeout_on_first_wait = False
            raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=timeout or 0.0)
        self._running = False
        return self._final_returncode

    def terminate(self) -> None:
        self.terminate_called = True
        if not self._timeout_on_first_wait:
            self._running = False

    def kill(self) -> None:
        self.kill_called = True
        self._running = False


class TestStreamingAudioQualityMeasurement(unittest.TestCase):
    _PROBE_META = {
        "audio_duration": 6.0,
        "audio_sample_rate": 48000,
        "audio_channel_layout": "stereo",
    }

    def test_pcm_processed_incrementally_not_buffered(self) -> None:
        chunk_bytes = _PCM_READ_CHUNK_BYTES  # 64 KiB
        chunk_count = 256  # 16 MiB total f32le PCM
        samples_per_chunk = chunk_bytes // 4
        quiet_chunk = struct.pack("<f", 0.25) * samples_per_chunk
        clipped_indices = {
            0: 2,
            127: 3,
            255: 1,
        }
        expected_clipped = sum(clipped_indices.values())

        def _make_chunks():
            for idx in range(chunk_count):
                count = clipped_indices.get(idx, 0)
                if count == 0:
                    yield quiet_chunk
                else:
                    buf = bytearray(quiet_chunk)
                    for pos in range(count):
                        val = 1.0 if pos % 2 == 0 else -1.25
                        struct.pack_into("<f", buf, pos * 4, val)
                    yield bytes(buf)

        stderr_bytes = _sample_ebur128_stderr(
            integrated="-16.0", lra="4.5", sample_peak="0.0", true_peak="0.2"
        ).encode("utf-8")
        stdout_reader = _ChunkedReader(_make_chunks())
        fake_proc = _FakePopen(stdout_reader, stderr_bytes, returncode=0)

        tracemalloc.start()
        try:
            with mock.patch(
                "pipeline.video.audio_quality.subprocess.Popen",
                return_value=fake_proc,
            ) as mock_popen, mock.patch(
                "pipeline.video.audio_quality.subprocess.run",
                side_effect=AssertionError("subprocess.run must not be called"),
            ):
                report = measure_audio_quality(
                    Path("dummy.mp4"),
                    ffmpeg_binary="ffmpeg",
                    probe_meta=self._PROBE_META,
                )
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        mock_popen.assert_called_once()
        self.assertTrue(all(0 < s <= _PCM_READ_CHUNK_BYTES for s in stdout_reader.read_sizes))
        self.assertGreaterEqual(len(stdout_reader.read_sizes), chunk_count)
        self.assertLess(
            peak_bytes,
            4 * 1024 * 1024,
            msg=f"Expected bounded memory usage (<4 MiB) for 16 MiB stream, got {peak_bytes} bytes",
        )
        self.assertTrue(fake_proc.stdout.closed)
        self.assertTrue(fake_proc.stderr.closed)
        self.assertEqual(
            report,
            {
                "available": True,
                "integrated_loudness": -16.0,
                "loudness_range": 4.5,
                "true_peak": 0.2,
                "sample_peak": 0.0,
                "clipped_samples": expected_clipped,
                "duration": 6.0,
                "sample_rate": 48000,
                "channel_layout": "stereo",
                "validation_status": "measured",
                "checks": {},
                "warnings": [],
                "errors": [],
                "error": None,
            },
        )

    def test_float32_samples_crossing_chunk_boundaries_and_little_endian(self) -> None:
        samples = [0.0, 0.5, -0.999, 1.0, -1.0, 0.25, 1.25, -1.75, 0.9999, -0.5]
        # Verify each clipped value differs sharply under big-endian interpretation.
        raw_stream = b"".join(struct.pack("<f", s) for s in samples)
        pattern = [1, 2, 1, 3, 5, 2, 2, 1, 1, 1, 1, 7, 3]
        chunks: List[bytes] = []
        offset = 0
        idx = 0
        while offset < len(raw_stream):
            step = pattern[idx % len(pattern)]
            chunks.append(raw_stream[offset : offset + step])
            offset += step
            idx += 1

        stderr_bytes = _sample_ebur128_stderr().encode("utf-8")
        fake_proc = _FakePopen(_ChunkedReader(chunks), stderr_bytes, returncode=0)
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=fake_proc):
            report = measure_audio_quality(
                Path("boundary.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertTrue(report["available"])
        self.assertEqual(report["clipped_samples"], 4)

        # Simulate big-endian host byteswap path: byteswap native float32 samples before scanning.
        be_like = bytearray()
        for s in samples:
            b = struct.pack(">f", s) if sys.byteorder == "little" else struct.pack("<f", s)
            be_like.extend(b)
        with mock.patch("pipeline.video.audio_quality.sys.byteorder", "big"):
            self.assertEqual(_scan_f32le_chunk(bytes(be_like)), 4)

        # Truncated trailing bytes (2 leftover bytes) with exit code 0 -> invalid PCM report.
        truncated_proc = _FakePopen(
            _ChunkedReader([raw_stream + b"\x00\x01"]),
            stderr_bytes,
            returncode=0,
        )
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=truncated_proc):
            trunc_report = measure_audio_quality(
                Path("truncated.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertFalse(trunc_report["available"])
        self.assertEqual(trunc_report["validation_status"], "unavailable")
        self.assertIsNone(trunc_report["clipped_samples"])
        self.assertIn("truncated", trunc_report["error"].lower())

    def test_clipped_samples_and_empty_pcm_semantics(self) -> None:
        norm = AudioNormalizationSettings(enabled=True, target_lufs=-16.0, true_peak=-1.5, lra=11.0)
        stderr_bytes = _sample_ebur128_stderr(
            integrated="-16.0", lra="3.0", sample_peak="-1.6", true_peak="-1.6"
        ).encode("utf-8")

        # Clean stream (0 clipped)
        clean_bytes = struct.pack("<4f", 0.0, 0.5, -0.5, 0.999)
        clean_proc = _FakePopen(_ChunkedReader([clean_bytes]), stderr_bytes, returncode=0)
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=clean_proc):
            clean_report = measure_audio_quality(
                Path("clean.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertTrue(clean_report["available"])
        self.assertEqual(clean_report["clipped_samples"], 0)
        clean_eval = evaluate_audio_quality(
            clean_report, normalization_settings=norm, normalization_active=True
        )
        self.assertEqual(clean_eval["validation_status"], "succeeded")
        self.assertTrue(clean_eval["checks"]["no_clipped_samples"])

        # Clipped stream (|x| >= 1.0)
        clipped_bytes = struct.pack("<5f", 0.2, 1.0, -1.0, 1.5, -0.3)
        clip_proc = _FakePopen(_ChunkedReader([clipped_bytes]), stderr_bytes, returncode=0)
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=clip_proc):
            clip_report = measure_audio_quality(
                Path("clip.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertTrue(clip_report["available"])
        self.assertEqual(clip_report["clipped_samples"], 3)
        clip_eval_on = evaluate_audio_quality(
            clip_report, normalization_settings=norm, normalization_active=True
        )
        self.assertEqual(clip_eval_on["validation_status"], "failed")
        self.assertFalse(clip_eval_on["checks"]["no_clipped_samples"])
        clip_eval_off = evaluate_audio_quality(
            clip_report, normalization_settings=norm, normalization_active=False
        )
        self.assertEqual(clip_eval_off["validation_status"], "measured")
        self.assertTrue(any("clipped" in w.lower() for w in clip_eval_off["warnings"]))

        # Empty stdout with valid stderr summary
        empty_proc = _FakePopen(_ChunkedReader([]), stderr_bytes, returncode=0)
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=empty_proc):
            empty_report = measure_audio_quality(
                Path("empty.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertTrue(empty_report["available"])
        self.assertIsNone(empty_report["clipped_samples"])

    def test_invalid_non_finite_pcm_samples_rejected(self) -> None:
        norm = AudioNormalizationSettings(enabled=True, target_lufs=-16.0, true_peak=-1.5, lra=11.0)
        stderr_bytes = _sample_ebur128_stderr().encode("utf-8")
        nan_bytes = struct.pack("<f", float("nan"))
        cases = [
            ("nan_mid", [struct.pack("<4f", 0.0, 0.25, float("nan"), -0.25)]),
            ("nan_split", [struct.pack("<f", 0.1) + nan_bytes[:2], nan_bytes[2:] + struct.pack("<f", -0.1)]),
            ("pos_inf", [struct.pack("<3f", 0.1, float("inf"), 0.2)]),
            ("neg_inf", [struct.pack("<3f", 0.1, float("-inf"), 0.2)]),
            ("pos_and_neg_inf", [struct.pack("<2f", float("inf"), float("-inf"))]),
        ]
        for label, chunks in cases:
            with self.subTest(case=label):
                fake_proc = _FakePopen(
                    _ChunkedReader(chunks),
                    stderr_bytes,
                    returncode=0,
                    initially_running=True,
                )
                with mock.patch(
                    "pipeline.video.audio_quality.subprocess.Popen", return_value=fake_proc
                ):
                    report = measure_audio_quality(
                        Path("invalid.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
                    )
                self.assertFalse(report["available"])
                self.assertEqual(report["validation_status"], "unavailable")
                self.assertIsNone(report["clipped_samples"])
                self.assertIsNotNone(report["error"])
                self.assertIn("non-finite", report["error"].lower())
                self.assertEqual(report["errors"], [report["error"]])
                self.assertTrue(fake_proc.terminate_called)
                self.assertTrue(fake_proc.stdout.closed)
                self.assertTrue(fake_proc.stderr.closed)

                eval_norm = evaluate_audio_quality(
                    report, normalization_settings=norm, normalization_active=True
                )
                self.assertEqual(eval_norm["validation_status"], "failed")
                eval_no_norm = evaluate_audio_quality(
                    report, normalization_settings=norm, normalization_active=False
                )
                self.assertEqual(eval_no_norm["validation_status"], "unavailable")

    def test_large_finite_float32_samples_not_rejected_by_sum_overflow(self) -> None:
        flt_max = struct.unpack("<f", b"\xff\xff\x7f\x7f")[0]
        self.assertTrue(math.isfinite(flt_max))
        samples = [0.0, flt_max, flt_max, flt_max, flt_max, -0.5, -flt_max, -flt_max, 0.25]
        raw = struct.pack(f"<{len(samples)}f", *samples)

        with mock.patch("builtins.sum", side_effect=AssertionError("sum() must not be used")):
            self.assertEqual(_scan_f32le_chunk(raw), 6)

        stderr_bytes = _sample_ebur128_stderr().encode("utf-8")
        fake_proc = _FakePopen(_ChunkedReader([raw]), stderr_bytes, returncode=0)
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=fake_proc):
            report = measure_audio_quality(
                Path("large_finite.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertTrue(report["available"])
        self.assertEqual(report["clipped_samples"], 6)
        self.assertEqual(report["validation_status"], "measured")
        self.assertIsNone(report["error"])

        for label, bad_val in (
            ("nan", float("nan")),
            ("pos_inf", float("inf")),
            ("neg_inf", float("-inf")),
        ):
            with self.subTest(bad_val=label):
                with self.assertRaises(ValueError):
                    _scan_f32le_chunk(struct.pack("<f", bad_val))

    def test_ffmpeg_failure_cleanup_and_concurrent_real_pipe_draining(self) -> None:
        # 1. Non-zero exit code with partial unaligned stdout reports FFmpeg failure (not truncation).
        fail_proc = _FakePopen(
            _ChunkedReader([b"\x01\x02"]),
            b"decoder boom\n",
            returncode=1,
        )
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=fail_proc):
            fail_report = measure_audio_quality(
                Path("bad.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertFalse(fail_report["available"])
        self.assertIn("decoder boom", fail_report["error"])
        self.assertTrue(fail_proc.stdout.closed)
        self.assertTrue(fail_proc.stderr.closed)

        # 2. Popen raising OSError returns unavailable report.
        with mock.patch(
            "pipeline.video.audio_quality.subprocess.Popen",
            side_effect=OSError("ffmpeg missing"),
        ):
            oserr_report = measure_audio_quality(
                Path("missing.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertFalse(oserr_report["available"])
        self.assertIn("ffmpeg missing", oserr_report["error"])

        # 3. Terminate timeout escalates to kill() and closes pipes.
        hung_proc = _FakePopen(
            _ChunkedReader([struct.pack("<f", float("nan"))]),
            _sample_ebur128_stderr().encode("utf-8"),
            returncode=0,
            initially_running=True,
            timeout_on_first_wait=True,
        )
        with mock.patch("pipeline.video.audio_quality.subprocess.Popen", return_value=hung_proc):
            hung_report = measure_audio_quality(
                Path("hung.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertFalse(hung_report["available"])
        self.assertTrue(hung_proc.terminate_called)
        self.assertTrue(hung_proc.kill_called)
        self.assertTrue(hung_proc.stdout.closed)
        self.assertTrue(hung_proc.stderr.closed)

        # 4. Real OS pipes: interleave >256 KiB stderr + valid Summary with >512 KiB stdout PCM.
        child_code = (
            "import struct, sys\n"
            "line = b'[Parsed_ebur128_0 @ 0x1] t: 1.0  I: -16.0 LUFS  M: -16.0  LRA: 4.0 LU\\n'\n"
            "pcm_quiet = struct.pack('<f', 0.2) * 1024\n"
            "pcm_clip = struct.pack('<4f', 1.0, -1.0, 1.5, 0.1)\n"
            "for i in range(130):\n"
            "    sys.stderr.buffer.write(line * 30)\n"
            "    sys.stderr.buffer.flush()\n"
            "    sys.stdout.buffer.write(pcm_quiet)\n"
            "    if i in (0, 64, 129):\n"
            "        sys.stdout.buffer.write(pcm_clip)\n"
            "    sys.stdout.buffer.flush()\n"
            "summary = (\n"
            "    '[Parsed_ebur128_0 @ 0x1] Summary:\\n\\n'\n"
            "    '  Integrated loudness:\\n    I:         -16.2 LUFS\\n\\n'\n"
            "    '  Loudness range:\\n    LRA:         3.8 LU\\n\\n'\n"
            "    '  Sample peak:\\n    Peak:      -1.2 dBFS\\n\\n'\n"
            "    '  True peak:\\n    Peak:      -1.0 dBFS\\n'\n"
            ").encode('utf-8')\n"
            "sys.stderr.buffer.write(summary)\n"
            "sys.stderr.buffer.flush()\n"
        )
        real_popen = subprocess.Popen

        def _spawn_interleaved(_cmd, **kwargs):
            return real_popen([sys.executable, "-c", child_code], **kwargs)

        with mock.patch(
            "pipeline.video.audio_quality.subprocess.Popen",
            side_effect=_spawn_interleaved,
        ):
            pipe_report = measure_audio_quality(
                Path("realpipe.mp4"), ffmpeg_binary="ffmpeg", probe_meta=self._PROBE_META
            )
        self.assertTrue(pipe_report["available"], msg=pipe_report.get("error"))
        self.assertAlmostEqual(pipe_report["integrated_loudness"], -16.2)
        self.assertAlmostEqual(pipe_report["loudness_range"], 3.8)
        self.assertAlmostEqual(pipe_report["sample_peak"], -1.2)
        self.assertAlmostEqual(pipe_report["true_peak"], -1.0)
        self.assertEqual(pipe_report["clipped_samples"], 9)


if __name__ == "__main__":
    unittest.main()
