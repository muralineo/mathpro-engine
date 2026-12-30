"""FFprobe metadata extraction and strict MP4 output validation."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pipeline.video.models import (
    AudioEncodingSettings,
    AudioProbeMetadata,
    VideoProbeMetadata,
    VideoValidationResult,
)

CODEC_TO_FFPROBE_NAME: Dict[str, str] = {
    "libx264": "h264",
    "libx265": "hevc",
}

FRAME_RATE_TOLERANCE = 0.01
VFR_DIVERGENCE_TOLERANCE = 0.05


class VideoAssemblyError(RuntimeError):
    """Base exception for Stage 4.2 video assembly and validation failures."""


class BinaryNotFoundError(VideoAssemblyError):
    """Raised when a required external binary (FFmpeg/FFprobe) cannot be located."""


class FFmpegNotFoundError(BinaryNotFoundError):
    """Raised when FFmpeg is not available."""


class FFprobeNotFoundError(BinaryNotFoundError):
    """Raised when FFprobe is not available."""


class FFprobeExecutionError(VideoAssemblyError):
    """Raised when FFprobe fails to execute or returns invalid output."""


def resolve_binary(
    name: str,
    *,
    explicit_path: Optional[str] = None,
    env_var: Optional[str] = None,
) -> str:
    """Resolve FFmpeg or FFprobe executable via explicit arg, env var, or PATH."""
    err_cls = FFmpegNotFoundError if name.lower().startswith("ffmpeg") else FFprobeNotFoundError

    if explicit_path is not None:
        candidate = str(explicit_path).strip()
        if not candidate:
            raise err_cls(f"Explicit path for '{name}' is empty.")
        resolved = Path(candidate)
        if resolved.is_file():
            return str(resolved)
        found = shutil.which(candidate)
        if found:
            return found
        raise err_cls(
            f"Configured {name} executable was not found: '{candidate}'."
        )

    if env_var:
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            resolved = Path(env_val)
            if resolved.is_file():
                return str(resolved)
            found = shutil.which(env_val)
            if found:
                return found
            raise err_cls(
                f"{env_var} points to a missing {name} executable: '{env_val}'."
            )

    found = shutil.which(name)
    if found:
        return found

    hint = f" or set {env_var}" if env_var else ""
    raise err_cls(
        f"{name} executable not found on PATH. Install FFmpeg/FFprobe and ensure '{name}' "
        f"is on PATH{hint}, or pass --{name}-binary."
    )


def get_binary_version(binary_path: str) -> Optional[str]:
    """Return the first line of '<binary> -version', or None if unavailable."""
    try:
        result = subprocess.run(
            [binary_path, "-version"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    output = (result.stdout or result.stderr or "").strip()
    if not output:
        return None
    return output.splitlines()[0].strip()


def parse_rational_rate(raw: Any) -> Optional[float]:
    """Parse FFprobe rational frame rate strings like '30/1' or '24000/1001'."""
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if not text or text.upper() == "N/A":
        return None
    try:
        if "/" in text:
            frac = Fraction(text)
            if frac.numerator <= 0 or frac.denominator <= 0:
                return None
            value = float(frac)
        else:
            value = float(text)
    except (ValueError, ZeroDivisionError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


def _parse_positive_int(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if not text or text.upper() == "N/A":
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value > 0 else None


def _parse_positive_float(raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if not text or text.upper() == "N/A":
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


def _fallback_count_packets(ffprobe_bin: str, video_path: Path) -> Optional[int]:
    """Count packets on video stream 0 when nb_frames is missing from container metadata."""
    try:
        result = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_packets",
                "-show_entries",
                "stream=nb_read_packets",
                "-print_format",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0 or not (result.stdout or "").strip():
        return None
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    streams = payload.get("streams") or []
    if not streams or not isinstance(streams[0], dict):
        return None
    return _parse_positive_int(streams[0].get("nb_read_packets"))


def _extract_audio_fields(
    audio_stream: Optional[Dict[str, Any]],
    fmt_info: Dict[str, Any],
) -> Dict[str, Any]:
    if not isinstance(audio_stream, dict):
        return {
            "has_audio": False,
            "audio_codec_name": None,
            "audio_sample_rate": None,
            "audio_channels": None,
            "audio_channel_layout": None,
            "audio_duration": None,
            "audio_duration_source": None,
            "audio_bit_rate": None,
            "raw_audio_stream": {},
        }
    codec_raw = audio_stream.get("codec_name")
    codec_name = str(codec_raw).strip().lower() if codec_raw else None
    sample_rate = _parse_positive_int(audio_stream.get("sample_rate"))
    channels = _parse_positive_int(audio_stream.get("channels"))
    layout_raw = audio_stream.get("channel_layout")
    channel_layout = str(layout_raw).strip().lower() if layout_raw else None
    bit_rate = _parse_positive_int(audio_stream.get("bit_rate"))

    stream_dur = _parse_positive_float(audio_stream.get("duration"))
    fmt_dur = _parse_positive_float(fmt_info.get("duration"))
    if stream_dur is not None:
        audio_duration = stream_dur
        audio_duration_source = "stream"
    elif fmt_dur is not None:
        audio_duration = fmt_dur
        audio_duration_source = "format"
    else:
        audio_duration = None
        audio_duration_source = None

    return {
        "has_audio": True,
        "audio_codec_name": codec_name,
        "audio_sample_rate": sample_rate,
        "audio_channels": channels,
        "audio_channel_layout": channel_layout,
        "audio_duration": audio_duration,
        "audio_duration_source": audio_duration_source,
        "audio_bit_rate": bit_rate,
        "raw_audio_stream": audio_stream,
    }


def probe_audio_file(
    audio_path: str | Path,
    *,
    ffprobe_binary: Optional[str] = None,
) -> Tuple[AudioProbeMetadata, Optional[str]]:
    """Probe a narration audio file with FFprobe and validate it has a readable audio stream."""
    path = Path(audio_path)
    if not path.is_file():
        raise FFprobeExecutionError(f"Audio file does not exist: {path}")
    file_size = path.stat().st_size
    if file_size <= 0:
        raise FFprobeExecutionError(f"Audio file is empty (0 bytes): {path}")

    ffprobe_bin = resolve_binary(
        "ffprobe",
        explicit_path=ffprobe_binary,
        env_var="MATHPRO_FFPROBE_BINARY",
    )
    ffprobe_version = get_binary_version(ffprobe_bin)

    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise FFprobeExecutionError(f"Failed to invoke ffprobe for '{path}': {exc}") from exc

    if result.returncode != 0:
        stderr = (result.stderr or result.stdout or "").strip()
        raise FFprobeExecutionError(
            f"ffprobe failed (exit {result.returncode}) for audio '{path}': {stderr or 'no diagnostic output'}"
        )

    try:
        payload = json.loads(result.stdout or "")
    except json.JSONDecodeError as exc:
        raise FFprobeExecutionError(
            f"ffprobe returned invalid JSON for audio '{path}': {exc}"
        ) from exc

    if not isinstance(payload, dict):
        raise FFprobeExecutionError(f"ffprobe JSON root must be an object for audio '{path}'.")

    fmt_info = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    streams = payload.get("streams") if isinstance(payload.get("streams"), list) else []
    audio_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"),
        None,
    )
    if audio_stream is None:
        raise FFprobeExecutionError(f"No audio stream found in '{path}'.")

    fields = _extract_audio_fields(audio_stream, fmt_info)
    if fields["audio_duration"] is None:
        raise FFprobeExecutionError(
            f"Could not determine duration for audio file '{path}' (FFprobe reported no valid duration)."
        )

    meta = AudioProbeMetadata(
        file_size_bytes=file_size,
        codec_name=fields["audio_codec_name"],
        sample_rate=fields["audio_sample_rate"],
        channels=fields["audio_channels"],
        channel_layout=fields["audio_channel_layout"],
        duration=fields["audio_duration"],
        duration_source=fields["audio_duration_source"],
        bit_rate=fields["audio_bit_rate"],
        raw_format=fmt_info,
        raw_audio_stream=fields["raw_audio_stream"],
    )
    return meta, ffprobe_version


def probe_video(
    video_path: str | Path,
    *,
    ffprobe_binary: Optional[str] = None,
) -> Tuple[VideoProbeMetadata, Optional[str]]:
    """Probe an MP4 file with FFprobe and return normalized metadata + version string."""
    path = Path(video_path)
    if not path.is_file():
        raise FFprobeExecutionError(f"Video file does not exist: {path}")
    file_size = path.stat().st_size
    if file_size <= 0:
        raise FFprobeExecutionError(f"Video file is empty (0 bytes): {path}")

    ffprobe_bin = resolve_binary(
        "ffprobe",
        explicit_path=ffprobe_binary,
        env_var="MATHPRO_FFPROBE_BINARY",
    )
    ffprobe_version = get_binary_version(ffprobe_bin)

    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise FFprobeExecutionError(f"Failed to invoke ffprobe: {exc}") from exc

    if result.returncode != 0:
        stderr = (result.stderr or result.stdout or "").strip()
        raise FFprobeExecutionError(
            f"ffprobe failed (exit {result.returncode}) for '{path}': {stderr or 'no diagnostic output'}"
        )

    try:
        payload = json.loads(result.stdout or "")
    except json.JSONDecodeError as exc:
        raise FFprobeExecutionError(
            f"ffprobe returned invalid JSON for '{path}': {exc}"
        ) from exc

    if not isinstance(payload, dict):
        raise FFprobeExecutionError(f"ffprobe JSON root must be an object for '{path}'.")

    fmt_info = payload.get("format")
    if not isinstance(fmt_info, dict):
        fmt_info = {}
    streams = payload.get("streams")
    if not isinstance(streams, list):
        streams = []

    video_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"),
        None,
    )
    if video_stream is None:
        raise FFprobeExecutionError(f"No video stream found in '{path}'.")

    audio_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"),
        None,
    )
    audio_fields = _extract_audio_fields(audio_stream, fmt_info)

    container_format = str(fmt_info.get("format_name") or "").strip()
    format_names = [part.strip().lower() for part in container_format.split(",") if part.strip()]

    codec_name_raw = video_stream.get("codec_name")
    codec_name = str(codec_name_raw).strip().lower() if codec_name_raw else None
    pix_fmt_raw = video_stream.get("pix_fmt")
    pixel_format = str(pix_fmt_raw).strip().lower() if pix_fmt_raw else None

    width = _parse_positive_int(video_stream.get("width"))
    height = _parse_positive_int(video_stream.get("height"))

    avg_rate = parse_rational_rate(video_stream.get("avg_frame_rate"))
    r_rate = parse_rational_rate(video_stream.get("r_frame_rate"))
    effective_rate = avg_rate if avg_rate is not None else r_rate

    stream_duration = _parse_positive_float(video_stream.get("duration"))
    format_duration = _parse_positive_float(fmt_info.get("duration"))
    if stream_duration is not None:
        duration = stream_duration
        duration_source = "stream"
    elif format_duration is not None:
        duration = format_duration
        duration_source = "format"
    else:
        duration = None
        duration_source = None

    nb_frames = _parse_positive_int(video_stream.get("nb_frames"))
    if nb_frames is not None:
        frame_count = nb_frames
        frame_count_source = "nb_frames"
    else:
        counted = _fallback_count_packets(ffprobe_bin, path)
        if counted is not None:
            frame_count = counted
            frame_count_source = "nb_read_packets"
        else:
            frame_count = None
            frame_count_source = None

    meta = VideoProbeMetadata(
        file_size_bytes=file_size,
        container_format=container_format,
        format_names=format_names,
        codec_name=codec_name,
        width=width,
        height=height,
        pixel_format=pixel_format,
        avg_frame_rate=avg_rate,
        r_frame_rate=r_rate,
        frame_rate=effective_rate,
        duration=duration,
        duration_source=duration_source,
        frame_count=frame_count,
        frame_count_source=frame_count_source,
        has_audio=audio_fields["has_audio"],
        audio_codec_name=audio_fields["audio_codec_name"],
        audio_sample_rate=audio_fields["audio_sample_rate"],
        audio_channels=audio_fields["audio_channels"],
        audio_channel_layout=audio_fields["audio_channel_layout"],
        audio_duration=audio_fields["audio_duration"],
        audio_duration_source=audio_fields["audio_duration_source"],
        audio_bit_rate=audio_fields["audio_bit_rate"],
        raw_format=fmt_info,
        raw_video_stream=video_stream,
        raw_audio_stream=audio_fields["raw_audio_stream"],
    )
    return meta, ffprobe_version


def validate_video_file(
    video_path: str | Path,
    *,
    expected_width: int,
    expected_height: int,
    expected_fps: int,
    expected_frame_count: int,
    expected_duration: float,
    expected_codec: str = "libx264",
    expected_pixel_format: str = "yuv420p",
    expected_audio: Optional[AudioEncodingSettings] = None,
    ffprobe_binary: Optional[str] = None,
) -> VideoValidationResult:
    """Validate an MP4 output file via FFprobe against expected lesson specifications.

    When ``expected_audio`` is provided, all 8 Stage 4.2 video checks remain enforced
    alongside 5 explicit audio checks (presence, codec, sample rate, channels, duration).
    """
    path = Path(video_path)
    expected_probe_codec = CODEC_TO_FFPROBE_NAME.get(expected_codec, expected_codec).lower()
    expected_spec: Dict[str, Any] = {
        "container_format": "mp4",
        "codec": expected_codec,
        "codec_name": expected_probe_codec,
        "width": int(expected_width),
        "height": int(expected_height),
        "pixel_format": expected_pixel_format.lower(),
        "fps": int(expected_fps),
        "frame_count": int(expected_frame_count),
        "duration": float(expected_duration),
    }
    if expected_audio is not None:
        expected_spec["audio"] = expected_audio.to_dict()

    checks: Dict[str, bool] = {
        "file_exists_and_nonzero": False,
        "container_format": False,
        "codec": False,
        "resolution": False,
        "pixel_format": False,
        "frame_rate": False,
        "duration": False,
        "frame_count": False,
    }
    if expected_audio is not None:
        checks.update(
            {
                "audio_stream_present": False,
                "audio_codec": False,
                "audio_sample_rate": False,
                "audio_channels": False,
                "audio_duration": False,
            }
        )
    errors: List[str] = []
    warnings: List[str] = []

    if not path.is_file():
        errors.append(f"Output video file does not exist: {path}")
        return VideoValidationResult(
            valid=False,
            video_path=str(path),
            expected=expected_spec,
            actual=None,
            checks=checks,
            errors=errors,
            warnings=warnings,
        )

    if path.stat().st_size <= 0:
        errors.append(f"Output video file is empty (0 bytes): {path}")
        return VideoValidationResult(
            valid=False,
            video_path=str(path),
            expected=expected_spec,
            actual=None,
            checks=checks,
            errors=errors,
            warnings=warnings,
        )

    checks["file_exists_and_nonzero"] = True

    try:
        meta, ffprobe_version = probe_video(path, ffprobe_binary=ffprobe_binary)
    except FFprobeNotFoundError:
        raise
    except FFprobeExecutionError as exc:
        errors.append(str(exc))
        return VideoValidationResult(
            valid=False,
            video_path=str(path),
            expected=expected_spec,
            actual=None,
            checks=checks,
            errors=errors,
            warnings=warnings,
        )

    # 1. Container format
    if "mp4" in meta.format_names:
        checks["container_format"] = True
    else:
        errors.append(
            f"Container format mismatch: expected 'mp4' in format_name, got '{meta.container_format or 'unavailable'}'."
        )

    # 2. Video codec
    if meta.codec_name == expected_probe_codec:
        checks["codec"] = True
    else:
        errors.append(
            f"Video codec mismatch: expected '{expected_probe_codec}' ({expected_codec}), "
            f"got '{meta.codec_name or 'unavailable'}'."
        )

    # 3. Resolution
    if meta.width == expected_width and meta.height == expected_height:
        checks["resolution"] = True
    else:
        errors.append(
            f"Resolution mismatch: expected {expected_width}x{expected_height}, "
            f"got {meta.width}x{meta.height}."
        )

    # 4. Pixel format
    if meta.pixel_format == expected_pixel_format.lower():
        checks["pixel_format"] = True
    else:
        errors.append(
            f"Pixel format mismatch: expected '{expected_pixel_format}', "
            f"got '{meta.pixel_format or 'unavailable'}'."
        )

    # 5. Frame rate (explicitly reject unavailable or variable/divergent rates)
    if meta.avg_frame_rate is None and meta.r_frame_rate is None:
        errors.append(
            f"Frame rate metadata unavailable from FFprobe (expected {expected_fps} fps)."
        )
    else:
        rate_ok = True
        if meta.avg_frame_rate is not None and meta.r_frame_rate is not None:
            if abs(meta.avg_frame_rate - meta.r_frame_rate) > VFR_DIVERGENCE_TOLERANCE:
                rate_ok = False
                errors.append(
                    f"Variable or inconsistent frame rate detected: avg_frame_rate={meta.avg_frame_rate:.4f} fps "
                    f"vs r_frame_rate={meta.r_frame_rate:.4f} fps (expected constant {expected_fps} fps)."
                )
        for label, val in (
            ("avg_frame_rate", meta.avg_frame_rate),
            ("r_frame_rate", meta.r_frame_rate),
        ):
            if val is not None and abs(val - float(expected_fps)) > FRAME_RATE_TOLERANCE:
                rate_ok = False
                errors.append(
                    f"Frame rate mismatch ({label}): expected {expected_fps} fps, got {val:.4f} fps."
                )
        checks["frame_rate"] = rate_ok

    # 6. Duration
    scheduled_duration = expected_frame_count / float(expected_fps)
    tolerance = max(0.05, 1.0 / float(expected_fps))
    if meta.duration is None:
        errors.append(
            f"Duration metadata unavailable from FFprobe (expected ~{scheduled_duration:.3f}s)."
        )
    else:
        dur_ok = True
        if abs(meta.duration - scheduled_duration) > tolerance:
            dur_ok = False
            errors.append(
                f"Duration mismatch against scheduled frames: expected {scheduled_duration:.3f}s "
                f"(±{tolerance:.3f}s), got {meta.duration:.3f}s (source={meta.duration_source})."
            )
        if abs(meta.duration - float(expected_duration)) > tolerance:
            dur_ok = False
            errors.append(
                f"Duration mismatch against expected lesson duration: expected {float(expected_duration):.3f}s "
                f"(±{tolerance:.3f}s), got {meta.duration:.3f}s (source={meta.duration_source})."
            )
        checks["duration"] = dur_ok

    # 7. Frame count (exact when available; explicit warning + derived check when unavailable)
    if meta.frame_count is not None:
        if meta.frame_count == expected_frame_count:
            checks["frame_count"] = True
        else:
            errors.append(
                f"Frame count mismatch: expected {expected_frame_count}, got {meta.frame_count} "
                f"(source={meta.frame_count_source})."
            )
    else:
        if meta.duration is not None and meta.frame_rate is not None:
            derived_frames = int(round(meta.duration * meta.frame_rate))
            if derived_frames == expected_frame_count:
                checks["frame_count"] = True
                warnings.append(
                    f"FRAME_COUNT_UNAVAILABLE: FFprobe did not report nb_frames or nb_read_packets; "
                    f"derived round(duration * fps)={derived_frames} matches expected {expected_frame_count}."
                )
            else:
                errors.append(
                    f"Frame count unavailable from FFprobe and derived count mismatches: "
                    f"round({meta.duration:.3f} * {meta.frame_rate:.4f})={derived_frames} != {expected_frame_count}."
                )
        else:
            errors.append(
                f"Frame count metadata unavailable from FFprobe and cannot be derived "
                f"(expected {expected_frame_count})."
            )

    # 8. Optional audio stream checks (when narration is configured/expected)
    if expected_audio is not None:
        if meta.has_audio:
            checks["audio_stream_present"] = True
            exp_audio_codec = expected_audio.audio_codec.lower()
            if meta.audio_codec_name == exp_audio_codec:
                checks["audio_codec"] = True
            else:
                errors.append(
                    f"Audio codec mismatch: expected '{exp_audio_codec}', "
                    f"got '{meta.audio_codec_name or 'unavailable'}'."
                )

            if meta.audio_sample_rate == expected_audio.sample_rate:
                checks["audio_sample_rate"] = True
            else:
                errors.append(
                    f"Audio sample rate mismatch: expected {expected_audio.sample_rate} Hz, "
                    f"got {meta.audio_sample_rate}."
                )

            if meta.audio_channels == expected_audio.channels:
                checks["audio_channels"] = True
            else:
                errors.append(
                    f"Audio channel count mismatch: expected {expected_audio.channels} ({expected_audio.channel_layout}), "
                    f"got {meta.audio_channels}."
                )

            audio_tol = max(0.15, 1.0 / float(expected_fps))
            if meta.audio_duration is None:
                errors.append(
                    f"Audio duration metadata unavailable from FFprobe (expected ~{scheduled_duration:.3f}s)."
                )
            else:
                audio_dur_ok = True
                if abs(meta.audio_duration - scheduled_duration) > audio_tol:
                    audio_dur_ok = False
                    errors.append(
                        f"Audio duration mismatch against scheduled video duration: expected {scheduled_duration:.3f}s "
                        f"(±{audio_tol:.3f}s), got {meta.audio_duration:.3f}s (source={meta.audio_duration_source})."
                    )
                if abs(meta.audio_duration - float(expected_duration)) > audio_tol:
                    audio_dur_ok = False
                    errors.append(
                        f"Audio duration mismatch against expected lesson duration: expected {float(expected_duration):.3f}s "
                        f"(±{audio_tol:.3f}s), got {meta.audio_duration:.3f}s (source={meta.audio_duration_source})."
                    )
                checks["audio_duration"] = audio_dur_ok
        else:
            errors.append(
                "Expected narration audio stream is missing from the output MP4."
            )

    is_valid = all(checks.values()) and not errors
    return VideoValidationResult(
        valid=is_valid,
        video_path=str(path),
        expected=expected_spec,
        actual=meta.to_dict(),
        checks=checks,
        errors=errors,
        warnings=warnings,
        ffprobe_version=ffprobe_version,
    )
