"""Deterministic narration validation, sample-accurate timing, and FFmpeg mixing."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pipeline.validators import resolve_lesson_path
from pipeline.video.ffprobe import (
    FFprobeExecutionError,
    VideoAssemblyError,
    probe_audio_file,
)
from pipeline.video.models import AudioEncodingSettings, NarrationClipSpec

SUPPORTED_AUDIO_CODECS = ("aac",)
SUPPORTED_AUDIO_SAMPLE_RATES = (44100, 48000)

DEFAULT_AUDIO_CODEC = "aac"
DEFAULT_AUDIO_SAMPLE_RATE = 48000
DEFAULT_AUDIO_BITRATE = "192k"
DEFAULT_AUDIO_CHANNELS = 2
DEFAULT_AUDIO_CHANNEL_LAYOUT = "stereo"
MIXING_GAIN_POLICY = "concurrency_headroom_scaling"
_OVERLAP_EPSILON_SECONDS = 1e-6

_BITRATE_RE = re.compile(r"^(\d+)([kKmM]?)$")


class NarrationError(VideoAssemblyError):
    """Raised when narration configuration, files, or timing constraints are invalid."""


def _validate_positive_optional_float(name: str, value: Any, clip_id: str) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NarrationError(
            f"Narration clip '{clip_id}' has invalid '{name}' (expected positive number, got {value!r})."
        )
    num = float(value)
    if not math.isfinite(num) or num <= 0:
        raise NarrationError(
            f"Narration clip '{clip_id}' has invalid '{name}' (must be > 0, got {value!r})."
        )
    return num


def resolve_audio_encoding_settings(lesson_config: Dict[str, Any]) -> AudioEncodingSettings:
    """Resolve and validate AAC audio encoding settings from lesson video config."""
    video = lesson_config.get("video") if isinstance(lesson_config, dict) else None
    if not isinstance(video, dict):
        video = {}

    codec = str(video.get("audioCodec", DEFAULT_AUDIO_CODEC)).strip().lower()
    if codec not in SUPPORTED_AUDIO_CODECS:
        raise NarrationError(
            f"Unsupported audioCodec '{codec}'. Supported codecs: {', '.join(SUPPORTED_AUDIO_CODECS)}."
        )

    sample_rate = video.get("audioSampleRate", DEFAULT_AUDIO_SAMPLE_RATE)
    if (
        isinstance(sample_rate, bool)
        or not isinstance(sample_rate, int)
        or sample_rate not in SUPPORTED_AUDIO_SAMPLE_RATES
    ):
        raise NarrationError(
            f"Unsupported audioSampleRate {sample_rate!r}. "
            f"Supported rates: {', '.join(str(r) for r in SUPPORTED_AUDIO_SAMPLE_RATES)}."
        )

    bitrate = str(video.get("audioBitrate", DEFAULT_AUDIO_BITRATE)).strip()
    match = _BITRATE_RE.match(bitrate)
    if not match or int(match.group(1)) <= 0:
        raise NarrationError(
            f"Invalid audioBitrate '{bitrate}'. Expected positive rate such as '128k' or '192k'."
        )

    return AudioEncodingSettings(
        audio_codec=codec,
        sample_rate=sample_rate,
        bitrate=bitrate,
        channels=DEFAULT_AUDIO_CHANNELS,
        channel_layout=DEFAULT_AUDIO_CHANNEL_LAYOUT,
    )


def compute_max_concurrent_clips(clips: Sequence[NarrationClipSpec]) -> int:
    """Return the maximum number of narration clips simultaneously active on the timeline.

    Uses a deterministic sweep-line where clip-end events at timestamp ``t`` are processed
    before clip-start events at ``t`` (so touching sequential clips have concurrency 1).
    Tiny floating-point boundary overlaps <= 1e-6s are treated as non-overlapping.
    """
    if not clips:
        return 0
    if len(clips) == 1:
        return 1

    events: List[tuple[float, int]] = []
    for clip in clips:
        # Shrink end slightly by epsilon so touching boundaries never spuriously overlap.
        events.append((float(clip.start), 1))
        events.append((float(clip.end) - _OVERLAP_EPSILON_SECONDS, -1))
    # Sort by timestamp; process -1 (end) before +1 (start) at equal timestamps.
    events.sort(key=lambda item: (item[0], item[1]))

    active = 0
    max_active = 0
    for _t, delta in events:
        active += delta
        if active > max_active:
            max_active = active
    return max(1, max_active)


def _build_mixing_summary(clips: Sequence[NarrationClipSpec]) -> Dict[str, Any]:
    count = len(clips)
    max_concurrent = compute_max_concurrent_clips(clips)
    if count <= 1 or max_concurrent <= 0:
        return {
            "policy": MIXING_GAIN_POLICY,
            "input_count": count,
            "max_concurrent_clips": max_concurrent,
            "amix_compensation_gain": 1.0,
            "effective_per_clip_gain": 1.0,
        }
    compensation_gain = count / float(max_concurrent)
    effective_gain = 1.0 / float(max_concurrent)
    return {
        "policy": MIXING_GAIN_POLICY,
        "input_count": count,
        "max_concurrent_clips": max_concurrent,
        "amix_compensation_gain": round(compensation_gain, 6),
        "effective_per_clip_gain": round(effective_gain, 6),
    }


def _empty_narration_plan(
    *,
    mode: str,
    audio_settings: AudioEncodingSettings,
    total_samples: int,
    unassigned_clip_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "enabled": False,
        "mode": mode,
        "audio_settings": audio_settings,
        "clips": [],
        "unassigned_clip_ids": list(unassigned_clip_ids or []),
        "overlaps": [],
        "mixing": _build_mixing_summary([]),
        "total_samples": total_samples,
    }
def _load_lesson_config(frame_manifest: Dict[str, Any]) -> tuple[Optional[Dict[str, Any]], Optional[Path]]:
    raw_cfg_path = frame_manifest.get("config_path")
    if not isinstance(raw_cfg_path, str) or not raw_cfg_path.strip():
        return None, None
    cfg_path = Path(raw_cfg_path)
    if not cfg_path.is_file():
        return None, None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NarrationError(f"Failed to parse lesson config '{cfg_path}': {exc}") from exc
    if not isinstance(data, dict):
        raise NarrationError(f"Lesson config root must be a JSON object: '{cfg_path}'.")
    return data, cfg_path.parent


def load_and_validate_narration(
    frame_manifest: Dict[str, Any],
    *,
    expected_duration: float,
    ffprobe_binary: Optional[str] = None,
    include_narration: bool = True,
    require_narration: bool = False,
) -> Dict[str, Any]:
    """Read audio.narration, validate files and timing with FFprobe, and build a mix plan.

    Never invents default durations for omitted declaredDuration/maxDuration fields,
    never moves clips silently, and never speeds up or time-stretches narration.
    """
    if include_narration is False and require_narration is True:
        raise NarrationError("Cannot combine silent mode with require_narration=True.")

    lesson_config, lesson_dir = _load_lesson_config(frame_manifest)
    audio_settings = resolve_audio_encoding_settings(lesson_config or {})

    if not include_narration:
        return _empty_narration_plan(
            mode="silent_forced",
            audio_settings=audio_settings,
            total_samples=int(round(expected_duration * audio_settings.sample_rate)),
        )

    if lesson_config is None or lesson_dir is None:
        if require_narration:
            raise NarrationError(
                "Narration is required, but lesson config_path is missing or unreadable in render_manifest.json."
            )
        return _empty_narration_plan(
            mode="silent",
            audio_settings=audio_settings,
            total_samples=int(round(expected_duration * audio_settings.sample_rate)),
        )

    audio_cfg = lesson_config.get("audio")
    if audio_cfg is None:
        narration_entries: Any = []
    elif isinstance(audio_cfg, dict):
        narration_entries = audio_cfg.get("narration", [])
    else:
        raise NarrationError("Lesson config 'audio' section must be a JSON object.")

    if not isinstance(narration_entries, list):
        raise NarrationError("Lesson config 'audio.narration' must be an array.")

    seen_ids: set[str] = set()
    unassigned_ids: List[str] = []
    staged: List[tuple[float, int, NarrationClipSpec]] = []
    total_samples = int(round(float(expected_duration) * audio_settings.sample_rate))

    for idx, entry in enumerate(narration_entries):
        if not isinstance(entry, dict):
            raise NarrationError(f"audio.narration[{idx}] must be a JSON object.")

        clip_id = entry.get("id")
        if not isinstance(clip_id, str) or not clip_id.strip():
            raise NarrationError(f"audio.narration[{idx}].id must be a non-empty string.")
        if clip_id in seen_ids:
            raise NarrationError(f"Duplicate narration clip id '{clip_id}'.")
        seen_ids.add(clip_id)

        scene_id = entry.get("sceneId")
        if not isinstance(scene_id, str) or not scene_id.strip():
            raise NarrationError(f"Narration clip '{clip_id}' must specify a non-empty 'sceneId'.")

        start_raw = entry.get("start")
        if isinstance(start_raw, bool) or not isinstance(start_raw, (int, float)):
            raise NarrationError(
                f"Narration clip '{clip_id}' has invalid start time (got {start_raw!r})."
            )
        start = float(start_raw)
        if not math.isfinite(start) or start < 0.0:
            raise NarrationError(
                f"Narration clip '{clip_id}' has negative or non-finite start time ({start_raw!r})."
            )
        if start >= float(expected_duration) - 1e-9:
            raise NarrationError(
                f"Narration clip '{clip_id}' starts at {start:.3f}s, at or past video duration ({expected_duration:.3f}s)."
            )

        declared_duration = _validate_positive_optional_float(
            "declaredDuration", entry.get("declaredDuration"), clip_id
        )
        max_duration = _validate_positive_optional_float(
            "maxDuration", entry.get("maxDuration"), clip_id
        )

        text_raw = entry.get("text")
        if text_raw is not None and not isinstance(text_raw, str):
            raise NarrationError(f"Narration clip '{clip_id}' has non-string 'text'.")

        clip_file = entry.get("file")
        if clip_file is None:
            unassigned_ids.append(clip_id)
            if require_narration:
                raise NarrationError(
                    f"Narration clip '{clip_id}' has no audio file assigned (file=null)."
                )
            continue

        if not isinstance(clip_file, str) or not clip_file.strip():
            raise NarrationError(
                f"Narration clip '{clip_id}' has invalid 'file' value (got {clip_file!r})."
            )

        resolved_path, traversal_error = resolve_lesson_path(clip_file, lesson_dir)
        if resolved_path is None:
            raise NarrationError(
                f"Invalid path for narration clip '{clip_id}': {traversal_error}"
            )
        if not resolved_path.is_file():
            raise NarrationError(
                f"Missing narration audio file for clip '{clip_id}': '{clip_file}' (resolved to '{resolved_path}')."
            )
        if resolved_path.stat().st_size <= 0:
            raise NarrationError(
                f"Empty narration audio file (0 bytes) for clip '{clip_id}': '{clip_file}'."
            )

        try:
            audio_meta, _ = probe_audio_file(resolved_path, ffprobe_binary=ffprobe_binary)
        except FFprobeExecutionError as exc:
            raise NarrationError(
                f"Invalid or corrupt narration audio for clip '{clip_id}' ('{clip_file}'): {exc}"
            ) from exc

        actual_duration = float(audio_meta.duration)  # guaranteed > 0 by probe_audio_file
        end = start + actual_duration

        if max_duration is not None and actual_duration > max_duration + 1e-6:
            overflow = actual_duration - max_duration
            raise NarrationError(
                f"Narration clip '{clip_id}' actual duration ({actual_duration:.3f}s) exceeds "
                f"maxDuration ({max_duration:.3f}s) by {overflow:.3f}s. Narration will NOT be sped up or time-stretched."
            )

        if end > float(expected_duration) + 1e-6:
            overflow = end - float(expected_duration)
            raise NarrationError(
                f"Narration clip '{clip_id}' ({start:.3f}s–{end:.3f}s) exceeds video duration "
                f"({expected_duration:.3f}s) by {overflow:.3f}s. Narration will NOT be moved or time-stretched."
            )

        start_samples = int(round(start * audio_settings.sample_rate))
        staged.append(
            (
                start,
                idx,
                NarrationClipSpec(
                    id=clip_id,
                    scene_id=scene_id,
                    file=clip_file,
                    resolved_path=resolved_path,
                    start=start,
                    start_samples=start_samples,
                    actual_duration=actual_duration,
                    end=end,
                    declared_duration=declared_duration,
                    max_duration=max_duration,
                    text=text_raw,
                    source_codec=audio_meta.codec_name,
                    source_sample_rate=audio_meta.sample_rate,
                    source_channels=audio_meta.channels,
                ),
            )
        )

    if not staged:
        if require_narration:
            raise NarrationError("No assigned narration audio clips were found in audio.narration.")
        return _empty_narration_plan(
            mode="silent_unassigned" if unassigned_ids else "silent",
            audio_settings=audio_settings,
            total_samples=total_samples,
            unassigned_clip_ids=unassigned_ids,
        )

    staged.sort(key=lambda item: (item[0], item[1]))
    clips = [item[2] for item in staged]

    overlaps: List[Dict[str, Any]] = []
    for i in range(len(clips)):
        for j in range(i + 1, len(clips)):
            a, b = clips[i], clips[j]
            if b.start < a.end - 1e-6:
                overlap_end = min(a.end, b.end)
                overlaps.append(
                    {
                        "first_clip_id": a.id,
                        "second_clip_id": b.id,
                        "overlap_start": round(b.start, 6),
                        "overlap_end": round(overlap_end, 6),
                        "overlap_seconds": round(overlap_end - b.start, 6),
                    }
                )
            else:
                break

    return {
        "enabled": True,
        "mode": "narration",
        "audio_settings": audio_settings,
        "clips": clips,
        "unassigned_clip_ids": unassigned_ids,
        "overlaps": overlaps,
        "mixing": _build_mixing_summary(clips),
        "total_samples": total_samples,
    }


def build_narration_filter_complex(
    clips: Sequence[NarrationClipSpec],
    *,
    sample_rate: int,
    total_samples: int,
    channel_layout: str = DEFAULT_AUDIO_CHANNEL_LAYOUT,
    input_start_index: int = 1,
) -> str:
    """Build a deterministic, clipping-safe FFmpeg filter_complex graph for narration.

    Mixing gain policy (``concurrency_headroom_scaling``):
    - Let ``N = len(clips)`` and ``M = compute_max_concurrent_clips(clips)``.
    - Single clip (``N == 1``): direct path without ``amix`` (exact unity gain ``1.0``).
    - Multiple clips (``N >= 2``): ``amix=inputs=N:duration=first:dropout_transition=0``
      (which applies default ``1/N`` normalization across FFmpeg 4.3+ through FFmpeg 7+),
      followed by static compensation gain ``G = N / M`` so the effective per-clip gain
      is ``1 / M``:
        * Sequential clips (``M == 1``): ``G = N`` -> unity gain ``1.0`` per clip.
        * Overlapping clips (``M >= 2``): ``G = N / M`` -> worst-case sum of ``M``
          full-scale simultaneous inputs is bounded at ``1.0`` (zero digital clipping).
          When ``M == N`` (``G == 1.0``), the ``volume`` filter is omitted.
    """
    if not clips:
        raise ValueError("clips must be non-empty when building narration filter_complex.")
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or sample_rate <= 0:
        raise ValueError(f"sample_rate must be a positive integer (got {sample_rate!r}).")
    if isinstance(total_samples, bool) or not isinstance(total_samples, int) or total_samples <= 0:
        raise ValueError(f"total_samples must be a positive integer (got {total_samples!r}).")

    chains: List[str] = []
    if len(clips) == 1:
        clip = clips[0]
        delay_part = f",adelay={clip.start_samples}S:all=1" if clip.start_samples > 0 else ""
        return (
            f"[{input_start_index}:a]aresample={sample_rate},"
            f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts={channel_layout}"
            f"{delay_part},"
            f"apad=whole_len={total_samples},"
            f"atrim=start_sample=0:end_sample={total_samples},"
            f"asetpts=PTS-STARTPTS[aout]"
        )

    labels: List[str] = []
    for idx, clip in enumerate(clips):
        input_idx = input_start_index + idx  # default 1 because input 0 is the image sequence
        label = f"narr{idx}"
        labels.append(f"[{label}]")
        delay_part = f",adelay={clip.start_samples}S:all=1" if clip.start_samples > 0 else ""
        chains.append(
            f"[{input_idx}:a]aresample={sample_rate},"
            f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts={channel_layout}"
            f"{delay_part},"
            f"apad=whole_len={total_samples},"
            f"atrim=start_sample=0:end_sample={total_samples},"
            f"asetpts=PTS-STARTPTS[{label}]"
        )

    count = len(clips)
    max_concurrent = max(1, compute_max_concurrent_clips(clips))
    if max_concurrent == 1:
        gain_part = f",volume={count}"
    elif max_concurrent < count:
        gain_part = f",volume={count / float(max_concurrent):.6f}"
    else:
        gain_part = ""

    mix_chain = (
        "".join(labels)
        + f"amix=inputs={count}:duration=first:dropout_transition=0"
        + gain_part
        + f",atrim=start_sample=0:end_sample={total_samples},"
        + "asetpts=PTS-STARTPTS[aout]"
    )
    chains.append(mix_chain)
    return ";".join(chains)
