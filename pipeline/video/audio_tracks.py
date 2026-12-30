"""Stage 4.3.2 background music (BGM) and sound effects (SFX) planning and mixing.

Implements a deterministic 3-bus hierarchical mix:
  - Narration bus: reuses Stage 4.3.1 build_narration_filter_complex() verbatim
    (concurrency_headroom_scaling).
  - BGM bus: independent track volume, looping/trimming, fade-in/out, and
    concurrency-bounded headroom scaling when multiple BGM tracks overlap.
  - SFX bus: independent clip volume, timeline trimming, fade-in/out, and
    concurrency-bounded headroom scaling when multiple SFX overlap.
  - Master bus: when a single bus is active, routes directly to [aout] (preserving
    Stage 4.3.1 narration output bit-for-bit). When 2+ buses are active, sums the
    active buses at unity 1.0x and applies a transparent lookahead peak limiter
    (alimiter limit=0.95, attack=5ms, release=50ms, auto-level disabled) so
    configured narration/BGM/SFX levels are preserved while preventing digital clipping.

Compatible with FFmpeg 4.3+ through FFmpeg 7+.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pipeline.validators import resolve_lesson_path
from pipeline.video.ffprobe import (
    FFprobeExecutionError,
    VideoAssemblyError,
    probe_audio_file,
)
from pipeline.video.audio_quality import (
    build_ducking_volume_expression,
    merge_narration_intervals,
)
from pipeline.video.models import (
    AudioDuckingSettings,
    BgmTrackSpec,
    NarrationClipSpec,
    SfxClipSpec,
)
from pipeline.video.narration import (
    DEFAULT_AUDIO_CHANNEL_LAYOUT,
    MIXING_GAIN_POLICY,
    build_narration_filter_complex,
)

DEFAULT_BGM_VOLUME_DB = -20.0
DEFAULT_SFX_VOLUME_DB = -6.0
DEFAULT_BGM_ID = "bgm"

MASTER_MIX_SINGLE_BUS_POLICY = "direct_single_bus"
MASTER_MIX_MULTI_BUS_POLICY = "unity_bus_sum_with_peak_limiter"
MASTER_LIMITER_LIMIT = 0.95
MASTER_LIMITER_ATTACK_MS = 5.0
MASTER_LIMITER_RELEASE_MS = 50.0

_EPSILON = 1e-6


class BgmSfxError(VideoAssemblyError):
    """Raised when BGM or SFX configuration, files, or timing constraints are invalid."""


def _compute_max_concurrent_windows(windows: Sequence[Tuple[float, float]]) -> int:
    if not windows:
        return 0
    if len(windows) == 1:
        return 1
    events: List[Tuple[float, int]] = []
    for start, end in windows:
        events.append((float(start), 1))
        events.append((float(end) - _EPSILON, -1))
    events.sort(key=lambda item: (item[0], item[1]))
    active = 0
    max_active = 0
    for _t, delta in events:
        active += delta
        if active > max_active:
            max_active = active
    return max(1, max_active)


def _detect_overlaps(items: Sequence[Any]) -> List[Dict[str, Any]]:
    overlaps: List[Dict[str, Any]] = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            if b.start < a.effective_end - _EPSILON:
                ov_end = min(a.effective_end, b.effective_end)
                overlaps.append(
                    {
                        "first_id": a.id,
                        "second_id": b.id,
                        "overlap_start": round(b.start, 6),
                        "overlap_end": round(ov_end, 6),
                        "overlap_seconds": round(ov_end - b.start, 6),
                    }
                )
            else:
                break
    return overlaps


def _build_bus_mixing_summary(items: Sequence[Any]) -> Dict[str, Any]:
    count = len(items)
    max_concurrent = _compute_max_concurrent_windows(
        [(item.start, item.effective_end) for item in items]
    )
    if count <= 1 or max_concurrent <= 0:
        return {
            "policy": MIXING_GAIN_POLICY,
            "input_count": count,
            "max_concurrent_items": max_concurrent,
            "amix_compensation_gain": 1.0,
            "effective_per_item_gain": 1.0,
        }
    return {
        "policy": MIXING_GAIN_POLICY,
        "input_count": count,
        "max_concurrent_items": max_concurrent,
        "amix_compensation_gain": round(count / float(max_concurrent), 6),
        "effective_per_item_gain": round(1.0 / float(max_concurrent), 6),
    }


def _resolve_volume(entry: Dict[str, Any], *, default_db: float, label: str) -> Tuple[float, Optional[float]]:
    has_lin = "volume" in entry and entry.get("volume") is not None
    has_db = "volumeDb" in entry and entry.get("volumeDb") is not None
    if has_lin and has_db:
        raise BgmSfxError(f"{label} specifies both 'volume' and 'volumeDb'; use only one.")

    if has_lin:
        raw = entry["volume"]
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise BgmSfxError(f"{label} has invalid 'volume' (expected number in [0, 1], got {raw!r}).")
        vol = float(raw)
        if not math.isfinite(vol) or vol < 0.0 or vol > 1.0:
            raise BgmSfxError(f"{label} 'volume' must be between 0.0 and 1.0 (got {raw!r}).")
        vol_db = round(20.0 * math.log10(vol), 4) if vol > 0.0 else None
        return vol, vol_db

    raw_db = entry["volumeDb"] if has_db else default_db
    if isinstance(raw_db, bool) or not isinstance(raw_db, (int, float)):
        raise BgmSfxError(f"{label} has invalid 'volumeDb' (expected number <= 0, got {raw_db!r}).")
    db_val = float(raw_db)
    if not math.isfinite(db_val) or db_val > 0.0:
        raise BgmSfxError(f"{label} 'volumeDb' must be <= 0.0 dB to prevent boosting past unity (got {raw_db!r}).")
    vol = 10.0 ** (db_val / 20.0)
    return vol, db_val


def _validate_non_negative_float(name: str, value: Any, default: float, label: str) -> float:
    raw = default if value is None else value
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise BgmSfxError(f"{label} has invalid '{name}' (expected number >= 0, got {raw!r}).")
    num = float(raw)
    if not math.isfinite(num) or num < 0.0:
        raise BgmSfxError(f"{label} '{name}' must be >= 0 (got {raw!r}).")
    return num


def _validate_time_window(
    entry: Dict[str, Any],
    *,
    expected_duration: float,
    label: str,
) -> Tuple[float, Optional[float]]:
    start = _validate_non_negative_float("start", entry.get("start"), 0.0, label)
    if start >= float(expected_duration) - 1e-9:
        raise BgmSfxError(
            f"{label} starts at {start:.3f}s, at or past video duration ({expected_duration:.3f}s)."
        )

    end_raw = entry.get("end")
    configured_end: Optional[float] = None
    if end_raw is not None:
        if isinstance(end_raw, bool) or not isinstance(end_raw, (int, float)):
            raise BgmSfxError(f"{label} has invalid 'end' (expected positive number, got {end_raw!r}).")
        configured_end = float(end_raw)
        if not math.isfinite(configured_end) or configured_end <= 0.0:
            raise BgmSfxError(f"{label} 'end' must be > 0 (got {end_raw!r}).")
        if configured_end <= start + _EPSILON:
            raise BgmSfxError(
                f"{label} 'end' ({configured_end:.3f}s) must be greater than 'start' ({start:.3f}s)."
            )
        if configured_end > float(expected_duration) + _EPSILON:
            raise BgmSfxError(
                f"{label} 'end' ({configured_end:.3f}s) exceeds video duration ({expected_duration:.3f}s)."
            )
    return start, configured_end


def _resolve_and_probe_audio(
    rel_path: Any,
    lesson_dir: Path,
    *,
    ffprobe_binary: Optional[str],
    label: str,
) -> Tuple[Path, Any]:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise BgmSfxError(f"{label} must specify a non-empty 'file' path.")
    resolved_path, traversal_error = resolve_lesson_path(rel_path, lesson_dir)
    if resolved_path is None:
        raise BgmSfxError(f"Invalid path for {label}: {traversal_error}")
    if not resolved_path.is_file():
        raise BgmSfxError(
            f"Missing audio file for {label}: '{rel_path}' (resolved to '{resolved_path}')."
        )
    if resolved_path.stat().st_size <= 0:
        raise BgmSfxError(f"Empty audio file (0 bytes) for {label}: '{rel_path}'.")
    try:
        meta, _ = probe_audio_file(resolved_path, ffprobe_binary=ffprobe_binary)
    except FFprobeExecutionError as exc:
        raise BgmSfxError(f"Invalid or corrupt audio for {label} ('{rel_path}'): {exc}") from exc
    return resolved_path, meta


def _load_lesson_config(frame_manifest: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[Path]]:
    raw_cfg_path = frame_manifest.get("config_path")
    if not isinstance(raw_cfg_path, str) or not raw_cfg_path.strip():
        return None, None
    cfg_path = Path(raw_cfg_path)
    if not cfg_path.is_file():
        return None, None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BgmSfxError(f"Failed to parse lesson config '{cfg_path}': {exc}") from exc
    if not isinstance(data, dict):
        raise BgmSfxError(f"Lesson config root must be a JSON object: '{cfg_path}'.")
    return data, cfg_path.parent


def load_and_validate_bgm_and_sfx(
    frame_manifest: Dict[str, Any],
    *,
    expected_duration: float,
    sample_rate: int,
    ffprobe_binary: Optional[str] = None,
    include_bgm: bool = True,
    include_sfx: bool = True,
) -> Dict[str, Any]:
    """Load, probe, and validate optional BGM tracks and SFX clips from lesson config."""
    lesson_config, lesson_dir = _load_lesson_config(frame_manifest)
    empty_bgm = {
        "enabled": False,
        "tracks": [],
        "overlaps": [],
        "mixing": _build_bus_mixing_summary([]),
    }
    empty_sfx = {
        "enabled": False,
        "clips": [],
        "overlaps": [],
        "mixing": _build_bus_mixing_summary([]),
    }
    if lesson_config is None or lesson_dir is None:
        return {"bgm": empty_bgm, "sfx": empty_sfx}

    audio_cfg = lesson_config.get("audio")
    if audio_cfg is None:
        return {"bgm": empty_bgm, "sfx": empty_sfx}
    if not isinstance(audio_cfg, dict):
        raise BgmSfxError("Lesson config 'audio' section must be a JSON object.")

    # --- BGM ---
    bgm_tracks: List[BgmTrackSpec] = []
    if include_bgm:
        raw_bgm = audio_cfg.get("bgm")
        if raw_bgm is None:
            bgm_entries: List[Dict[str, Any]] = []
        elif isinstance(raw_bgm, dict):
            bgm_entries = [raw_bgm]
        elif isinstance(raw_bgm, list):
            bgm_entries = raw_bgm
        else:
            raise BgmSfxError("Lesson config 'audio.bgm' must be null, an object, or an array of objects.")

        seen_bgm_ids: set[str] = set()
        staged_bgm: List[Tuple[float, int, BgmTrackSpec]] = []
        for idx, entry in enumerate(bgm_entries):
            if not isinstance(entry, dict):
                raise BgmSfxError(f"audio.bgm[{idx}] must be a JSON object.")
            raw_id = entry.get("id")
            if raw_id is None:
                track_id = DEFAULT_BGM_ID if len(bgm_entries) == 1 else f"{DEFAULT_BGM_ID}_{idx + 1}"
            elif isinstance(raw_id, str) and raw_id.strip():
                track_id = raw_id.strip()
            else:
                raise BgmSfxError(f"audio.bgm[{idx}].id must be a non-empty string.")
            if track_id in seen_bgm_ids:
                raise BgmSfxError(f"Duplicate BGM track id '{track_id}'.")
            seen_bgm_ids.add(track_id)

            label = f"BGM track '{track_id}'"
            start, configured_end = _validate_time_window(entry, expected_duration=expected_duration, label=label)
            volume, volume_db = _resolve_volume(entry, default_db=DEFAULT_BGM_VOLUME_DB, label=label)
            fade_in = _validate_non_negative_float("fadeIn", entry.get("fadeIn"), 0.0, label)
            fade_out = _validate_non_negative_float("fadeOut", entry.get("fadeOut"), 0.0, label)

            loop_raw = entry.get("loop", True)
            if not isinstance(loop_raw, bool):
                raise BgmSfxError(f"{label} 'loop' must be a boolean (got {loop_raw!r}).")

            resolved_path, meta = _resolve_and_probe_audio(
                entry.get("file"), lesson_dir, ffprobe_binary=ffprobe_binary, label=label
            )
            actual_duration = float(meta.duration)
            window_end = configured_end if configured_end is not None else float(expected_duration)
            window_duration = window_end - start

            if loop_raw:
                active_duration = window_duration
                loops_applied = actual_duration < window_duration - _EPSILON
            else:
                active_duration = min(actual_duration, window_duration)
                loops_applied = False

            if fade_in + fade_out > active_duration + _EPSILON:
                raise BgmSfxError(
                    f"{label} fadeIn ({fade_in:.3f}s) + fadeOut ({fade_out:.3f}s) exceeds "
                    f"active duration ({active_duration:.3f}s)."
                )

            effective_end = start + active_duration
            start_samples = int(round(start * sample_rate))
            active_samples = max(1, int(round(active_duration * sample_rate)))

            staged_bgm.append(
                (
                    start,
                    idx,
                    BgmTrackSpec(
                        id=track_id,
                        file=str(entry["file"]),
                        resolved_path=resolved_path,
                        start=start,
                        configured_end=configured_end,
                        effective_end=effective_end,
                        start_samples=start_samples,
                        active_samples=active_samples,
                        actual_duration=actual_duration,
                        volume=volume,
                        volume_db=volume_db,
                        loop=loop_raw,
                        loops_applied=loops_applied,
                        fade_in=fade_in,
                        fade_out=fade_out,
                        source_codec=meta.codec_name,
                        source_sample_rate=meta.sample_rate,
                        source_channels=meta.channels,
                    ),
                )
            )
        staged_bgm.sort(key=lambda item: (item[0], item[1]))
        bgm_tracks = [item[2] for item in staged_bgm]

    # --- SFX ---
    sfx_clips: List[SfxClipSpec] = []
    if include_sfx:
        raw_sfx = audio_cfg.get("sfx", [])
        if raw_sfx is None:
            sfx_entries: List[Dict[str, Any]] = []
        elif isinstance(raw_sfx, list):
            sfx_entries = raw_sfx
        else:
            raise BgmSfxError("Lesson config 'audio.sfx' must be an array.")

        seen_sfx_ids: set[str] = set()
        staged_sfx: List[Tuple[float, int, SfxClipSpec]] = []
        for idx, entry in enumerate(sfx_entries):
            if not isinstance(entry, dict):
                raise BgmSfxError(f"audio.sfx[{idx}] must be a JSON object.")
            sfx_id = entry.get("id")
            if not isinstance(sfx_id, str) or not sfx_id.strip():
                raise BgmSfxError(f"audio.sfx[{idx}].id must be a non-empty string.")
            sfx_id = sfx_id.strip()
            if sfx_id in seen_sfx_ids:
                raise BgmSfxError(f"Duplicate SFX clip id '{sfx_id}'.")
            seen_sfx_ids.add(sfx_id)

            scene_id_raw = entry.get("sceneId")
            if scene_id_raw is not None and (not isinstance(scene_id_raw, str) or not scene_id_raw.strip()):
                raise BgmSfxError(f"SFX clip '{sfx_id}' has invalid 'sceneId'.")
            scene_id = scene_id_raw.strip() if isinstance(scene_id_raw, str) else None

            label = f"SFX clip '{sfx_id}'"
            start, configured_end = _validate_time_window(entry, expected_duration=expected_duration, label=label)
            volume, volume_db = _resolve_volume(entry, default_db=DEFAULT_SFX_VOLUME_DB, label=label)
            fade_in = _validate_non_negative_float("fadeIn", entry.get("fadeIn"), 0.0, label)
            fade_out = _validate_non_negative_float("fadeOut", entry.get("fadeOut"), 0.0, label)

            resolved_path, meta = _resolve_and_probe_audio(
                entry.get("file"), lesson_dir, ffprobe_binary=ffprobe_binary, label=label
            )
            actual_duration = float(meta.duration)
            window_end = configured_end if configured_end is not None else float(expected_duration)
            window_duration = window_end - start
            active_duration = min(actual_duration, window_duration)
            trimmed = actual_duration > window_duration + _EPSILON

            if fade_in + fade_out > active_duration + _EPSILON:
                raise BgmSfxError(
                    f"{label} fadeIn ({fade_in:.3f}s) + fadeOut ({fade_out:.3f}s) exceeds "
                    f"active duration ({active_duration:.3f}s)."
                )

            effective_end = start + active_duration
            start_samples = int(round(start * sample_rate))
            active_samples = max(1, int(round(active_duration * sample_rate)))

            staged_sfx.append(
                (
                    start,
                    idx,
                    SfxClipSpec(
                        id=sfx_id,
                        scene_id=scene_id,
                        file=str(entry["file"]),
                        resolved_path=resolved_path,
                        start=start,
                        configured_end=configured_end,
                        effective_end=effective_end,
                        start_samples=start_samples,
                        active_samples=active_samples,
                        actual_duration=actual_duration,
                        trimmed_to_timeline=trimmed,
                        volume=volume,
                        volume_db=volume_db,
                        fade_in=fade_in,
                        fade_out=fade_out,
                        source_codec=meta.codec_name,
                        source_sample_rate=meta.sample_rate,
                        source_channels=meta.channels,
                    ),
                )
            )
        staged_sfx.sort(key=lambda item: (item[0], item[1]))
        sfx_clips = [item[2] for item in staged_sfx]

    return {
        "bgm": {
            "enabled": bool(bgm_tracks),
            "tracks": bgm_tracks,
            "overlaps": _detect_overlaps(bgm_tracks),
            "mixing": _build_bus_mixing_summary(bgm_tracks),
        },
        "sfx": {
            "enabled": bool(sfx_clips),
            "clips": sfx_clips,
            "overlaps": _detect_overlaps(sfx_clips),
            "mixing": _build_bus_mixing_summary(sfx_clips),
        },
    }


def _build_track_bus_chain(
    items: Sequence[Any],
    *,
    input_start_index: int,
    sample_rate: int,
    total_samples: int,
    channel_layout: str,
    prefix: str,
    output_label: str,
) -> str:
    """Build a deterministic sub-bus filter chain for BGM tracks or SFX clips."""
    chains: List[str] = []
    labels: List[str] = []
    single = len(items) == 1

    for offset, item in enumerate(items):
        input_idx = input_start_index + offset
        label = output_label if single else f"{prefix}{offset}"
        labels.append(f"[{label}]")

        filters = [
            f"aresample={sample_rate}",
            f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts={channel_layout}",
            f"atrim=start_sample=0:end_sample={item.active_samples}",
            "asetpts=PTS-STARTPTS",
            f"volume={item.volume:.6f}" if item.volume > 0.0 else "volume=0",
        ]
        fade_in_samples = int(round(item.fade_in * sample_rate))
        if fade_in_samples > 0:
            fi = min(fade_in_samples, item.active_samples)
            filters.append(f"afade=t=in:ss=0:ns={fi}")

        fade_out_samples = int(round(item.fade_out * sample_rate))
        if fade_out_samples > 0:
            fo = min(fade_out_samples, item.active_samples)
            fo_start = max(0, item.active_samples - fo)
            filters.append(f"afade=t=out:ss={fo_start}:ns={fo}")

        if item.start_samples > 0:
            filters.append(f"adelay={item.start_samples}S:all=1")

        filters.extend(
            [
                f"apad=whole_len={total_samples}",
                f"atrim=start_sample=0:end_sample={total_samples}",
                "asetpts=PTS-STARTPTS",
            ]
        )
        chains.append(f"[{input_idx}:a]" + ",".join(filters) + f"[{label}]")

    if single:
        return chains[0]

    count = len(items)
    max_concurrent = max(
        1,
        _compute_max_concurrent_windows([(item.start, item.effective_end) for item in items]),
    )
    if max_concurrent == 1:
        gain_part = f",volume={count}"
    elif max_concurrent < count:
        gain_part = f",volume={count / float(max_concurrent):.6f}"
    else:
        gain_part = ""

    chains.append(
        "".join(labels)
        + f"amix=inputs={count}:duration=first:dropout_transition=0"
        + gain_part
        + f",atrim=start_sample=0:end_sample={total_samples},asetpts=PTS-STARTPTS[{output_label}]"
    )
    return ";".join(chains)


def build_master_audio_filter_complex(
    *,
    narration_clips: Sequence[NarrationClipSpec] = (),
    bgm_tracks: Sequence[BgmTrackSpec] = (),
    sfx_clips: Sequence[SfxClipSpec] = (),
    sample_rate: int,
    total_samples: int,
    channel_layout: str = DEFAULT_AUDIO_CHANNEL_LAYOUT,
    ducking_settings: Optional[AudioDuckingSettings] = None,
    audio_input_offset: int = 1,
) -> Tuple[str, Dict[str, Any]]:
    """Build the 3-bus hierarchical FFmpeg filter_complex graph and return its mix metadata.

    Preserves Stage 4.3.1 narration output bit-for-bit when narration is the only active bus.
    Input ordering starts at ``audio_input_offset`` (default 1 after image sequence ``[0:v]``;
    Pass 1 audio-only loudnorm analysis uses ``0``): narration clips, then BGM tracks, then SFX.
    When ``ducking_settings`` is enabled with both narration and BGM present, deterministic
    piecewise-linear volume automation is applied solely to the BGM bus.
    """
    active_buses: List[str] = []
    if narration_clips:
        active_buses.append("narration")
    if bgm_tracks:
        active_buses.append("bgm")
    if sfx_clips:
        active_buses.append("sfx")

    if not active_buses:
        raise ValueError("At least one audio bus (narration, bgm, or sfx) must be non-empty.")

    ducking_active = bool(
        ducking_settings is not None
        and ducking_settings.enabled
        and bgm_tracks
        and narration_clips
        and float(ducking_settings.ducking_db) < 0.0
    )

    # Exact Stage 4.3.1 fast path: narration-only stays bit-for-bit identical.
    if active_buses == ["narration"]:
        graph = build_narration_filter_complex(
            narration_clips,
            sample_rate=sample_rate,
            total_samples=total_samples,
            channel_layout=channel_layout,
            input_start_index=audio_input_offset,
        )
        return graph, {
            "policy": MASTER_MIX_SINGLE_BUS_POLICY,
            "active_buses": active_buses,
            "bus_count": 1,
            "limiter_applied": False,
            "limiter": None,
            "total_samples": total_samples,
        }

    single_bus = len(active_buses) == 1
    chains: List[str] = []
    bus_labels: List[str] = []
    next_input_idx = int(audio_input_offset)

    if narration_clips:
        out_label = "aout" if single_bus else "narr_bus"
        narr_graph = build_narration_filter_complex(
            narration_clips,
            sample_rate=sample_rate,
            total_samples=total_samples,
            channel_layout=channel_layout,
            input_start_index=next_input_idx,
        )
        if out_label != "aout":
            assert narr_graph.endswith("[aout]")
            narr_graph = narr_graph[:-6] + f"[{out_label}]"
        chains.append(narr_graph)
        bus_labels.append(f"[{out_label}]")
        next_input_idx += len(narration_clips)

    if bgm_tracks:
        out_label = "aout" if single_bus else "bgm_bus"
        bgm_target = "bgm_raw" if ducking_active else out_label
        chains.append(
            _build_track_bus_chain(
                bgm_tracks,
                input_start_index=next_input_idx,
                sample_rate=sample_rate,
                total_samples=total_samples,
                channel_layout=channel_layout,
                prefix="bgm",
                output_label=bgm_target,
            )
        )
        if ducking_active and ducking_settings is not None:
            intervals = merge_narration_intervals(narration_clips)
            duck_expr = build_ducking_volume_expression(
                intervals,
                ducking_db=ducking_settings.ducking_db,
                attack=ducking_settings.attack,
                release=ducking_settings.release,
            )
            chains.append(
                f"[{bgm_target}]volume='{duck_expr}':eval=frame,"
                f"atrim=start_sample=0:end_sample={total_samples},"
                f"asetpts=PTS-STARTPTS[{out_label}]"
            )
        bus_labels.append(f"[{out_label}]")
        next_input_idx += len(bgm_tracks)

    if sfx_clips:
        out_label = "aout" if single_bus else "sfx_bus"
        chains.append(
            _build_track_bus_chain(
                sfx_clips,
                input_start_index=next_input_idx,
                sample_rate=sample_rate,
                total_samples=total_samples,
                channel_layout=channel_layout,
                prefix="sfx",
                output_label=out_label,
            )
        )
        bus_labels.append(f"[{out_label}]")

    if single_bus:
        return ";".join(chains), {
            "policy": MASTER_MIX_SINGLE_BUS_POLICY,
            "active_buses": active_buses,
            "bus_count": 1,
            "limiter_applied": False,
            "limiter": None,
            "total_samples": total_samples,
        }

    bus_count = len(bus_labels)
    chains.append(
        "".join(bus_labels)
        + f"amix=inputs={bus_count}:duration=first:dropout_transition=0,"
        + f"volume={bus_count},"
        + f"alimiter=limit={MASTER_LIMITER_LIMIT}:attack={MASTER_LIMITER_ATTACK_MS:g}:release={MASTER_LIMITER_RELEASE_MS:g}:level=false,"
        + f"atrim=start_sample=0:end_sample={total_samples},"
        + "asetpts=PTS-STARTPTS[aout]"
    )
    return ";".join(chains), {
        "policy": MASTER_MIX_MULTI_BUS_POLICY,
        "active_buses": active_buses,
        "bus_count": bus_count,
        "limiter_applied": True,
        "limiter": {
            "limit": MASTER_LIMITER_LIMIT,
            "attack_ms": MASTER_LIMITER_ATTACK_MS,
            "release_ms": MASTER_LIMITER_RELEASE_MS,
            "auto_level": False,
        },
        "total_samples": total_samples,
    }
