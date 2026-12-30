"""Post-render frame sequence validation using Pillow."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Set

from PIL import Image, UnidentifiedImageError

from pipeline.renderer.frame_scheduler import frame_filename, normalize_capture_format
from pipeline.renderer.models import FrameValidationResult

_FRAME_PATTERN = re.compile(r"^frame_(\d+)\.[A-Za-z0-9]+$")


def validate_rendered_frames(
    frames_dir: Path,
    total_frames: int,
    expected_width: int,
    expected_height: int,
    capture_format: str = "jpg",
) -> FrameValidationResult:
    """Validate frame completeness, decodability, dimensions, and exact index set.

    Note: Static educational scenes can legitimately produce identical consecutive
    frames, so image similarity / deduplication is intentionally NOT performed.
    """
    norm_fmt = normalize_capture_format(capture_format)
    frames_path = Path(frames_dir)
    missing_indices: List[int] = []
    corrupt_indices: List[int] = []
    dimension_mismatch_indices: List[int] = []
    unexpected_files: List[str] = []
    errors: List[str] = []

    if not frames_path.is_dir():
        msg = f"Frames directory does not exist: {frames_path}"
        return FrameValidationResult(
            valid=False,
            expected_frames=total_frames,
            found_frames=0,
            valid_frames=0,
            missing_indices=list(range(total_frames)),
            errors=[msg],
        )

    expected_names: Set[str] = {
        frame_filename(idx, norm_fmt) for idx in range(total_frames)
    }

    present_files = sorted(p for p in frames_path.iterdir() if p.is_file())
    found_expected = 0
    for file_path in present_files:
        if file_path.name in expected_names:
            found_expected += 1
        else:
            unexpected_files.append(file_path.name)
            match = _FRAME_PATTERN.match(file_path.name)
            if match:
                errors.append(
                    f"Unexpected frame file '{file_path.name}' (index {int(match.group(1))} not in [0, {total_frames - 1}] or wrong extension)."
                )
            else:
                errors.append(f"Unexpected file in frames directory: '{file_path.name}'.")

    valid_frames = 0
    for idx in range(total_frames):
        name = frame_filename(idx, norm_fmt)
        path = frames_path / name
        if not path.is_file():
            missing_indices.append(idx)
            errors.append(f"Missing frame {idx}: expected '{name}'.")
            continue

        try:
            size = path.stat().st_size
        except OSError as exc:
            corrupt_indices.append(idx)
            errors.append(f"Frame {idx} ('{name}') could not be stat'd: {exc}.")
            continue

        if size <= 0:
            corrupt_indices.append(idx)
            errors.append(f"Frame {idx} ('{name}') is empty (0 bytes).")
            continue

        try:
            with Image.open(path) as img:
                img.load()
                actual_width, actual_height = img.size
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            corrupt_indices.append(idx)
            errors.append(f"Frame {idx} ('{name}') failed to decode: {exc}.")
            continue

        if (actual_width, actual_height) != (expected_width, expected_height):
            dimension_mismatch_indices.append(idx)
            errors.append(
                f"Frame {idx} ('{name}') has dimensions {actual_width}x{actual_height}, "
                f"expected {expected_width}x{expected_height}."
            )
            continue

        valid_frames += 1

    is_valid = (
        not missing_indices
        and not corrupt_indices
        and not dimension_mismatch_indices
        and not unexpected_files
        and valid_frames == total_frames
    )

    return FrameValidationResult(
        valid=is_valid,
        expected_frames=total_frames,
        found_frames=found_expected,
        valid_frames=valid_frames,
        missing_indices=missing_indices,
        corrupt_indices=corrupt_indices,
        dimension_mismatch_indices=dimension_mismatch_indices,
        unexpected_files=unexpected_files,
        errors=errors,
    )
