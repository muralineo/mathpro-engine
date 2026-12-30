"""Deterministic frame scheduling and worker range partitioning."""

from __future__ import annotations

import math
from typing import List, Sequence

from pipeline.renderer.models import FrameRange, FrameSchedule
from pipeline.validators import compute_frame_schedule, frame_index_to_time

SUPPORTED_FORMATS = ("jpg", "png")


def normalize_capture_format(fmt: str) -> str:
    """Normalize capture format to 'jpg' or 'png'."""
    if not isinstance(fmt, str):
        raise ValueError(f"Capture format must be a string (got {fmt!r})")
    normalized = fmt.strip().lower().lstrip(".")
    if normalized == "jpeg":
        return "jpg"
    if normalized in SUPPORTED_FORMATS:
        return normalized
    raise ValueError(
        f"Unsupported capture format '{fmt}'. Supported formats: jpg, jpeg, png."
    )


def frame_filename(frame_index: int, fmt: str = "jpg") -> str:
    """Return deterministic zero-padded frame filename (e.g. frame_00000.jpg)."""
    if isinstance(frame_index, bool) or not isinstance(frame_index, int):
        raise ValueError(f"frame_index must be an integer (got {frame_index!r})")
    if frame_index < 0:
        raise ValueError(f"frame_index must be >= 0 (got {frame_index})")
    ext = normalize_capture_format(fmt)
    return f"frame_{frame_index:05d}.{ext}"


def build_frame_schedule(duration: float, fps: int) -> FrameSchedule:
    """Build a deterministic Stage 1-compatible frame schedule.

    For duration D and FPS F:
      - total_frames = round(D * F)
      - frame indices = 0 .. total_frames - 1
      - timestamp(n) = n / F
    """
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        raise ValueError(f"duration must be a positive finite number (got {duration!r})")
    dur = float(duration)
    if not math.isfinite(dur) or dur <= 0:
        raise ValueError(f"duration must be a positive finite number (got {duration!r})")

    if isinstance(fps, bool) or not isinstance(fps, int) or fps <= 0:
        raise ValueError(f"fps must be a positive integer (got {fps!r})")

    raw = compute_frame_schedule(dur, fps)
    total_frames = int(raw["total_frames"])
    if total_frames < 1:
        raise ValueError(
            f"Scheduled total_frames must be >= 1 (duration={dur}, fps={fps} produced {total_frames})"
        )

    last_index = total_frames - 1
    return FrameSchedule(
        duration=raw["duration"],
        fps=raw["fps"],
        total_frames=total_frames,
        frame_interval=raw["frame_interval"],
        last_frame_time=frame_index_to_time(last_index, fps),
    )


def partition_frame_ranges(total_frames: int, worker_count: int) -> List[FrameRange]:
    """Split [0, total_frames) into contiguous, non-overlapping worker ranges."""
    if isinstance(total_frames, bool) or not isinstance(total_frames, int) or total_frames < 1:
        raise ValueError(f"total_frames must be a positive integer (got {total_frames!r})")
    if isinstance(worker_count, bool) or not isinstance(worker_count, int) or worker_count < 1:
        raise ValueError(f"worker_count must be a positive integer (got {worker_count!r})")

    effective_workers = min(worker_count, total_frames)
    base, remainder = divmod(total_frames, effective_workers)

    ranges: List[FrameRange] = []
    cursor = 0
    for worker_id in range(effective_workers):
        chunk = base + (1 if worker_id < remainder else 0)
        ranges.append(
            FrameRange(
                worker_id=worker_id,
                start_index=cursor,
                end_index=cursor + chunk,
            )
        )
        cursor += chunk

    validate_frame_ranges(ranges, total_frames)
    return ranges


def validate_frame_ranges(ranges: Sequence[FrameRange], total_frames: int) -> None:
    """Validate that worker ranges cover [0, total_frames) with zero gaps or overlaps."""
    if isinstance(total_frames, bool) or not isinstance(total_frames, int) or total_frames < 1:
        raise ValueError(f"total_frames must be a positive integer (got {total_frames!r})")
    if not ranges:
        raise ValueError("Frame ranges must not be empty.")

    ordered = sorted(ranges, key=lambda r: (r.start_index, r.end_index))
    expected_start = 0

    for item in ordered:
        if item.start_index < 0 or item.end_index > total_frames:
            raise ValueError(
                f"FrameRange [{item.start_index}, {item.end_index}) is out of bounds [0, {total_frames})."
            )
        if item.start_index >= item.end_index:
            raise ValueError(
                f"FrameRange [{item.start_index}, {item.end_index}) must be non-empty."
            )
        if item.start_index < expected_start:
            raise ValueError(
                f"FrameRange [{item.start_index}, {item.end_index}) overlaps previous range ending at {expected_start}."
            )
        if item.start_index > expected_start:
            raise ValueError(
                f"Gap detected between frame {expected_start} and FrameRange start {item.start_index}."
            )
        expected_start = item.end_index

    if expected_start != total_frames:
        raise ValueError(
            f"Frame ranges end at {expected_start}, expected {total_frames}."
        )
