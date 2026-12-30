"""Deterministic FFmpeg MP4 assembly with atomic promotion and FFprobe validation."""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pipeline.config_loader import ENGINE_ROOT
from pipeline.renderer.frame_renderer import get_git_commit_sha, write_manifest_atomic
from pipeline.renderer.frame_scheduler import normalize_capture_format
from pipeline.renderer.frame_validator import validate_rendered_frames
from pipeline.video.ffprobe import (
    BinaryNotFoundError,
    VideoAssemblyError,
    get_binary_version,
    probe_video,
    resolve_binary,
    validate_video_file,
)
from pipeline.video.audio_quality import (
    AudioDuckingError,
    AudioNormalizationConfigError,
    AudioNormalizationExecutionError,
    append_loudnorm_pass2_filter,
    build_ducking_manifest,
    build_empty_normalization_manifest,
    build_empty_quality_manifest,
    evaluate_audio_quality,
    load_and_validate_ducking,
    load_and_validate_normalization,
    measure_audio_quality,
    parse_loudnorm_json,
    run_loudnorm_pass1,
)
from pipeline.video.audio_tracks import (
    BgmSfxError,
    build_master_audio_filter_complex,
    load_and_validate_bgm_and_sfx,
)
from pipeline.video.models import (
    AudioDuckingSettings,
    AudioEncodingSettings,
    AudioNormalizationSettings,
    BgmTrackSpec,
    NarrationClipSpec,
    SfxClipSpec,
    VideoEncodingSettings,
    VideoManifest,
    VideoValidationResult,
)
from pipeline.video.narration import (
    NarrationError,
    load_and_validate_narration,
)

SUPPORTED_CODECS = ("libx264", "libx265")
SUPPORTED_PRESETS = (
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
)
SUPPORTED_PIXEL_FORMATS = ("yuv420p", "yuv422p", "yuv444p", "yuv420p10le")

DEFAULT_CODEC = "libx264"
DEFAULT_PIXEL_FORMAT = "yuv420p"
DEFAULT_CRF = 18
DEFAULT_PRESET = "medium"


class SourceFrameError(VideoAssemblyError):
    """Raised when the Stage 4.1 frame manifest or rendered frame sequence is invalid."""


class VideoConfigError(VideoAssemblyError):
    """Raised when requested video encoding settings or paths are invalid."""


