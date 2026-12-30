"""Mathpro Animation Engine V1 — Stage 4.1 frame rendering package."""

from pipeline.renderer.browser import (
    BrowserError,
    BrowserNavigationError,
    BrowserSession,
    BrowserStartupError,
    FrameCaptureError,
    FrameRenderError,
    SceneReadinessError,
    build_chrome_options,
    classify_console_message,
)
from pipeline.renderer.frame_renderer import (
    RenderConfigError,
    RenderError,
    get_git_commit_sha,
    invalidate_stale_manifest_for_config,
    render_lesson,
    resolve_player_html,
    validate_render_parameters,
    write_manifest_atomic,
)
from pipeline.renderer.frame_scheduler import (
    build_frame_schedule,
    frame_filename,
    normalize_capture_format,
    partition_frame_ranges,
    validate_frame_ranges,
)
from pipeline.renderer.frame_validator import validate_rendered_frames
from pipeline.renderer.models import (
    ConsoleDiagnostic,
    FrameRange,
    FrameSchedule,
    FrameValidationResult,
    RenderManifest,
    RenderSettings,
    WorkerResult,
    WorkerTask,
)
from pipeline.renderer.render_worker import run_render_worker
from pipeline.renderer.server import LocalAssetServer

__all__ = [
    "BrowserError",
    "BrowserNavigationError",
    "BrowserSession",
    "BrowserStartupError",
    "ConsoleDiagnostic",
    "FrameCaptureError",
    "FrameRange",
    "FrameRenderError",
    "FrameSchedule",
    "FrameValidationResult",
    "LocalAssetServer",
    "RenderConfigError",
    "RenderError",
    "RenderManifest",
    "RenderSettings",
    "SceneReadinessError",
    "WorkerResult",
    "WorkerTask",
    "build_chrome_options",
    "build_frame_schedule",
    "classify_console_message",
    "frame_filename",
    "get_git_commit_sha",
    "invalidate_stale_manifest_for_config",
    "normalize_capture_format",
    "partition_frame_ranges",
    "render_lesson",
    "resolve_player_html",
    "run_render_worker",
    "validate_frame_ranges",
    "validate_render_parameters",
    "validate_rendered_frames",
    "write_manifest_atomic",
]
