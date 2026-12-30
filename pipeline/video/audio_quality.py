"""Stage 4.3.3 audio ducking, two-pass loudnorm normalization, and EBU R128 quality measurement.

Implements:
  - Deterministic BGM ducking using causal piecewise-linear volume envelope automation
    (``volume='<expr>':eval=frame``), keyed directly from merged narration timeline intervals.
    Overlapping narration clips merge into a single ducked span (no double-ducking);
    narration and SFX buses are never modified.
  - Two-pass EBU R128 loudness normalization via FFmpeg ``loudnorm`` with explicit
    192 kHz -> target sample-rate resampling and exact sample-count trimming on Pass 2.
  - Post-encode EBU R128 + float32 PCM quality measurement distinguishing target settings,
    actual measured output (integrated loudness, LRA, true peak, sample peak, clipped
    samples), and explicit validation status (including AAC inter-sample overshoot reporting).

Compatible with FFmpeg 4.3+ through FFmpeg 7+.
"""

from __future__ import annotations

import array
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pipeline.video.ffprobe import VideoAssemblyError
from pipeline.video.models import (
    AudioDuckingSettings,
    AudioNormalizationSettings,
    BgmTrackSpec,
    NarrationClipSpec,
    SfxClipSpec,
)

# --- Ducking constants ---
DEFAULT_DUCKING_DB = -12.0
DEFAULT_DUCKING_ATTACK = 0.2
DEFAULT_DUCKING_RELEASE = 0.8

MIN_DUCKING_DB = -60.0
MAX_DUCKING_DB = 0.0
MAX_DUCKING_ATTACK = 5.0
MAX_DUCKING_RELEASE = 10.0

DUCKING_POLICY = "deterministic_envelope_volume_automation"
DUCKING_CONTROL_SOURCE = "narration_timeline"

_ALLOWED_DUCKING_KEYS = frozenset({"enabled", "duckingDb", "attack", "release"})

# --- Normalization constants ---
DEFAULT_TARGET_LUFS = -16.0
DEFAULT_TRUE_PEAK_DBTP = -1.5
DEFAULT_TARGET_LRA = 11.0

MIN_TARGET_LUFS = -70.0
MAX_TARGET_LUFS = -5.0
MIN_TRUE_PEAK_DBTP = -9.0
MAX_TRUE_PEAK_DBTP = 0.0
MIN_TARGET_LRA = 1.0
MAX_TARGET_LRA = 20.0

NORMALIZATION_PROCESSING_MODE = "two_pass_loudnorm"
LOUDNESS_TOLERANCE_LU = 1.5
AAC_TRUE_PEAK_OVERSHOOT_TOLERANCE_DB = 1.0

_ALLOWED_NORMALIZATION_KEYS = frozenset({"enabled", "targetLufs", "truePeak", "lra"})

_LOUDNORM_NUMERIC_FIELDS = (
    "input_i",
    "input_tp",
    "input_lra",
    "input_thresh",
    "output_i",
    "output_tp",
    "output_lra",
    "output_thresh",
    "target_offset",
)
_LOUDNORM_INPUT_FINITE_FIELDS = (
    "input_i",
    "input_tp",
    "input_lra",
    "input_thresh",
    "target_offset",
)

_EPSILON = 1e-6


class AudioDuckingError(VideoAssemblyError):
    """Raised when audio.ducking configuration is invalid."""


class AudioNormalizationError(VideoAssemblyError):
    """Base error for Stage 4.3.3 loudness normalization failures."""


class AudioNormalizationConfigError(AudioNormalizationError):
    """Raised when audio.normalization configuration is invalid (CLI exit code 2)."""


class AudioNormalizationExecutionError(AudioNormalizationError):
    """Raised when loudnorm capability, Pass 1, Pass 2, or measurement fails (CLI exit code 1)."""


