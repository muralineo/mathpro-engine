"""Data models for the Mathpro Stage 4.1 rendering pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class FrameRange:
    """Half-open range of frame indices [start_index, end_index) assigned to a worker."""

    worker_id: int
    start_index: int
    end_index: int

    @property
    def count(self) -> int:
        return max(0, self.end_index - self.start_index)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "worker_id": self.worker_id,
            "start_index": self.start_index,
            "end_index": self.end_index,
            "count": self.count,
        }


@dataclass(frozen=True)
class FrameSchedule:
    """Deterministic frame timing schedule matching Stage 1 conventions."""

    duration: float
    fps: int
    total_frames: int
    frame_interval: float
    last_frame_time: float

    def timestamp_for(self, frame_index: int) -> float:
        if isinstance(frame_index, bool) or not isinstance(frame_index, int):
            raise ValueError(f"frame_index must be an integer (got {frame_index!r})")
        if frame_index < 0 or frame_index >= self.total_frames:
            raise ValueError(
                f"frame_index {frame_index} out of bounds [0, {self.total_frames - 1}]"
            )
        return frame_index / float(self.fps)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RenderSettings:
    """Validated runtime configuration for a rendering job."""

    config_path: Path
    output_dir: Path
    fps: int
    width: int
    height: int
    workers: int
    timeout_seconds: float
    capture_format: str
    quality: int
    player_html: str


@dataclass(frozen=True)
class ConsoleDiagnostic:
    """Classified browser console or runtime diagnostic entry."""

    message: str
    source: str  # "console" | "window_error"
    level: str   # "SEVERE" | "WARNING" | "INFO" | etc.
    category: str
    fatal: bool
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WorkerTask:
    """Picklable work item passed to a rendering worker."""

    worker_id: int
    url: str
    frame_range: FrameRange
    fps: int
    width: int
    height: int
    frames_dir: Path
    logs_dir: Path
    capture_format: str
    quality: int
    timeout_seconds: float
    chrome_binary: Optional[str] = None
    no_sandbox: bool = False


@dataclass
class WorkerResult:
    """Outcome reported by a single rendering worker."""

    worker_id: int
    start_index: int
    end_index: int
    status: str  # "succeeded" | "failed"
    rendered_count: int = 0
    failed_frame_indices: List[int] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    console_errors: List[str] = field(default_factory=list)
    fatal_console_errors: List[str] = field(default_factory=list)
    console_diagnostics: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    log_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class FrameValidationResult:
    """Post-render integrity report for the output frame sequence."""

    valid: bool
    expected_frames: int
    found_frames: int
    valid_frames: int
    missing_indices: List[int] = field(default_factory=list)
    corrupt_indices: List[int] = field(default_factory=list)
    dimension_mismatch_indices: List[int] = field(default_factory=list)
    unexpected_files: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RenderManifest:
    """Atomic render manifest persisted to output/<lesson_id>/render_manifest.json."""

    lesson_id: str
    config_path: str
    player_html: str
    fps: int
    duration: float
    total_expected_frames: int
    resolution: Dict[str, int]
    capture_format: str
    quality: Optional[int]
    worker_count: int
    requested_workers: int
    started_at: str
    finished_at: Optional[str]
    elapsed_seconds: float
    status: str  # "running" | "succeeded" | "failed"
    rendered_frame_count: int
    failed_frame_indices: List[int] = field(default_factory=list)
    validation: Optional[Dict[str, Any]] = None
    workers: List[Dict[str, Any]] = field(default_factory=list)
    console_diagnostics: List[Dict[str, Any]] = field(default_factory=list)
    git_commit_sha: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