class FFmpegExecutionError(VideoAssemblyError):
    """Raised when FFmpeg fails during MP4 assembly."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_frame_manifest_path(source: str | Path) -> Path:
    """Resolve a Stage 4.1 render_manifest.json path from a file or lesson output dir."""
    path = Path(source).resolve()
    if path.is_dir():
        candidate = path / "render_manifest.json"
        if not candidate.is_file():
            raise SourceFrameError(
                f"Frame render manifest not found in directory: '{candidate}'."
            )
        return candidate
    if path.is_file():
        return path
    raise SourceFrameError(
        f"Source frame manifest or output directory does not exist: '{path}'."
    )


def _require_pos_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise SourceFrameError(f"Frame manifest field '{name}' must be a positive integer (got {value!r}).")
    return value


def _require_pos_float(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) <= 0:
        raise SourceFrameError(f"Frame manifest field '{name}' must be a positive number (got {value!r}).")
    return float(value)


def load_and_verify_source_frames(source: str | Path) -> Tuple[Dict[str, Any], Path, Path]:
    """Load Stage 4.1 render_manifest.json and re-verify rendered frames on disk."""
    manifest_path = resolve_frame_manifest_path(source)
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceFrameError(
            f"Failed to parse frame render manifest '{manifest_path}': {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise SourceFrameError(f"Frame render manifest root must be a JSON object: '{manifest_path}'.")

    if data.get("status") != "succeeded":
        raise SourceFrameError(
            f"Source frame render has status '{data.get('status')}' (must be 'succeeded'). "
            f"Error: {data.get('error') or 'none recorded'}"
        )

    validation = data.get("validation")
    if not isinstance(validation, dict) or validation.get("valid") is not True:
        raise SourceFrameError(
            f"Source frame manifest '{manifest_path}' does not have validation.valid == true."
        )

    lesson_id = data.get("lesson_id")
    if not isinstance(lesson_id, str) or not lesson_id.strip():
        raise SourceFrameError("Frame render manifest is missing a valid 'lesson_id'.")
    if "/" in lesson_id or "\\" in lesson_id or ".." in lesson_id:
        raise SourceFrameError(f"Unsafe 'lesson_id' in frame render manifest: {lesson_id!r}.")

    total_frames = _require_pos_int("total_expected_frames", data.get("total_expected_frames"))
    rendered_count = _require_pos_int("rendered_frame_count", data.get("rendered_frame_count"))
    if rendered_count != total_frames:
        raise SourceFrameError(
            f"Source frame render is incomplete: {rendered_count}/{total_frames} frames valid."
        )

    failed_indices = data.get("failed_frame_indices")
    if failed_indices:
        raise SourceFrameError(
            f"Source frame manifest reports failed frame indices: {failed_indices[:20]}."
        )

    fps = _require_pos_int("fps", data.get("fps"))
    duration = _require_pos_float("duration", data.get("duration"))
    res = data.get("resolution")
    if not isinstance(res, dict):
        raise SourceFrameError("Frame render manifest is missing 'resolution' object.")
    width = _require_pos_int("resolution.width", res.get("width"))
    height = _require_pos_int("resolution.height", res.get("height"))

    try:
        capture_format = normalize_capture_format(data.get("capture_format", ""))
    except ValueError as exc:
        raise SourceFrameError(
            f"Invalid 'capture_format' in frame render manifest: {exc}"
        ) from exc

    frames_dir = manifest_path.parent / "frames"
    frame_check = validate_rendered_frames(
        frames_dir=frames_dir,
        total_frames=total_frames,
        expected_width=width,
        expected_height=height,
        capture_format=capture_format,
    )
    if not frame_check.valid:
        preview = "; ".join(frame_check.errors[:10])
        raise SourceFrameError(
            f"Source frame sequence on disk failed integrity validation "
            f"({frame_check.valid_frames}/{total_frames} valid): {preview}"
        )

    # Return normalized values copy without mutating caller's dict unexpectedly
    verified = dict(data)
    verified["fps"] = fps
    verified["duration"] = duration
    verified["total_expected_frames"] = total_frames
    verified["rendered_frame_count"] = rendered_count
    verified["resolution"] = {"width": width, "height": height}
    verified["capture_format"] = capture_format
    return verified, manifest_path, frames_dir


def _load_lesson_video_defaults(frame_manifest: Dict[str, Any]) -> Dict[str, Any]:
    config_path = frame_manifest.get("config_path")
    if not isinstance(config_path, str) or not config_path.strip():
        return {}
    path = Path(config_path)
    if not path.is_file():
        return {}
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    video = cfg.get("video") if isinstance(cfg, dict) else None
    return video if isinstance(video, dict) else {}


def resolve_encoding_settings(
    frame_manifest: Dict[str, Any],
    *,
    codec: Optional[str] = None,
    pixel_format: Optional[str] = None,
    crf: Optional[int] = None,
    preset: Optional[str] = None,
) -> VideoEncodingSettings:
    """Resolve and strictly validate encoding settings from config defaults and overrides."""
    defaults = _load_lesson_video_defaults(frame_manifest)

    eff_codec = str(codec if codec is not None else defaults.get("codec", DEFAULT_CODEC)).strip().lower()
    eff_pix_fmt = str(
        pixel_format if pixel_format is not None else defaults.get("pixelFormat", DEFAULT_PIXEL_FORMAT)
    ).strip().lower()
    eff_crf_raw = crf if crf is not None else defaults.get("crf", DEFAULT_CRF)
    eff_preset = str(
        preset if preset is not None else defaults.get("preset", DEFAULT_PRESET)
    ).strip().lower()

    if eff_codec not in SUPPORTED_CODECS:
        raise VideoConfigError(
            f"Unsupported video codec '{eff_codec}'. Supported codecs: {', '.join(SUPPORTED_CODECS)}."
        )
    if eff_preset not in SUPPORTED_PRESETS:
        raise VideoConfigError(
            f"Unsupported FFmpeg preset '{eff_preset}'. Supported presets: {', '.join(SUPPORTED_PRESETS)}."
        )
    if eff_pix_fmt not in SUPPORTED_PIXEL_FORMATS:
        raise VideoConfigError(
            f"Unsupported pixel format '{eff_pix_fmt}'. Supported formats: {', '.join(SUPPORTED_PIXEL_FORMATS)}."
        )
    if isinstance(eff_crf_raw, bool) or not isinstance(eff_crf_raw, int) or not (0 <= eff_crf_raw <= 51):
        raise VideoConfigError(f"CRF must be an integer between 0 and 51 (got {eff_crf_raw!r}).")

    res = frame_manifest.get("resolution") or {}
    width = res.get("width", 0)
    height = res.get("height", 0)
    if eff_pix_fmt == "yuv420p" and (width % 2 != 0 or height % 2 != 0):
        raise VideoConfigError(
            f"Pixel format 'yuv420p' requires even dimensions (got {width}x{height})."
        )

    return VideoEncodingSettings(
        codec=eff_codec,
        pixel_format=eff_pix_fmt,
        crf=eff_crf_raw,
        preset=eff_preset,
    )


def build_ffmpeg_command(
    *,
    ffmpeg_binary: str,
    frames_dir: Path,
    capture_format: str,
    fps: int,
    total_frames: int,
    settings: VideoEncodingSettings,
    output_path: Path,
    narration_clips: Optional[Sequence[NarrationClipSpec]] = None,
    bgm_tracks: Optional[Sequence[BgmTrackSpec]] = None,
    sfx_clips: Optional[Sequence[SfxClipSpec]] = None,
    audio_settings: Optional[AudioEncodingSettings] = None,
    filter_complex: Optional[str] = None,
    loglevel: str = "error",
    nostats: bool = False,
) -> List[str]:
    """Construct a safe list-argument FFmpeg command for deterministic CFR MP4 assembly.

    When no audio inputs are provided, emits the exact Stage 4.2 silent command (``-an``).
    When narration, BGM, and/or SFX inputs are provided, appends inputs in canonical order
    (narration, BGM with ``-stream_loop -1`` when ``loops_applied``, SFX) and muxes with ``-t``.
    """
    pattern = str(Path(frames_dir) / f"frame_%05d.{capture_format}")
    cmd = [
        ffmpeg_binary,
        "-hide_banner",
    ]
    if nostats:
        cmd.append("-nostats")
    cmd.extend(
        [
            "-loglevel",
            str(loglevel),
            "-y",
            "-framerate",
            str(int(fps)),
            "-start_number",
            "0",
            "-i",
            pattern,
        ]
    )
    narr_list = list(narration_clips or ())
    bgm_list = list(bgm_tracks or ())
    sfx_list = list(sfx_clips or ())
    if not (narr_list or bgm_list or sfx_list):
        cmd.extend(
            [
                "-frames:v",
                str(int(total_frames)),
                "-c:v",
                settings.codec,
                "-preset",
                settings.preset,
                "-crf",
                str(int(settings.crf)),
                "-pix_fmt",
                settings.pixel_format,
                "-r",
                str(int(fps)),
                "-vsync",
                "cfr",
                "-an",
                "-movflags",
                "+faststart",
                str(output_path),
            ]
        )
        return cmd

    if audio_settings is None:
        raise ValueError("audio_settings is required when audio inputs are provided.")
    if not filter_complex:
        raise ValueError("filter_complex is required when audio inputs are provided.")

    for clip in narr_list:
        cmd.extend(["-i", str(clip.resolved_path)])
    for track in bgm_list:
        if track.loops_applied:
            cmd.extend(["-stream_loop", "-1"])
        cmd.extend(["-i", str(track.resolved_path)])
    for sfx in sfx_list:
        cmd.extend(["-i", str(sfx.resolved_path)])

    # Use -t (exact scheduled duration) instead of -frames:v when muxing audio:
    # FFmpeg stops the entire output mux loop early if -frames:v finishes before
    # the filtered audio stream, truncating the AAC track.
    scheduled_duration = int(total_frames) / float(fps)

    cmd.extend(
        [
            "-filter_complex",
            filter_complex,
            "-map",
            "0:v:0",
            "-map",
            "[aout]",
            "-t",
            f"{scheduled_duration:.6f}",
            "-c:v",
            settings.codec,
            "-preset",
            settings.preset,
            "-crf",
            str(int(settings.crf)),
            "-pix_fmt",
            settings.pixel_format,
            "-r",
            str(int(fps)),
            "-vsync",
            "cfr",
            "-c:a",
            audio_settings.audio_codec,
            "-ar",
            str(int(audio_settings.sample_rate)),
            "-ac",
            str(int(audio_settings.channels)),
            "-b:a",
            audio_settings.bitrate,
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return cmd


def _write_video_log(logs_dir: Path, manifest: VideoManifest) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "video.log"
    lines = [
        f"Mathpro Stage 4.2 Video Assembly Summary ({manifest.lesson_id})",
        f"Attempt:     {manifest.status} (assembly={manifest.assembly_status}, validation={manifest.validation_status}, promoted={manifest.promoted})",
        f"Current MP4: exists={manifest.current_output.get('exists')} origin={manifest.current_output.get('origin')} "
        f"verified={manifest.current_output.get('verified')} size={manifest.current_output.get('file_size_bytes', manifest.file_size_bytes)} bytes",
        f"Preserved:   {manifest.preserved_existing_output}",
        f"Source:      {manifest.source_frame_manifest}",
        f"Output:      {manifest.output_path}",
        f"Expected:    {manifest.expected_frame_count} frames ({manifest.expected_duration:.3f}s @ {manifest.expected_fps} fps, {manifest.resolution['width']}x{manifest.resolution['height']})",
        f"Codec:       {manifest.codec} (current actual: {manifest.actual_codec or 'n/a'})",
        f"Pixel fmt:   {manifest.pixel_format} (current actual: {manifest.actual_pixel_format or 'n/a'})",
        f"CRF/Preset:  {manifest.crf} / {manifest.preset}",
        f"Narration:   enabled={manifest.narration.get('enabled', False)} mode={manifest.narration.get('mode', 'silent')} "
        f"clips={len(manifest.narration.get('clips', []))} overlaps={len(manifest.narration.get('overlaps', []))}",
        f"BGM:         enabled={manifest.bgm.get('enabled', False)} tracks={len(manifest.bgm.get('tracks', []))}",
        f"SFX:         enabled={manifest.sfx.get('enabled', False)} clips={len(manifest.sfx.get('clips', []))}",
        f"Master mix:  policy={manifest.audio_mix.get('policy', 'silent')} limiter={manifest.audio_mix.get('limiter_applied', False)}",
        f"Ducking:     enabled={manifest.audio_ducking.get('enabled', False)} active={manifest.audio_ducking.get('active', False)} "
        f"db={manifest.audio_ducking.get('ducking_db')} status={manifest.audio_ducking.get('validation_status', 'disabled')}",
        f"Loudnorm:    enabled={manifest.audio_normalization.get('enabled', False)} "
        f"mode={manifest.audio_normalization.get('processing_mode', 'none')} "
        f"target={manifest.audio_normalization.get('target_lufs')} LUFS / TP<={manifest.audio_normalization.get('target_true_peak')} dBTP "
        f"status={manifest.audio_normalization.get('validation_status', 'disabled')}",
        f"Quality:     I={manifest.audio_quality.get('integrated_loudness')} LUFS "
        f"LRA={manifest.audio_quality.get('loudness_range')} LU "
        f"TP={manifest.audio_quality.get('true_peak')} dBTP "
        f"SP={manifest.audio_quality.get('sample_peak')} dBFS "
        f"clipped={manifest.audio_quality.get('clipped_samples')} "
        f"status={manifest.audio_quality.get('validation_status', 'not_applicable')}",
        f"FFmpeg:      {manifest.ffmpeg_version or 'unavailable'}",
        f"FFprobe:     {manifest.ffprobe_version or 'unavailable'}",
        f"Elapsed:     {manifest.elapsed_seconds:.3f}s",
    ]
    if manifest.current_output.get("probe_error"):
        lines.append(f"Current MP4 probe error: {manifest.current_output['probe_error']}")
    if manifest.error:
        lines.append(f"Error:       {manifest.error}")
    if manifest.validation:
        for warn in manifest.validation.get("warnings", []):
            lines.append(f"  [WARNING] {warn}")
        for err in manifest.validation.get("errors", []):
            lines.append(f"  [ERROR] {err}")
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _default_output_path(lesson_output_dir: Path, lesson_id: str) -> Path:
    return lesson_output_dir / f"{lesson_id}.mp4"


def assemble_video(
    source: str | Path,
    *,
    output_path: Optional[str | Path] = None,
    codec: Optional[str] = None,
    pixel_format: Optional[str] = None,
    crf: Optional[int] = None,
    preset: Optional[str] = None,
    ffmpeg_binary: Optional[str] = None,
    ffprobe_binary: Optional[str] = None,
    include_narration: bool = True,
    require_narration: bool = False,
    include_bgm: bool = True,
    include_sfx: bool = True,
) -> VideoManifest:
    """Assemble a validated Stage 4.1 frame sequence into a verified MP4 atomically."""
    started_at = _utc_now_iso()
    start_mono = time.monotonic()
    commit_sha = get_git_commit_sha(ENGINE_ROOT)

    frame_manifest, manifest_path, frames_dir = load_and_verify_source_frames(source)
    lesson_id = str(frame_manifest["lesson_id"])
    lesson_output_dir = manifest_path.parent
    logs_dir = lesson_output_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    video_manifest_path = lesson_output_dir / "video_manifest.json"

    settings = resolve_encoding_settings(
        frame_manifest,
        codec=codec,
        pixel_format=pixel_format,
        crf=crf,
        preset=preset,
    )

    final_output_path = (
        Path(output_path).resolve()
        if output_path is not None
        else _default_output_path(lesson_output_dir, lesson_id)
    )
    final_output_path.parent.mkdir(parents=True, exist_ok=True)
    had_existing_output = final_output_path.is_file()

    expected_fps = int(frame_manifest["fps"])
    expected_duration = float(frame_manifest["duration"])
    expected_frame_count = int(frame_manifest["total_expected_frames"])
    scheduled_duration = expected_frame_count / float(expected_fps)
    expected_width = int(frame_manifest["resolution"]["width"])
    expected_height = int(frame_manifest["resolution"]["height"])
    capture_format = str(frame_manifest["capture_format"])

    tmp_mp4_path = final_output_path.parent / (
        f".{final_output_path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}.mp4"
    )

    ffmpeg_version: Optional[str] = None
    ffprobe_version: Optional[str] = None
    resolved_ffprobe_bin: Optional[str] = None
    ffmpeg_cmd: List[str] = []
    assembly_status = "skipped"
    validation_status = "skipped"
    validation_result: Optional[VideoValidationResult] = None
    promoted = False
    error_message: Optional[str] = None
    narration_error_to_raise: Optional[VideoAssemblyError] = None
    narration_manifest: Dict[str, Any] = {
        "enabled": False,
        "mode": "silent_forced" if not include_narration else "silent",
        "audio_settings": None,
        "clips": [],
        "unassigned_clip_ids": [],
        "overlaps": [],
        "mixing": None,
        "total_samples": 0,
    }
    bgm_manifest: Dict[str, Any] = {
        "enabled": False,
        "tracks": [],
        "overlaps": [],
        "mixing": None,
    }
    sfx_manifest: Dict[str, Any] = {
        "enabled": False,
        "clips": [],
        "overlaps": [],
        "mixing": None,
    }
    audio_mix_manifest: Dict[str, Any] = {
        "policy": "silent",
        "active_buses": [],
        "bus_count": 0,
        "limiter_applied": False,
        "limiter": None,
        "total_samples": 0,
    }
    audio_ducking_manifest: Dict[str, Any] = build_ducking_manifest(
        AudioDuckingSettings(enabled=False),
        narration_clips=(),
        bgm_tracks=(),
    )
    audio_normalization_manifest: Dict[str, Any] = build_empty_normalization_manifest(None)
    audio_quality_manifest: Dict[str, Any] = build_empty_quality_manifest("not_applicable")
    norm_settings: Optional[AudioNormalizationSettings] = None
    normalization_active = False
    pass1_cmd: List[str] = []
    pass1_stderr = ""
    pass1_measured: Optional[Dict[str, Any]] = None
    pass2_loudnorm_stats: Optional[Dict[str, Any]] = None

    try:
        ffmpeg_bin = resolve_binary(
            "ffmpeg",
            explicit_path=ffmpeg_binary,
            env_var="MATHPRO_FFMPEG_BINARY",
        )
        ffprobe_bin = resolve_binary(
            "ffprobe",
            explicit_path=ffprobe_binary,
            env_var="MATHPRO_FFPROBE_BINARY",
        )
        resolved_ffprobe_bin = ffprobe_bin
        ffmpeg_version = get_binary_version(ffmpeg_bin)
        ffprobe_version = get_binary_version(ffprobe_bin)

        narration_plan = load_and_validate_narration(
            frame_manifest,
            expected_duration=scheduled_duration,
            ffprobe_binary=ffprobe_bin,
            include_narration=include_narration,
            require_narration=require_narration,
        )
        narration_clips: List[NarrationClipSpec] = narration_plan["clips"]
        audio_settings: AudioEncodingSettings = narration_plan["audio_settings"]
        narration_enabled = bool(narration_plan["enabled"])
        total_samples = int(narration_plan["total_samples"])
        narration_manifest = {
            "enabled": narration_enabled,
            "mode": narration_plan["mode"],
            "audio_settings": audio_settings.to_dict(),
            "clips": [c.to_dict() for c in narration_clips],
            "unassigned_clip_ids": list(narration_plan["unassigned_clip_ids"]),
            "overlaps": list(narration_plan["overlaps"]),
            "mixing": narration_plan["mixing"],
            "total_samples": total_samples,
        }

        extra_audio = load_and_validate_bgm_and_sfx(
            frame_manifest,
            expected_duration=scheduled_duration,
            sample_rate=audio_settings.sample_rate,
            ffprobe_binary=ffprobe_bin,
            include_bgm=include_bgm,
            include_sfx=include_sfx,
        )
        bgm_tracks: List[BgmTrackSpec] = extra_audio["bgm"]["tracks"]
        sfx_clips: List[SfxClipSpec] = extra_audio["sfx"]["clips"]
        bgm_enabled = bool(extra_audio["bgm"]["enabled"])
        sfx_enabled = bool(extra_audio["sfx"]["enabled"])
        bgm_manifest = {
            "enabled": bgm_enabled,
            "tracks": [t.to_dict() for t in bgm_tracks],
            "overlaps": list(extra_audio["bgm"]["overlaps"]),
            "mixing": extra_audio["bgm"]["mixing"],
        }
        sfx_manifest = {
            "enabled": sfx_enabled,
            "clips": [c.to_dict() for c in sfx_clips],
            "overlaps": list(extra_audio["sfx"]["overlaps"]),
            "mixing": extra_audio["sfx"]["mixing"],
        }

        ducking_settings: Optional[AudioDuckingSettings] = None
        if include_narration or include_bgm or include_sfx:
            ducking_settings = load_and_validate_ducking(frame_manifest)
            norm_settings = load_and_validate_normalization(frame_manifest)
            audio_ducking_manifest = build_ducking_manifest(
                ducking_settings,
                narration_clips=narration_clips if narration_enabled else (),
                bgm_tracks=bgm_tracks if bgm_enabled else (),
            )
            audio_normalization_manifest = build_empty_normalization_manifest(
                norm_settings,
                active=False,
            )

        any_audio = narration_enabled or bgm_enabled or sfx_enabled
        normalization_active = bool(any_audio and norm_settings is not None and norm_settings.enabled)
        if norm_settings is not None and normalization_active:
            audio_normalization_manifest = build_empty_normalization_manifest(
                norm_settings,
                active=True,
                validation_status="pending",
            )

        filter_complex: Optional[str] = None
        ffmpeg_log_path = logs_dir / "ffmpeg.log"
        if any_audio:
            base_filter_complex, audio_mix_manifest = build_master_audio_filter_complex(
                narration_clips=narration_clips if narration_enabled else (),
                bgm_tracks=bgm_tracks if bgm_enabled else (),
                sfx_clips=sfx_clips if sfx_enabled else (),
                sample_rate=audio_settings.sample_rate,
                total_samples=total_samples,
                channel_layout=audio_settings.channel_layout,
                ducking_settings=ducking_settings,
                audio_input_offset=1,
            )
            if normalization_active and norm_settings is not None:
                pass1_base_graph, _ = build_master_audio_filter_complex(
                    narration_clips=narration_clips if narration_enabled else (),
                    bgm_tracks=bgm_tracks if bgm_enabled else (),
                    sfx_clips=sfx_clips if sfx_enabled else (),
                    sample_rate=audio_settings.sample_rate,
                    total_samples=total_samples,
                    channel_layout=audio_settings.channel_layout,
                    ducking_settings=ducking_settings,
                    audio_input_offset=0,
                )
                pass1_measured, pass1_cmd, pass1_stderr = run_loudnorm_pass1(
                    ffmpeg_binary=ffmpeg_bin,
                    scheduled_duration=scheduled_duration,
                    base_filter_complex_pass1=pass1_base_graph,
                    settings=norm_settings,
                    narration_clips=narration_clips if narration_enabled else (),
                    bgm_tracks=bgm_tracks if bgm_enabled else (),
                    sfx_clips=sfx_clips if sfx_enabled else (),
                    sample_rate=audio_settings.sample_rate,
                    channel_layout=audio_settings.channel_layout,
                )
                audio_normalization_manifest["measured_input"] = {
                    "integrated_loudness": pass1_measured["input_i"],
                    "true_peak": pass1_measured["input_tp"],
                    "loudness_range": pass1_measured["input_lra"],
                    "threshold": pass1_measured["input_thresh"],
                    "target_offset": pass1_measured["target_offset"],
                }
                filter_complex = append_loudnorm_pass2_filter(
                    base_filter_complex,
                    settings=norm_settings,
                    measured=pass1_measured,
                    sample_rate=audio_settings.sample_rate,
                    total_samples=total_samples,
                    channel_layout=audio_settings.channel_layout,
                )
            else:
                filter_complex = base_filter_complex

        ffmpeg_cmd = build_ffmpeg_command(
            ffmpeg_binary=ffmpeg_bin,
            frames_dir=frames_dir,
            capture_format=capture_format,
            fps=expected_fps,
            total_frames=expected_frame_count,
            settings=settings,
            output_path=tmp_mp4_path,
            narration_clips=narration_clips if narration_enabled else None,
            bgm_tracks=bgm_tracks if bgm_enabled else None,
            sfx_clips=sfx_clips if sfx_enabled else None,
            audio_settings=audio_settings if any_audio else None,
            filter_complex=filter_complex,
            loglevel="info" if normalization_active else "error",
            nostats=normalization_active,
        )

        proc = subprocess.run(
            ffmpeg_cmd,
            capture_output=True,
            text=True,
            check=False,
        )
        log_sections: List[str] = []
        if pass1_cmd:
            log_sections.append(
                f"=== LOUDNORM PASS 1 ===\nCommand: {pass1_cmd}\n--- STDERR ---\n{pass1_stderr}\n"
            )
        log_sections.append(
            f"{'=== LOUDNORM PASS 2 ===' + chr(10) if pass1_cmd else ''}"
            f"Command: {ffmpeg_cmd}\n"
            f"Exit code: {proc.returncode}\n"
            f"--- STDOUT ---\n{proc.stdout or ''}\n"
            f"--- STDERR ---\n{proc.stderr or ''}\n"
        )
        ffmpeg_log_path.write_text("\n".join(log_sections), encoding="utf-8")

        if proc.returncode != 0:
            assembly_status = "failed"
            stderr_tail = (proc.stderr or proc.stdout or "").strip()
            if normalization_active:
                audio_normalization_manifest["validation_status"] = "failed"
                audio_normalization_manifest["errors"] = [
                    f"FFmpeg loudnorm Pass 2 failed with exit code {proc.returncode}."
                ]
            raise FFmpegExecutionError(
                f"FFmpeg failed with exit code {proc.returncode}: "
                f"{stderr_tail or 'no diagnostic output'} (see {ffmpeg_log_path})"
            )

        if normalization_active:
            try:
                pass2_loudnorm_stats = parse_loudnorm_json(
                    proc.stderr or "",
                    require_finite_input=False,
                )
            except AudioNormalizationExecutionError:
                pass2_loudnorm_stats = None

        assembly_status = "succeeded"

        validation_result = validate_video_file(
            tmp_mp4_path,
            expected_width=expected_width,
            expected_height=expected_height,
            expected_fps=expected_fps,
            expected_frame_count=expected_frame_count,
            expected_duration=expected_duration,
            expected_codec=settings.codec,
            expected_pixel_format=settings.pixel_format,
            expected_audio=audio_settings if any_audio else None,
            ffprobe_binary=ffprobe_bin,
        )
        if validation_result.ffprobe_version:
            ffprobe_version = validation_result.ffprobe_version

        if not validation_result.valid:
            validation_status = "failed"
            error_message = (
                "FFprobe validation failed: " + "; ".join(validation_result.errors)
            )
            if normalization_active:
                audio_normalization_manifest["validation_status"] = "failed"
                audio_normalization_manifest["errors"] = [error_message]
        else:
            if any_audio:
                raw_quality = measure_audio_quality(
                    tmp_mp4_path,
                    ffmpeg_binary=ffmpeg_bin,
                    probe_meta=validation_result.actual,
                )
                audio_quality_manifest = evaluate_audio_quality(
                    raw_quality,
                    normalization_settings=norm_settings,
                    normalization_active=normalization_active,
                )
                if normalization_active and norm_settings is not None:
                    measured_out_i = audio_quality_manifest.get("integrated_loudness")
                    audio_normalization_manifest["measured_output"] = {
                        "integrated_loudness": measured_out_i,
                        "true_peak": audio_quality_manifest.get("true_peak"),
                        "loudness_range": audio_quality_manifest.get("loudness_range"),
                        "sample_peak": audio_quality_manifest.get("sample_peak"),
                        "pre_aac_loudnorm": (
                            {
                                "output_i": pass2_loudnorm_stats["output_i"],
                                "output_tp": pass2_loudnorm_stats["output_tp"],
                                "output_lra": pass2_loudnorm_stats["output_lra"],
                                "output_thresh": pass2_loudnorm_stats["output_thresh"],
                            }
                            if pass2_loudnorm_stats is not None
                            else None
                        ),
                    }
                    audio_normalization_manifest["normalization_type"] = (
                        pass2_loudnorm_stats.get("normalization_type")
                        if pass2_loudnorm_stats is not None
                        else None
                    )
                    if pass1_measured is not None and measured_out_i is not None:
                        audio_normalization_manifest["applied_gain"] = round(
                            float(measured_out_i) - float(pass1_measured["input_i"]), 3
                        )
                    elif pass1_measured is not None and pass2_loudnorm_stats is not None:
                        audio_normalization_manifest["applied_gain"] = round(
                            float(pass2_loudnorm_stats["output_i"]) - float(pass1_measured["input_i"]), 3
                        )
                    audio_normalization_manifest["checks"] = dict(audio_quality_manifest.get("checks") or {})
                    audio_normalization_manifest["warnings"] = list(audio_quality_manifest.get("warnings") or [])
                    audio_normalization_manifest["errors"] = list(audio_quality_manifest.get("errors") or [])
                    audio_normalization_manifest["validation_status"] = audio_quality_manifest["validation_status"]

            if normalization_active and audio_quality_manifest["validation_status"] != "succeeded":
                validation_status = "failed"
                error_message = (
                    "Audio loudness/quality validation failed: "
                    + "; ".join(audio_quality_manifest.get("errors") or ["unknown error"])
                )
            else:
                validation_status = "succeeded"
                os.replace(tmp_mp4_path, final_output_path)
                promoted = True

    except (NarrationError, BgmSfxError, AudioDuckingError, AudioNormalizationConfigError) as exc:
        if assembly_status == "skipped":
            assembly_status = "failed"
        if isinstance(exc, AudioNormalizationConfigError):
            audio_normalization_manifest["validation_status"] = "failed"
            audio_normalization_manifest["errors"] = [str(exc)]
        error_message = str(exc)
        narration_error_to_raise = exc
    except AudioNormalizationExecutionError as exc:
        if assembly_status == "skipped":
            assembly_status = "failed"
        elif assembly_status == "succeeded" and validation_status == "skipped":
            validation_status = "failed"
        audio_normalization_manifest["validation_status"] = "failed"
        audio_normalization_manifest["errors"] = [str(exc)]
        if pass1_cmd:
            ffmpeg_log_path = logs_dir / "ffmpeg.log"
            ffmpeg_log_path.write_text(
                f"=== LOUDNORM PASS 1 (FAILED) ===\nCommand: {pass1_cmd}\n"
                f"Error: {exc}\n--- STDERR ---\n{pass1_stderr}\n",
                encoding="utf-8",
            )
        error_message = str(exc)
    except (BinaryNotFoundError, FFmpegExecutionError, OSError, VideoAssemblyError) as exc:
        if assembly_status == "skipped":
            assembly_status = "failed"
        elif assembly_status == "succeeded" and validation_status == "skipped":
            validation_status = "failed"
        error_message = str(exc)
    finally:
        if tmp_mp4_path.exists():
            try:
                tmp_mp4_path.unlink()
            except OSError:
                pass

    finished_at = _utc_now_iso()
    elapsed_seconds = round(time.monotonic() - start_mono, 4)

    candidate_probe = validation_result.actual if validation_result is not None else None
    candidate_validation = validation_result.to_dict() if validation_result is not None else None
    succeeded = promoted and assembly_status == "succeeded" and validation_status == "succeeded"
    attempt_status = "succeeded" if succeeded else "failed"

    last_attempt: Dict[str, Any] = {
        "status": attempt_status,
        "assembly_status": assembly_status,
        "validation_status": validation_status,
        "promoted": promoted,
        "error": error_message,
        "started_at": started_at,
        "finished_at": finished_at,
        "elapsed_seconds": elapsed_seconds,
        "ffmpeg_command": list(ffmpeg_cmd),
        "candidate_probe": candidate_probe,
        "candidate_validation": candidate_validation,
        "candidate_audio_quality": audio_quality_manifest,
        "candidate_audio_normalization": audio_normalization_manifest,
    }

    preserved_existing = not promoted and had_existing_output and final_output_path.is_file()
    if promoted:
        current_exists = final_output_path.is_file()
        current_size = final_output_path.stat().st_size if current_exists else 0
        current_output: Dict[str, Any] = {
            "exists": current_exists,
            "path": str(final_output_path),
            "filename": final_output_path.name,
            "file_size_bytes": current_size,
            "origin": "promoted_by_last_attempt",
            "promoted_by_last_attempt": True,
            "preserved_from_previous_attempt": False,
            "verified": True,
            "probe": candidate_probe,
            "audio_quality": audio_quality_manifest,
            "probe_error": None,
        }
    elif preserved_existing:
        current_size = final_output_path.stat().st_size
        preserved_probe: Optional[Dict[str, Any]] = None
        preserved_verified = False
        preserved_probe_error: Optional[str] = None
        try:
            preserved_meta, probed_version = probe_video(
                final_output_path,
                ffprobe_binary=resolved_ffprobe_bin or ffprobe_binary,
            )
            preserved_probe = preserved_meta.to_dict()
            preserved_verified = True
            if probed_version and not ffprobe_version:
                ffprobe_version = probed_version
        except (BinaryNotFoundError, VideoAssemblyError, OSError) as exc:
            preserved_probe_error = str(exc)

        current_output = {
            "exists": True,
            "path": str(final_output_path),
            "filename": final_output_path.name,
            "file_size_bytes": current_size,
            "origin": "preserved_from_previous_attempt",
            "promoted_by_last_attempt": False,
            "preserved_from_previous_attempt": True,
            "verified": preserved_verified,
            "probe": preserved_probe,
            "probe_error": preserved_probe_error,
        }
    else:
        current_output = {
            "exists": False,
            "path": str(final_output_path),
            "filename": final_output_path.name,
            "file_size_bytes": 0,
            "origin": "none",
            "promoted_by_last_attempt": False,
            "preserved_from_previous_attempt": False,
            "verified": False,
            "probe": None,
            "probe_error": None,
        }

    # Top-level actual_* and probe strictly reflect current_output on disk,
    # NEVER a rejected temporary candidate.
    current_probe = current_output["probe"]
    current_resolution = (
        {"width": current_probe.get("width"), "height": current_probe.get("height")}
        if isinstance(current_probe, dict)
        else None
    )

    manifest = VideoManifest(
        lesson_id=lesson_id,
        source_frame_manifest=str(manifest_path),
        config_path=frame_manifest.get("config_path"),
        output_filename=final_output_path.name,
        output_path=str(final_output_path),
        file_size_bytes=current_output["file_size_bytes"],
        expected_fps=expected_fps,
        actual_fps=current_probe.get("frame_rate") if isinstance(current_probe, dict) else None,
        resolution={"width": expected_width, "height": expected_height},
        actual_resolution=current_resolution,
        expected_frame_count=expected_frame_count,
        actual_frame_count=current_probe.get("frame_count") if isinstance(current_probe, dict) else None,
        expected_duration=expected_duration,
        actual_duration=current_probe.get("duration") if isinstance(current_probe, dict) else None,
        codec=settings.codec,
        actual_codec=current_probe.get("codec_name") if isinstance(current_probe, dict) else None,
        pixel_format=settings.pixel_format,
        actual_pixel_format=current_probe.get("pixel_format") if isinstance(current_probe, dict) else None,
        crf=settings.crf,
        preset=settings.preset,
        status=attempt_status,
        assembly_status=assembly_status,
        validation_status=validation_status,
        promoted=promoted,
        preserved_existing_output=preserved_existing,
        started_at=started_at,
        finished_at=finished_at,
        elapsed_seconds=elapsed_seconds,
        ffmpeg_version=ffmpeg_version,
        ffprobe_version=ffprobe_version,
        ffmpeg_command=ffmpeg_cmd,
        validation=candidate_validation,
        probe=current_probe,
        last_attempt=last_attempt,
        current_output=current_output,
        narration=narration_manifest,
        bgm=bgm_manifest,
        sfx=sfx_manifest,
        audio_mix=audio_mix_manifest,
        audio_ducking=audio_ducking_manifest,
        audio_normalization=audio_normalization_manifest,
        audio_quality=audio_quality_manifest,
        git_commit_sha=commit_sha,
        error=error_message,
    )

    write_manifest_atomic(video_manifest_path, manifest.to_dict())
    _write_video_log(logs_dir, manifest)
    if narration_error_to_raise is not None:
        raise narration_error_to_raise
    return manifest


def validate_existing_video(
    source: str | Path,
    *,
    video_path: Optional[str | Path] = None,
    codec: Optional[str] = None,
    pixel_format: Optional[str] = None,
    ffprobe_binary: Optional[str] = None,
    include_narration: bool = True,
    require_narration: bool = False,
    include_bgm: bool = True,
    include_sfx: bool = True,
) -> VideoValidationResult:
    """Validate an existing MP4 file against a validated Stage 4.1 frame manifest."""
    frame_manifest, manifest_path, _ = load_and_verify_source_frames(source)
    lesson_id = str(frame_manifest["lesson_id"])
    settings = resolve_encoding_settings(
        frame_manifest,
        codec=codec,
        pixel_format=pixel_format,
    )
    expected_fps = int(frame_manifest["fps"])
    expected_frame_count = int(frame_manifest["total_expected_frames"])
    scheduled_duration = expected_frame_count / float(expected_fps)

    expected_audio: Optional[AudioEncodingSettings] = None
    if include_narration or include_bgm or include_sfx:
        narration_plan = load_and_validate_narration(
            frame_manifest,
            expected_duration=scheduled_duration,
            ffprobe_binary=ffprobe_binary,
            include_narration=include_narration,
            require_narration=require_narration,
        )
        audio_settings: AudioEncodingSettings = narration_plan["audio_settings"]
        extra_audio = load_and_validate_bgm_and_sfx(
            frame_manifest,
            expected_duration=scheduled_duration,
            sample_rate=audio_settings.sample_rate,
            ffprobe_binary=ffprobe_binary,
            include_bgm=include_bgm,
            include_sfx=include_sfx,
        )
        if (
            narration_plan["enabled"]
            or extra_audio["bgm"]["enabled"]
            or extra_audio["sfx"]["enabled"]
        ):
            expected_audio = audio_settings

    target_path = (
        Path(video_path).resolve()
        if video_path is not None
        else _default_output_path(manifest_path.parent, lesson_id)
    )
    return validate_video_file(
        target_path,
        expected_width=int(frame_manifest["resolution"]["width"]),
        expected_height=int(frame_manifest["resolution"]["height"]),
        expected_fps=expected_fps,
        expected_frame_count=expected_frame_count,
        expected_duration=float(frame_manifest["duration"]),
        expected_codec=settings.codec,
        expected_pixel_format=settings.pixel_format,
        expected_audio=expected_audio,
        ffprobe_binary=ffprobe_binary,
    )