def _load_lesson_config(frame_manifest: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    raw_cfg_path = frame_manifest.get("config_path")
    if not isinstance(raw_cfg_path, str) or not raw_cfg_path.strip():
        return None
    cfg_path = Path(raw_cfg_path)
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AudioNormalizationConfigError(f"Failed to parse lesson config '{cfg_path}': {exc}") from exc
    if not isinstance(data, dict):
        raise AudioNormalizationConfigError(f"Lesson config root must be a JSON object: '{cfg_path}'.")
    return data


def _require_bounded_number(
    name: str,
    value: Any,
    *,
    default: float,
    minimum: float,
    maximum: float,
    error_cls: type[VideoAssemblyError],
    section: str,
) -> float:
    raw = default if value is None else value
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise error_cls(
            f"{section}.{name} must be a finite number in [{minimum}, {maximum}] (got {raw!r})."
        )
    num = float(raw)
    if not math.isfinite(num) or num < minimum or num > maximum:
        raise error_cls(
            f"{section}.{name} must be between {minimum} and {maximum} (got {raw!r})."
        )
    return num


# ---------------------------------------------------------------------------
# Ducking configuration & deterministic envelope generation
# ---------------------------------------------------------------------------


def load_and_validate_ducking(frame_manifest: Dict[str, Any]) -> AudioDuckingSettings:
    """Load and validate optional ``audio.ducking`` settings from lesson config.

    Returns ``AudioDuckingSettings(enabled=False)`` when omitted or null so existing
    lessons retain identical Stage 4.3.1/4.3.2 behavior.
    """
    lesson_config = _load_lesson_config(frame_manifest)
    if lesson_config is None:
        return AudioDuckingSettings(enabled=False)

    audio_cfg = lesson_config.get("audio")
    if audio_cfg is None:
        return AudioDuckingSettings(enabled=False)
    if not isinstance(audio_cfg, dict):
        raise AudioDuckingError("Lesson config 'audio' section must be a JSON object.")

    raw = audio_cfg.get("ducking")
    if raw is None:
        return AudioDuckingSettings(enabled=False)
    if not isinstance(raw, dict):
        raise AudioDuckingError("Lesson config 'audio.ducking' must be a JSON object.")

    unknown = sorted(set(raw.keys()) - _ALLOWED_DUCKING_KEYS)
    if unknown:
        raise AudioDuckingError(
            f"Unknown field(s) in audio.ducking: {', '.join(unknown)}."
        )

    enabled_raw = raw.get("enabled", True)
    if not isinstance(enabled_raw, bool):
        raise AudioDuckingError(f"audio.ducking.enabled must be a boolean (got {enabled_raw!r}).")

    ducking_db = _require_bounded_number(
        "duckingDb",
        raw.get("duckingDb"),
        default=DEFAULT_DUCKING_DB,
        minimum=MIN_DUCKING_DB,
        maximum=MAX_DUCKING_DB,
        error_cls=AudioDuckingError,
        section="audio.ducking",
    )
    attack = _require_bounded_number(
        "attack",
        raw.get("attack"),
        default=DEFAULT_DUCKING_ATTACK,
        minimum=0.0,
        maximum=MAX_DUCKING_ATTACK,
        error_cls=AudioDuckingError,
        section="audio.ducking",
    )
    release = _require_bounded_number(
        "release",
        raw.get("release"),
        default=DEFAULT_DUCKING_RELEASE,
        minimum=0.0,
        maximum=MAX_DUCKING_RELEASE,
        error_cls=AudioDuckingError,
        section="audio.ducking",
    )
    return AudioDuckingSettings(
        enabled=enabled_raw,
        ducking_db=ducking_db,
        attack=attack,
        release=release,
    )


def merge_narration_intervals(
    narration_clips: Sequence[NarrationClipSpec],
) -> List[Tuple[float, float]]:
    """Return sorted, non-overlapping merged ``(start, end)`` narration windows."""
    if not narration_clips:
        return []
    ordered = sorted(
        ((float(clip.start), float(clip.end)) for clip in narration_clips if float(clip.end) > float(clip.start)),
        key=lambda item: (item[0], item[1]),
    )
    if not ordered:
        return []
    merged: List[Tuple[float, float]] = [ordered[0]]
    for start, end in ordered[1:]:
        cur_start, cur_end = merged[-1]
        if start <= cur_end + _EPSILON:
            merged[-1] = (cur_start, max(cur_end, end))
        else:
            merged.append((start, end))
    return merged


def _format_num(value: float) -> str:
    formatted = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if formatted in ("", "-0") else formatted


def _interval_envelope_expr(
    start: float,
    end: float,
    *,
    gain_linear: float,
    attack: float,
    release: float,
) -> str:
    duration = max(0.0, end - start)
    eff_attack = min(max(0.0, attack), duration)
    eff_release = max(0.0, release)
    delta = 1.0 - gain_linear

    g_s = _format_num(gain_linear)
    d_s = _format_num(delta)
    s_s = _format_num(start)
    e_s = _format_num(end)

    # Release tail (t >= e)
    if eff_release > 1e-9:
        rel_end_s = _format_num(end + eff_release)
        r_s = _format_num(eff_release)
        after_end = f"if(lt(t,{rel_end_s}),{g_s}+{d_s}*(t-{e_s})/{r_s},1)"
    else:
        after_end = "1"

    # Hold region (s + eff_attack <= t <= e)
    hold_and_after = f"if(lte(t,{e_s}),{g_s},{after_end})"

    # Attack ramp (s <= t < s + eff_attack)
    if eff_attack > 1e-9:
        att_end_s = _format_num(start + eff_attack)
        a_s = _format_num(eff_attack)
        from_start = f"if(lt(t,{att_end_s}),1-{d_s}*(t-{s_s})/{a_s},{hold_and_after})"
    else:
        from_start = hold_and_after

    return f"if(lt(t,{s_s}),1,{from_start})"


def _balanced_min_expr(exprs: Sequence[str]) -> str:
    if len(exprs) == 1:
        return exprs[0]
    mid = len(exprs) // 2
    left = _balanced_min_expr(exprs[:mid])
    right = _balanced_min_expr(exprs[mid:])
    return f"min({left},{right})"


def build_ducking_volume_expression(
    intervals: Sequence[Tuple[float, float]],
    *,
    ducking_db: float,
    attack: float,
    release: float,
) -> str:
    """Build an FFmpeg ``volume`` expression implementing continuous BGM ducking.

    Each merged narration window produces a causal piecewise-linear envelope
    (1 -> g over ``attack``, held at ``g`` while narration is active, ramping
    g -> 1 over ``release`` after narration ends). Multiple windows combine via
    a balanced binary ``min(...)`` tree, which stays strictly continuous across
    short gaps (``gap < release``), avoids double-ducking, and is seek-independent.
    """
    if not intervals or ducking_db >= 0.0:
        return "1"
    gain_linear = 10.0 ** (float(ducking_db) / 20.0)
    per_interval = [
        _interval_envelope_expr(
            start,
            end,
            gain_linear=gain_linear,
            attack=attack,
            release=release,
        )
        for start, end in intervals
    ]
    return _balanced_min_expr(per_interval)


def build_ducking_manifest(
    settings: AudioDuckingSettings,
    *,
    narration_clips: Sequence[NarrationClipSpec],
    bgm_tracks: Sequence[BgmTrackSpec],
) -> Dict[str, Any]:
    """Build the ``audio_ducking`` manifest summary section."""
    intervals = merge_narration_intervals(narration_clips)
    gain_linear = round(10.0 ** (float(settings.ducking_db) / 20.0), 6)

    if not settings.enabled:
        active = False
        policy = "disabled"
        validation_status = "disabled"
    elif not bgm_tracks:
        active = False
        policy = "inactive_no_bgm"
        validation_status = "inactive"
    elif not intervals:
        active = False
        policy = "inactive_no_narration"
        validation_status = "inactive"
    elif settings.ducking_db >= 0.0:
        active = False
        policy = "inactive_zero_db"
        validation_status = "inactive"
    else:
        active = True
        policy = DUCKING_POLICY
        validation_status = "applied"

    return {
        "enabled": bool(settings.enabled),
        "active": active,
        "ducking_db": float(settings.ducking_db),
        "ducking_gain_linear": gain_linear,
        "attack": float(settings.attack),
        "release": float(settings.release),
        "control_source": DUCKING_CONTROL_SOURCE,
        "policy": policy,
        "narration_intervals": [
            {"start": round(s, 6), "end": round(e, 6), "duration": round(e - s, 6)}
            for s, e in intervals
        ],
        "bgm_track_count": len(bgm_tracks),
        "narration_unaffected": True,
        "sfx_unaffected": True,
        "validation_status": validation_status,
    }


# ---------------------------------------------------------------------------
# Normalization configuration & two-pass FFmpeg loudnorm
# ---------------------------------------------------------------------------


def load_and_validate_normalization(frame_manifest: Dict[str, Any]) -> AudioNormalizationSettings:
    """Load and validate optional ``audio.normalization`` settings from lesson config.

    Returns ``AudioNormalizationSettings(enabled=False)`` when omitted or null so existing
    lessons retain identical Stage 4.3.1/4.3.2 behavior.
    """
    lesson_config = _load_lesson_config(frame_manifest)
    if lesson_config is None:
        return AudioNormalizationSettings(enabled=False)

    audio_cfg = lesson_config.get("audio")
    if audio_cfg is None:
        return AudioNormalizationSettings(enabled=False)
    if not isinstance(audio_cfg, dict):
        raise AudioNormalizationConfigError("Lesson config 'audio' section must be a JSON object.")

    raw = audio_cfg.get("normalization")
    if raw is None:
        return AudioNormalizationSettings(enabled=False)
    if not isinstance(raw, dict):
        raise AudioNormalizationConfigError("Lesson config 'audio.normalization' must be a JSON object.")

    unknown = sorted(set(raw.keys()) - _ALLOWED_NORMALIZATION_KEYS)
    if unknown:
        raise AudioNormalizationConfigError(
            f"Unknown field(s) in audio.normalization: {', '.join(unknown)}."
        )

    enabled_raw = raw.get("enabled", True)
    if not isinstance(enabled_raw, bool):
        raise AudioNormalizationConfigError(
            f"audio.normalization.enabled must be a boolean (got {enabled_raw!r})."
        )

    target_lufs = _require_bounded_number(
        "targetLufs",
        raw.get("targetLufs"),
        default=DEFAULT_TARGET_LUFS,
        minimum=MIN_TARGET_LUFS,
        maximum=MAX_TARGET_LUFS,
        error_cls=AudioNormalizationConfigError,
        section="audio.normalization",
    )
    true_peak = _require_bounded_number(
        "truePeak",
        raw.get("truePeak"),
        default=DEFAULT_TRUE_PEAK_DBTP,
        minimum=MIN_TRUE_PEAK_DBTP,
        maximum=MAX_TRUE_PEAK_DBTP,
        error_cls=AudioNormalizationConfigError,
        section="audio.normalization",
    )
    lra = _require_bounded_number(
        "lra",
        raw.get("lra"),
        default=DEFAULT_TARGET_LRA,
        minimum=MIN_TARGET_LRA,
        maximum=MAX_TARGET_LRA,
        error_cls=AudioNormalizationConfigError,
        section="audio.normalization",
    )
    return AudioNormalizationSettings(
        enabled=enabled_raw,
        target_lufs=target_lufs,
        true_peak=true_peak,
        lra=lra,
    )


def check_ffmpeg_filter_available(ffmpeg_binary: str, filter_name: str) -> bool:
    """Return True if ``ffmpeg_binary`` reports ``filter_name`` in ``-filters``."""
    try:
        proc = subprocess.run(
            [ffmpeg_binary, "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    if proc.returncode != 0:
        return False
    pattern = re.compile(rf"(?m)^\s*[TSC\.]+?\s+{re.escape(filter_name)}\s+")
    return bool(pattern.search(proc.stdout or ""))


def parse_loudnorm_json(
    stderr_text: str,
    *,
    require_finite_input: bool = True,
) -> Dict[str, Any]:
    """Extract and validate the JSON stats block emitted by FFmpeg ``loudnorm``."""
    if not stderr_text:
        raise AudioNormalizationExecutionError(
            "FFmpeg loudnorm produced no stderr output to parse."
        )

    candidates: List[Dict[str, Any]] = []
    search_start = 0
    while True:
        brace_start = stderr_text.find("{", search_start)
        if brace_start == -1:
            break
        brace_end = stderr_text.find("}", brace_start)
        if brace_end == -1:
            break
        snippet = stderr_text[brace_start : brace_end + 1]
        if '"input_i"' in snippet and '"output_i"' in snippet:
            try:
                parsed = json.loads(snippet)
            except json.JSONDecodeError as exc:
                raise AudioNormalizationExecutionError(
                    f"Malformed loudnorm JSON output: {exc}"
                ) from exc
            if isinstance(parsed, dict):
                candidates.append(parsed)
        search_start = brace_end + 1

    if not candidates:
        raise AudioNormalizationExecutionError(
            "Could not locate loudnorm JSON measurement block in FFmpeg output."
        )

    raw = candidates[-1]
    result: Dict[str, Any] = {}
    for field_name in _LOUDNORM_NUMERIC_FIELDS:
        if field_name not in raw:
            raise AudioNormalizationExecutionError(
                f"loudnorm JSON output is missing required field '{field_name}'."
            )
        try:
            num = float(raw[field_name])
        except (TypeError, ValueError) as exc:
            raise AudioNormalizationExecutionError(
                f"loudnorm JSON field '{field_name}' is not numeric (got {raw[field_name]!r})."
            ) from exc
        result[field_name] = num

    norm_type = raw.get("normalization_type")
    result["normalization_type"] = str(norm_type) if norm_type is not None else None

    if require_finite_input:
        non_finite = [
            f for f in _LOUDNORM_INPUT_FINITE_FIELDS if not math.isfinite(result[f])
        ]
        if non_finite:
            raise AudioNormalizationExecutionError(
                f"loudnorm Pass 1 returned non-finite input measurement(s) for "
                f"{', '.join(non_finite)} (audio mix may be completely silent)."
            )

    return result


def append_loudnorm_pass1_filter(
    base_filter_complex: str,
    *,
    settings: AudioNormalizationSettings,
    sample_rate: int = 48000,
    channel_layout: str = "stereo",
) -> str:
    """Append the Pass 1 ``loudnorm`` measurement stage to a filter graph ending in ``[aout]``.

    Explicitly inserts ``aformat`` before ``loudnorm`` because FFmpeg 4.3 can otherwise
    propagate ``loudnorm``'s internal 192 kHz rate upstream into ``atrim=end_sample=...``,
    truncating the audio timeline by 4x.
    """
    if not base_filter_complex.endswith("[aout]"):
        raise ValueError("base_filter_complex must end with '[aout]'.")
    pre_graph = base_filter_complex[:-6] + "[aout_pre]"
    pin_fmt = f"aformat=sample_fmts=fltp:sample_rates={int(sample_rate)}:channel_layouts={channel_layout}"
    ln = (
        f"loudnorm=I={settings.target_lufs:.2f}"
        f":TP={settings.true_peak:.2f}"
        f":LRA={settings.lra:.2f}"
        f":print_format=json"
    )
    return f"{pre_graph};[aout_pre]{pin_fmt},{ln}[aout_ln]"


def append_loudnorm_pass2_filter(
    base_filter_complex: str,
    *,
    settings: AudioNormalizationSettings,
    measured: Dict[str, Any],
    sample_rate: int,
    total_samples: int,
    channel_layout: str,
) -> str:
    """Append Pass 2 ``loudnorm`` with explicit pre-pinning, resampling, and sample-count trim.

    FFmpeg's ``loudnorm`` internally upsamples to 192 kHz and (in FFmpeg 4.3) can negotiate
    192 kHz upstream into ``atrim=end_sample=...`` unless ``aformat`` pins the input rate
    before ``loudnorm`` as well as after ``aresample``.
    """
    if not base_filter_complex.endswith("[aout]"):
        raise ValueError("base_filter_complex must end with '[aout]'.")
    pre_graph = base_filter_complex[:-6] + "[aout_pre]"
    pin_fmt = f"aformat=sample_fmts=fltp:sample_rates={int(sample_rate)}:channel_layouts={channel_layout}"
    ln = (
        f"loudnorm=I={settings.target_lufs:.2f}"
        f":TP={settings.true_peak:.2f}"
        f":LRA={settings.lra:.2f}"
        f":measured_I={float(measured['input_i']):.2f}"
        f":measured_TP={float(measured['input_tp']):.2f}"
        f":measured_LRA={float(measured['input_lra']):.2f}"
        f":measured_thresh={float(measured['input_thresh']):.2f}"
        f":offset={float(measured['target_offset']):.2f}"
        f":linear=true"
        f":print_format=json"
    )
    return (
        f"{pre_graph};[aout_pre]{pin_fmt},{ln},"
        f"aresample={int(sample_rate)},"
        f"{pin_fmt},"
        f"atrim=start_sample=0:end_sample={int(total_samples)},"
        f"asetpts=PTS-STARTPTS[aout]"
    )


def build_loudnorm_pass1_command(
    *,
    ffmpeg_binary: str,
    scheduled_duration: float,
    filter_complex_pass1: str,
    narration_clips: Sequence[NarrationClipSpec] = (),
    bgm_tracks: Sequence[BgmTrackSpec] = (),
    sfx_clips: Sequence[SfxClipSpec] = (),
) -> List[str]:
    """Construct the audio-only FFmpeg command for Pass 1 ``loudnorm`` measurement.

    Input indices start at 0 (no video input); callers must build ``base_filter_complex``
    with ``audio_input_offset=0``. Uses ``-loglevel info`` so FFmpeg emits the JSON summary.
    """
    cmd: List[str] = [
        ffmpeg_binary,
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
    ]
    for clip in narration_clips:
        cmd.extend(["-i", str(clip.resolved_path)])
    for track in bgm_tracks:
        if track.loops_applied:
            cmd.extend(["-stream_loop", "-1"])
        cmd.extend(["-i", str(track.resolved_path)])
    for sfx in sfx_clips:
        cmd.extend(["-i", str(sfx.resolved_path)])

    cmd.extend(
        [
            "-filter_complex",
            filter_complex_pass1,
            "-map",
            "[aout_ln]",
            "-t",
            f"{float(scheduled_duration):.6f}",
            "-f",
            "null",
            "-",
        ]
    )
    return cmd


def run_loudnorm_pass1(
    *,
    ffmpeg_binary: str,
    scheduled_duration: float,
    base_filter_complex_pass1: str,
    settings: AudioNormalizationSettings,
    narration_clips: Sequence[NarrationClipSpec] = (),
    bgm_tracks: Sequence[BgmTrackSpec] = (),
    sfx_clips: Sequence[SfxClipSpec] = (),
    sample_rate: int = 48000,
    channel_layout: str = "stereo",
) -> Tuple[Dict[str, Any], List[str], str]:
    """Verify ``loudnorm`` availability, execute Pass 1, and return parsed measurements."""
    if not check_ffmpeg_filter_available(ffmpeg_binary, "loudnorm"):
        raise AudioNormalizationExecutionError(
            f"FFmpeg executable '{ffmpeg_binary}' does not report the 'loudnorm' filter; "
            f"cannot perform requested two-pass loudness normalization."
        )

    pass1_graph = append_loudnorm_pass1_filter(
        base_filter_complex_pass1,
        settings=settings,
        sample_rate=sample_rate,
        channel_layout=channel_layout,
    )
    cmd = build_loudnorm_pass1_command(
        ffmpeg_binary=ffmpeg_binary,
        scheduled_duration=scheduled_duration,
        filter_complex_pass1=pass1_graph,
        narration_clips=narration_clips,
        bgm_tracks=bgm_tracks,
        sfx_clips=sfx_clips,
    )
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise AudioNormalizationExecutionError(
            f"Failed to execute FFmpeg loudnorm Pass 1: {exc}"
        ) from exc

    stderr_text = proc.stderr or ""
    if proc.returncode != 0:
        detail = (stderr_text or proc.stdout or "").strip()
        raise AudioNormalizationExecutionError(
            f"FFmpeg loudnorm Pass 1 failed with exit code {proc.returncode}: "
            f"{detail or 'no diagnostic output'}"
        )

    measured = parse_loudnorm_json(stderr_text, require_finite_input=True)
    return measured, cmd, stderr_text


# ---------------------------------------------------------------------------
# EBU R128 loudness, true-peak, and sample-clipping measurement
# ---------------------------------------------------------------------------

_EBUR128_INTEGRATED_RE = re.compile(
    r"Integrated loudness:\s*\r?\n\s*I:\s*([-+]?\d+(?:\.\d+)?|[-+]?inf|nan)\s*LUFS",
    re.IGNORECASE,
)
_EBUR128_LRA_RE = re.compile(
    r"Loudness range:\s*\r?\n\s*LRA:\s*([-+]?\d+(?:\.\d+)?|[-+]?inf|nan)\s*LU",
    re.IGNORECASE,
)
_EBUR128_SAMPLE_PEAK_RE = re.compile(
    r"Sample peak:\s*\r?\n\s*Peak:\s*([-+]?\d+(?:\.\d+)?|[-+]?inf|nan)\s*dBFS",
    re.IGNORECASE,
)
_EBUR128_TRUE_PEAK_RE = re.compile(
    r"True peak:\s*\r?\n\s*Peak:\s*([-+]?\d+(?:\.\d+)?|[-+]?inf|nan)\s*dB(?:FS|TP)",
    re.IGNORECASE,
)


def _parse_ebur128_metric(pattern: re.Pattern[str], text: str) -> Optional[float]:
    match = pattern.search(text)
    if not match:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_ebur128_summary(stderr_text: str) -> Dict[str, Optional[float]]:
    """Parse FFmpeg ``ebur128=peak=true+sample`` summary metrics from stderr."""
    if not stderr_text or "Summary:" not in stderr_text:
        raise ValueError("Missing ebur128 'Summary:' block in FFmpeg stderr output.")
    summary_text = stderr_text[stderr_text.rfind("Summary:") :]
    return {
        "integrated_loudness": _parse_ebur128_metric(_EBUR128_INTEGRATED_RE, summary_text),
        "loudness_range": _parse_ebur128_metric(_EBUR128_LRA_RE, summary_text),
        "sample_peak": _parse_ebur128_metric(_EBUR128_SAMPLE_PEAK_RE, summary_text),
        "true_peak": _parse_ebur128_metric(_EBUR128_TRUE_PEAK_RE, summary_text),
    }


def _count_clipped_f32_samples(pcm_bytes: bytes) -> Optional[int]:
    """Count float32 PCM samples with magnitude >= 1.0 (digital full scale)."""
    usable_len = len(pcm_bytes) - (len(pcm_bytes) % 4)
    if usable_len <= 0:
        return None
    samples = array.array("f")
    samples.frombytes(pcm_bytes[:usable_len])
    if sys.byteorder != "little":
        samples.byteswap()
    if max(samples) < 1.0 and min(samples) > -1.0:
        return 0
    return sum(1 for x in samples if x >= 1.0 or x <= -1.0)


def _unavailable_quality_report(
    probe_meta: Optional[Dict[str, Any]],
    error: str,
) -> Dict[str, Any]:
    meta = probe_meta if isinstance(probe_meta, dict) else {}
    return {
        "available": False,
        "integrated_loudness": None,
        "loudness_range": None,
        "true_peak": None,
        "sample_peak": None,
        "clipped_samples": None,
        "duration": meta.get("audio_duration"),
        "sample_rate": meta.get("audio_sample_rate"),
        "channel_layout": meta.get("audio_channel_layout"),
        "validation_status": "unavailable",
        "checks": {},
        "warnings": [],
        "errors": [error],
        "error": error,
    }


def measure_audio_quality(
    media_path: Path,
    *,
    ffmpeg_binary: str,
    probe_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Measure encoded audio quality (EBU R128 loudness, true peak, sample peak, clipping)."""
    cmd = [
        ffmpeg_binary,
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
        "-i",
        str(media_path),
        "-vn",
        "-af",
        "ebur128=peak=true+sample",
        "-f",
        "f32le",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False)
    except OSError as exc:
        return _unavailable_quality_report(probe_meta, f"Failed to execute FFmpeg ebur128: {exc}")

    raw_stderr = proc.stderr
    if isinstance(raw_stderr, bytes):
        stderr_text = raw_stderr.decode("utf-8", errors="replace")
    else:
        stderr_text = raw_stderr or ""
    if proc.returncode != 0:
        detail = stderr_text.strip() or f"exit code {proc.returncode}"
        return _unavailable_quality_report(
            probe_meta, f"FFmpeg ebur128 measurement failed: {detail}"
        )

    try:
        summary = parse_ebur128_summary(stderr_text)
    except ValueError as exc:
        return _unavailable_quality_report(probe_meta, str(exc))

    raw_stdout = proc.stdout
    clipped_samples = (
        _count_clipped_f32_samples(raw_stdout) if isinstance(raw_stdout, (bytes, bytearray)) else None
    )
    meta = probe_meta if isinstance(probe_meta, dict) else {}
    return {
        "available": True,
        "integrated_loudness": summary["integrated_loudness"],
        "loudness_range": summary["loudness_range"],
        "true_peak": summary["true_peak"],
        "sample_peak": summary["sample_peak"],
        "clipped_samples": clipped_samples,
        "duration": meta.get("audio_duration"),
        "sample_rate": meta.get("audio_sample_rate"),
        "channel_layout": meta.get("audio_channel_layout"),
        "validation_status": "measured",
        "checks": {},
        "warnings": [],
        "errors": [],
        "error": None,
    }


def evaluate_audio_quality(
    quality: Dict[str, Any],
    *,
    normalization_settings: Optional[AudioNormalizationSettings],
    normalization_active: bool,
) -> Dict[str, Any]:
    """Evaluate measured audio quality against targets (distinguishing target vs measured vs status)."""
    result = dict(quality)
    checks: Dict[str, bool] = {}
    warnings: List[str] = list(quality.get("warnings") or [])
    errors: List[str] = list(quality.get("errors") or [])

    available = bool(result.get("available"))
    integrated = result.get("integrated_loudness")
    true_peak = result.get("true_peak")
    clipped = result.get("clipped_samples")

    if normalization_active and normalization_settings is not None:
        if not available:
            result["validation_status"] = "failed"
            if not errors:
                errors.append("Audio quality measurements are unavailable after loudness normalization.")
            result["checks"] = {
                "measurement_available": False,
                "integrated_loudness_within_target": False,
                "true_peak_within_ceiling": False,
                "no_clipped_samples": False,
            }
            result["warnings"] = warnings
            result["errors"] = errors
            return result

        checks["measurement_available"] = True

        target_i = float(normalization_settings.target_lufs)
        target_tp = float(normalization_settings.true_peak)
        ceiling_tp = min(0.0, target_tp + AAC_TRUE_PEAK_OVERSHOOT_TOLERANCE_DB)

        if integrated is None:
            checks["integrated_loudness_within_target"] = False
            errors.append(
                f"Measured integrated loudness is unavailable (target {target_i:.2f} LUFS)."
            )
        elif abs(float(integrated) - target_i) <= LOUDNESS_TOLERANCE_LU:
            checks["integrated_loudness_within_target"] = True
        else:
            checks["integrated_loudness_within_target"] = False
            errors.append(
                f"Integrated loudness {float(integrated):.2f} LUFS exceeds tolerance "
                f"(target {target_i:.2f} ±{LOUDNESS_TOLERANCE_LU:.2f} LUFS)."
            )

        if true_peak is None:
            checks["true_peak_within_ceiling"] = False
            errors.append(
                f"Measured true peak is unavailable (target <= {target_tp:.2f} dBTP)."
            )
        elif float(true_peak) <= ceiling_tp:
            checks["true_peak_within_ceiling"] = True
            if float(true_peak) > target_tp:
                overshoot = float(true_peak) - target_tp
                warnings.append(
                    f"AAC inter-sample true-peak overshoot: measured {float(true_peak):.2f} dBTP "
                    f"(+{overshoot:.2f} dB above target {target_tp:.2f} dBTP, within ceiling "
                    f"{ceiling_tp:.2f} dBTP)."
                )
        else:
            checks["true_peak_within_ceiling"] = False
            errors.append(
                f"True peak {float(true_peak):.2f} dBTP exceeds ceiling {ceiling_tp:.2f} dBTP "
                f"(target {target_tp:.2f} dBTP + {AAC_TRUE_PEAK_OVERSHOOT_TOLERANCE_DB:.2f} dB AAC tolerance)."
            )

        if clipped is None:
            checks["no_clipped_samples"] = True
            warnings.append("Decoded float32 PCM sample count unavailable; clipping check skipped.")
        elif int(clipped) == 0:
            checks["no_clipped_samples"] = True
        else:
            checks["no_clipped_samples"] = False
            errors.append(f"Detected {int(clipped)} clipped sample(s) (|x| >= 1.0) in decoded audio.")

        result["validation_status"] = "succeeded" if (all(checks.values()) and not errors) else "failed"
    else:
        if available:
            if true_peak is not None and float(true_peak) > 0.0:
                warnings.append(
                    f"Measured true peak {float(true_peak):.2f} dBTP exceeds 0.0 dBTP (normalization disabled)."
                )
            if clipped is not None and int(clipped) > 0:
                warnings.append(
                    f"Detected {int(clipped)} clipped sample(s) (|x| >= 1.0) in decoded audio (normalization disabled)."
                )
            result["validation_status"] = "measured"
        else:
            result["validation_status"] = "unavailable"

    result["checks"] = checks
    result["warnings"] = warnings
    result["errors"] = errors
    return result


def build_empty_normalization_manifest(
    settings: Optional[AudioNormalizationSettings] = None,
    *,
    active: bool = False,
    validation_status: Optional[str] = None,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Return a consistently shaped ``audio_normalization`` manifest dictionary."""
    enabled = bool(settings.enabled) if settings is not None else False
    if validation_status is None:
        validation_status = "disabled" if not enabled else ("inactive" if not active else "skipped")
    return {
        "enabled": enabled,
        "active": active,
        "target_lufs": float(settings.target_lufs) if settings is not None else None,
        "target_true_peak": float(settings.true_peak) if settings is not None else None,
        "target_lra": float(settings.lra) if settings is not None else None,
        "processing_mode": NORMALIZATION_PROCESSING_MODE if enabled else "none",
        "measured_input": None,
        "measured_output": None,
        "applied_gain": None,
        "normalization_type": None,
        "validation_status": validation_status,
        "checks": {},
        "warnings": [],
        "errors": [error] if error else [],
    }


def build_empty_quality_manifest(validation_status: str = "not_applicable") -> Dict[str, Any]:
    """Return a consistently shaped ``audio_quality`` manifest dictionary."""
    return {
        "available": False,
        "integrated_loudness": None,
        "loudness_range": None,
        "true_peak": None,
        "sample_peak": None,
        "clipped_samples": None,
        "duration": None,
        "sample_rate": None,
        "channel_layout": None,
        "validation_status": validation_status,
        "checks": {},
        "warnings": [],
        "errors": [],
        "error": None,
    }
