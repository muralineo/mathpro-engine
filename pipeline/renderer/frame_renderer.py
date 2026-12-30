"""Top-level orchestration for deterministic lesson frame rendering."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pipeline.config_loader import ENGINE_ROOT, load_and_validate_lesson
from pipeline.renderer.frame_scheduler import (
    build_frame_schedule,
    normalize_capture_format,
    partition_frame_ranges,
    validate_frame_ranges,
)
from pipeline.renderer.frame_validator import validate_rendered_frames
from pipeline.renderer.models import (
    RenderManifest,
    WorkerResult,
    WorkerTask,
)
from pipeline.renderer.render_worker import run_render_worker
from pipeline.renderer.server import LocalAssetServer
from pipeline.validators import resolve_lesson_path

_STALE_FRAME_PATTERN = re.compile(r"^frame_\d+\.[A-Za-z0-9]+$")


class RenderError(RuntimeError):
    """Base error for rendering pipeline orchestration."""


class RenderConfigError(RenderError):
    """Raised when lesson configuration or rendering parameters are invalid."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_manifest_atomic(manifest_path: Path, data: Dict[str, Any]) -> None:
    """Atomically write JSON manifest via same-directory temp file + fsync + os.replace."""
    path = Path(manifest_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
    payload = json.dumps(data, indent=2) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def get_git_commit_sha(repo_root: Path = ENGINE_ROOT) -> Optional[str]:
    """Return current HEAD commit SHA using safe list-argument subprocess invocation."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            sha = result.stdout.strip()
            if sha:
                return sha
    except OSError:
        pass
    return None


def resolve_player_html(lesson_dir: Path, player_html: str = "index.html") -> Path:
    """Resolve player HTML path strictly inside lesson_dir."""
    if not isinstance(player_html, str) or not player_html.strip():
        raise RenderConfigError("player_html must be a non-empty relative path.")
    resolved, err = resolve_lesson_path(player_html, lesson_dir)
    if resolved is None:
        raise RenderConfigError(f"Invalid player HTML path: {err}")
    if not resolved.is_file():
        raise RenderConfigError(
            f"Lesson player HTML file not found: '{player_html}' (resolved to '{resolved}')."
        )
    return resolved


def _require_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RenderConfigError(f"{name} must be a positive integer (got {value!r}).")
    return value


def _require_positive_float(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RenderConfigError(f"{name} must be a positive finite number (got {value!r}).")
    num = float(value)
    if not math.isfinite(num) or num <= 0:
        raise RenderConfigError(f"{name} must be a positive finite number (got {value!r}).")
    return num


def validate_render_parameters(
    *,
    fps: Any,
    width: Any,
    height: Any,
    workers: Any,
    timeout_seconds: Any,
    capture_format: str,
    quality: Any,
) -> tuple[int, int, int, int, float, str, int]:
    """Validate and normalize effective rendering parameters."""
    eff_fps = _require_positive_int("fps", fps)
    eff_width = _require_positive_int("width", width)
    eff_height = _require_positive_int("height", height)
    eff_workers = _require_positive_int("workers", workers)
    eff_timeout = _require_positive_float("timeout_seconds", timeout_seconds)
    try:
        norm_fmt = normalize_capture_format(capture_format)
    except ValueError as exc:
        raise RenderConfigError(str(exc)) from exc

    if isinstance(quality, bool) or not isinstance(quality, int) or not (1 <= quality <= 100):
        raise RenderConfigError(f"quality must be an integer between 1 and 100 (got {quality!r}).")

    return eff_fps, eff_width, eff_height, eff_workers, eff_timeout, norm_fmt, quality


def _clear_stale_frames(frames_dir: Path) -> None:
    if not frames_dir.is_dir():
        return
    for entry in frames_dir.iterdir():
        if entry.is_file() and _STALE_FRAME_PATTERN.match(entry.name):
            entry.unlink()


def _safe_lesson_output_dir(output_root: Path, lesson_id: str) -> Path:
    if not isinstance(lesson_id, str) or not lesson_id.strip():
        raise RenderConfigError("Lesson configuration is missing a valid 'id'.")
    if "/" in lesson_id or "\\" in lesson_id or lesson_id in (".", "..") or ".." in lesson_id:
        raise RenderConfigError(f"Unsafe lesson id for output directory: {lesson_id!r}")
    root_resolved = Path(output_root).resolve()
    candidate = (root_resolved / lesson_id).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise RenderConfigError(
            f"Resolved output directory '{candidate}' escapes output root '{root_resolved}'."
        ) from exc
    return candidate


def _execute_workers(
    tasks: List[WorkerTask],
    *,
    worker_runner: Optional[Callable[[WorkerTask], WorkerResult]] = None,
) -> List[WorkerResult]:
    results: Dict[int, WorkerResult] = {}

    if worker_runner is not None or len(tasks) == 1:
        runner = worker_runner or run_render_worker
        for task in tasks:
            try:
                results[task.worker_id] = runner(task)
            except Exception as exc:
                results[task.worker_id] = WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="failed",
                    rendered_count=0,
                    failed_frame_indices=[],
                    error=f"Worker {task.worker_id} crashed: {exc}",
                )
    else:
        with ProcessPoolExecutor(max_workers=len(tasks)) as executor:
            future_to_task = {
                executor.submit(run_render_worker, task): task for task in tasks
            }
            for future in as_completed(future_to_task):
                task = future_to_task[future]
                try:
                    results[task.worker_id] = future.result()
                except Exception as exc:
                    results[task.worker_id] = WorkerResult(
                        worker_id=task.worker_id,
                        start_index=task.frame_range.start_index,
                        end_index=task.frame_range.end_index,
                        status="failed",
                        rendered_count=0,
                        failed_frame_indices=[],
                        error=f"Worker {task.worker_id} crashed: {exc}",
                    )

    return [results[task.worker_id] for task in sorted(tasks, key=lambda t: t.worker_id)]


def _identify_existing_manifest_target(
    cfg_path: Path,
    output_root: Path,
) -> tuple[Optional[str], Optional[Path]]:
    """Safely locate an existing render_manifest.json for cfg_path before validation.

    Strategy:
    1. If cfg_path parses as a JSON object with a safe string 'id' whose output
       directory already contains render_manifest.json, return that target.
    2. Otherwise (e.g. malformed JSON or missing/invalid 'id'), scan only immediate
       subdirectories of output_root for an existing render_manifest.json whose
       recorded config_path matches cfg_path and whose lesson_id matches the
       directory name. Return the target only if there is a unique match.

    Never creates directories and never returns an unrelated lesson's manifest.
    """
    resolved_output = Path(output_root).resolve()
    resolved_cfg = Path(cfg_path).resolve()

    if resolved_cfg.is_file():
        try:
            raw_data = json.loads(resolved_cfg.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw_data = None
        if isinstance(raw_data, dict):
            raw_id = raw_data.get("id")
            if isinstance(raw_id, str) and raw_id.strip():
                try:
                    candidate_dir = _safe_lesson_output_dir(resolved_output, raw_id)
                except RenderConfigError:
                    candidate_dir = None
                if candidate_dir is not None:
                    candidate_manifest = candidate_dir / "render_manifest.json"
                    if candidate_manifest.is_file():
                        return raw_id, candidate_manifest

    if not resolved_output.is_dir():
        return None, None

    matches: List[tuple[str, Path]] = []
    for child in resolved_output.iterdir():
        if not child.is_dir():
            continue
        manifest_file = child / "render_manifest.json"
        if not manifest_file.is_file():
            continue
        try:
            existing = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(existing, dict):
            continue
        recorded_id = existing.get("lesson_id")
        recorded_cfg = existing.get("config_path")
        if not isinstance(recorded_id, str) or recorded_id != child.name:
            continue
        if not isinstance(recorded_cfg, str) or not recorded_cfg.strip():
            continue
        try:
            _safe_lesson_output_dir(resolved_output, recorded_id)
            if Path(recorded_cfg).resolve() == resolved_cfg:
                matches.append((recorded_id, manifest_file))
        except (OSError, ValueError, RenderConfigError):
            continue

    if len(matches) == 1:
        return matches[0]
    return None, None


def _invalidate_existing_manifest_on_config_error(
    *,
    lesson_id: str,
    manifest_path: Path,
    cfg_path: Path,
    player_html: str,
    error_message: str,
    started_at: str,
    start_mono: float,
    requested_workers: int,
    capture_format: str,
    quality: Any,
    fps: Any,
    width: Any,
    height: Any,
    commit_sha: Optional[str],
) -> None:
    """Atomically replace a stale existing manifest with status='failed' on config error.

    Existing diagnostic frames inside frames/ are intentionally preserved.
    """
    eff_fps = fps if isinstance(fps, int) and not isinstance(fps, bool) and fps > 0 else 0
    eff_w = width if isinstance(width, int) and not isinstance(width, bool) and width > 0 else 0
    eff_h = height if isinstance(height, int) and not isinstance(height, bool) and height > 0 else 0
    norm_fmt = capture_format
    try:
        norm_fmt = normalize_capture_format(capture_format)
    except ValueError:
        pass
    eff_quality = (
        quality
        if norm_fmt == "jpg" and isinstance(quality, int) and not isinstance(quality, bool)
        else None
    )
    manifest = RenderManifest(
        lesson_id=lesson_id,
        config_path=str(cfg_path),
        player_html=str(player_html),
        fps=eff_fps,
        duration=0.0,
        total_expected_frames=0,
        resolution={"width": eff_w, "height": eff_h},
        capture_format=norm_fmt,
        quality=eff_quality,
        worker_count=0,
        requested_workers=(
            requested_workers
            if isinstance(requested_workers, int) and not isinstance(requested_workers, bool) and requested_workers > 0
            else 0
        ),
        started_at=started_at,
        finished_at=_utc_now_iso(),
        elapsed_seconds=round(time.monotonic() - start_mono, 4),
        status="failed",
        rendered_frame_count=0,
        git_commit_sha=commit_sha,
        error=error_message,
    )
    write_manifest_atomic(manifest_path, manifest.to_dict())
    _write_render_log(manifest_path.parent / "logs", manifest)


def invalidate_stale_manifest_for_config(
    config_path: str | Path,
    *,
    output_dir: Optional[str | Path] = None,
    error_message: str,
    player_html: str = "index.html",
    requested_workers: Any = 0,
    capture_format: str = "jpg",
    quality: Any = None,
    fps: Any = None,
    width: Any = None,
    height: Any = None,
    started_at: Optional[str] = None,
    start_mono: Optional[float] = None,
    commit_sha: Optional[str] = None,
    _target: Optional[tuple[Optional[str], Optional[Path]]] = None,
) -> Optional[Path]:
    """Safely invalidate an existing manifest belonging to config_path, if uniquely matched.

    Returns the invalidated manifest path, or None if no safe existing manifest matches.
    Never creates a misleading manifest and never modifies unrelated lesson output.
    """
    cfg_path = Path(config_path).resolve()
    output_root = Path(output_dir).resolve() if output_dir is not None else (ENGINE_ROOT / "output")
    lesson_id, manifest_path = (
        _target if _target is not None else _identify_existing_manifest_target(cfg_path, output_root)
    )
    if lesson_id is None or manifest_path is None:
        return None

    _invalidate_existing_manifest_on_config_error(
        lesson_id=lesson_id,
        manifest_path=manifest_path,
        cfg_path=cfg_path,
        player_html=str(player_html),
        error_message=error_message,
        started_at=started_at or _utc_now_iso(),
        start_mono=time.monotonic() if start_mono is None else start_mono,
        requested_workers=requested_workers,
        capture_format=capture_format,
        quality=quality,
        fps=fps,
        width=width,
        height=height,
        commit_sha=commit_sha if commit_sha is not None else get_git_commit_sha(ENGINE_ROOT),
    )
    return manifest_path


def _write_render_log(logs_dir: Path, manifest: RenderManifest) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "render.log"
    lines = [
        f"Mathpro Stage 4.1 Render Summary ({manifest.lesson_id})",
        f"Status:    {manifest.status}",
        f"Config:    {manifest.config_path}",
        f"Player:    {manifest.player_html}",
        f"Schedule:  {manifest.total_expected_frames} frames ({manifest.duration:.3f}s @ {manifest.fps} fps)",
        f"Viewport:  {manifest.resolution['width']}x{manifest.resolution['height']} ({manifest.capture_format})",
        f"Workers:   {manifest.worker_count} (requested {manifest.requested_workers})",
        f"Rendered:  {manifest.rendered_frame_count}/{manifest.total_expected_frames} valid frames",
        f"Elapsed:   {manifest.elapsed_seconds:.3f}s",
        f"Commit:    {manifest.git_commit_sha or 'unknown'}",
    ]
    if manifest.error:
        lines.append(f"Error:     {manifest.error}")
    if manifest.failed_frame_indices:
        lines.append(f"Failed IDs: {manifest.failed_frame_indices[:50]}")
    for w in manifest.workers:
        lines.append(
            f"  Worker {w['worker_id']}: [{w['start_index']}, {w['end_index']}) "
            f"status={w['status']} rendered={w['rendered_count']} elapsed={w['elapsed_seconds']:.3f}s"
            + (f" error={w['error']}" if w.get("error") else "")
        )
    if manifest.console_diagnostics:
        fatal_count = sum(1 for d in manifest.console_diagnostics if d.get("fatal"))
        non_fatal_count = len(manifest.console_diagnostics) - fatal_count
        lines.append(
            f"Console diagnostics: {len(manifest.console_diagnostics)} total "
            f"({fatal_count} fatal, {non_fatal_count} non-fatal)"
        )
        for diag in manifest.console_diagnostics[:50]:
            tag = "FATAL" if diag.get("fatal") else "NON-FATAL"
            lines.append(
                f"  [worker {diag.get('worker_id', '?')}] [{tag}|{diag.get('category', 'unknown')}] "
                f"{diag.get('message', '')}"
            )
    if manifest.validation and manifest.validation.get("errors"):
        lines.append("Validation errors:")
        for err in manifest.validation["errors"][:50]:
            lines.append(f"  - {err}")
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def render_lesson(
    config_path: str | Path,
    *,
    output_dir: Optional[str | Path] = None,
    fps: Optional[int] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    workers: int = 2,
    timeout_seconds: float = 30.0,
    capture_format: str = "jpg",
    quality: int = 92,
    player_html: str = "index.html",
    chrome_binary: Optional[str] = None,
    no_sandbox: bool = False,
    worker_runner: Optional[Callable[[WorkerTask], WorkerResult]] = None,
    server_factory: Optional[Callable[[Path], Any]] = None,
) -> RenderManifest:
    """Validate and deterministically render a lesson config into an image sequence."""
    started_at = _utc_now_iso()
    start_mono = time.monotonic()
    commit_sha = get_git_commit_sha(ENGINE_ROOT)
    cfg_path = Path(config_path).resolve()
    output_root = Path(output_dir).resolve() if output_dir is not None else (ENGINE_ROOT / "output")

    # Safely identify any pre-existing manifest belonging to this config BEFORE validation
    # so an invalid re-render attempt never leaves a stale status='succeeded' manifest.
    stale_target = _identify_existing_manifest_target(cfg_path, output_root)

    def _fail_config(error_message: str, **meta: Any) -> None:
        invalidate_stale_manifest_for_config(
            cfg_path,
            output_dir=output_root,
            error_message=error_message,
            player_html=meta.get("player_html", str(player_html)),
            requested_workers=workers,
            capture_format=capture_format,
            quality=quality,
            fps=meta.get("fps", fps),
            width=meta.get("width", width),
            height=meta.get("height", height),
            started_at=started_at,
            start_mono=start_mono,
            commit_sha=commit_sha,
            _target=stale_target,
        )

    config, report = load_and_validate_lesson(cfg_path)
    if config is None or not report.is_valid:
        error_lines = [
            f"[{i.code}] {i.path}: {i.message}" if i.path else f"[{i.code}] {i.message}"
            for i in report.errors
        ]
        detail = "; ".join(error_lines) if error_lines else "Unknown validation failure."
        message = f"Lesson configuration is invalid: {detail}"
        _fail_config(message)
        raise RenderConfigError(message)

    video_cfg = config.get("video") or {}
    lesson_id = str(config["id"])
    duration = float(video_cfg.get("duration", 0))
    eff_fps_raw = video_cfg.get("fps", 30) if fps is None else fps
    eff_width_raw = video_cfg.get("width", 1920) if width is None else width
    eff_height_raw = video_cfg.get("height", 1080) if height is None else height

    try:
        (
            eff_fps,
            eff_width,
            eff_height,
            req_workers,
            eff_timeout,
            norm_fmt,
            eff_quality,
        ) = validate_render_parameters(
            fps=eff_fps_raw,
            width=eff_width_raw,
            height=eff_height_raw,
            workers=workers,
            timeout_seconds=timeout_seconds,
            capture_format=capture_format,
            quality=quality,
        )
        lesson_dir = cfg_path.parent
        player_path = resolve_player_html(lesson_dir, player_html)
        schedule = build_frame_schedule(duration, eff_fps)
        ranges = partition_frame_ranges(schedule.total_frames, req_workers)
        validate_frame_ranges(ranges, schedule.total_frames)
        lesson_output_dir = _safe_lesson_output_dir(output_root, lesson_id)
    except (RenderConfigError, ValueError) as exc:
        _fail_config(
            str(exc),
            fps=eff_fps_raw,
            width=eff_width_raw,
            height=eff_height_raw,
        )
        if isinstance(exc, RenderConfigError):
            raise
        raise RenderConfigError(str(exc)) from exc

    frames_dir = lesson_output_dir / "frames"
    logs_dir = lesson_output_dir / "logs"
    manifest_path = lesson_output_dir / "render_manifest.json"

    frames_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)
    _clear_stale_frames(frames_dir)

    manifest = RenderManifest(
        lesson_id=lesson_id,
        config_path=str(cfg_path),
        player_html=str(player_path),
        fps=eff_fps,
        duration=schedule.duration,
        total_expected_frames=schedule.total_frames,
        resolution={"width": eff_width, "height": eff_height},
        capture_format=norm_fmt,
        quality=eff_quality if norm_fmt == "jpg" else None,
        worker_count=len(ranges),
        requested_workers=req_workers,
        started_at=started_at,
        finished_at=None,
        elapsed_seconds=0.0,
        status="running",
        rendered_frame_count=0,
        git_commit_sha=commit_sha,
    )
    # Immediately invalidate any stale prior "succeeded" manifest on disk.
    write_manifest_atomic(manifest_path, manifest.to_dict())

    worker_results: List[WorkerResult] = []
    server = None
    top_level_error: Optional[str] = None

    try:
        server_root = ENGINE_ROOT if _is_within(player_path, ENGINE_ROOT) else lesson_dir
        server = (server_factory or LocalAssetServer)(server_root)
        server.start()
        url = server.url_for(player_path, query={"render": "1"})

        tasks = [
            WorkerTask(
                worker_id=frame_range.worker_id,
                url=url,
                frame_range=frame_range,
                fps=eff_fps,
                width=eff_width,
                height=eff_height,
                frames_dir=frames_dir,
                logs_dir=logs_dir,
                capture_format=norm_fmt,
                quality=eff_quality,
                timeout_seconds=eff_timeout,
                chrome_binary=chrome_binary,
                no_sandbox=bool(no_sandbox),
            )
            for frame_range in ranges
        ]
        worker_results = _execute_workers(tasks, worker_runner=worker_runner)
    except Exception as exc:
        top_level_error = str(exc)
    finally:
        if server is not None:
            server.stop()

    validation = validate_rendered_frames(
        frames_dir=frames_dir,
        total_frames=schedule.total_frames,
        expected_width=eff_width,
        expected_height=eff_height,
        capture_format=norm_fmt,
    )

    aggregated_diagnostics: List[Dict[str, Any]] = []
    for w in worker_results:
        for diag in w.console_diagnostics:
            entry = dict(diag)
            entry.setdefault("worker_id", w.worker_id)
            aggregated_diagnostics.append(entry)

    failed_worker_errors = [
        w.error or f"Worker {w.worker_id} failed."
        for w in worker_results
        if w.status != "succeeded"
    ]
    all_workers_ok = (
        len(worker_results) == len(ranges)
        and all(w.status == "succeeded" for w in worker_results)
    )

    failed_indices_set = set(validation.missing_indices)
    failed_indices_set.update(validation.corrupt_indices)
    failed_indices_set.update(validation.dimension_mismatch_indices)
    for w in worker_results:
        failed_indices_set.update(w.failed_frame_indices)

    succeeded = (top_level_error is None) and all_workers_ok and validation.valid
    error_parts: List[str] = []
    if top_level_error:
        error_parts.append(top_level_error)
    error_parts.extend(failed_worker_errors)
    if not validation.valid:
        error_parts.append(
            f"Frame validation failed ({validation.valid_frames}/{validation.expected_frames} valid)."
        )

    manifest.finished_at = _utc_now_iso()
    manifest.elapsed_seconds = round(time.monotonic() - start_mono, 4)
    manifest.status = "succeeded" if succeeded else "failed"
    manifest.rendered_frame_count = validation.valid_frames
    manifest.failed_frame_indices = sorted(failed_indices_set)
    manifest.validation = validation.to_dict()
    manifest.workers = [w.to_dict() for w in worker_results]
    manifest.console_diagnostics = aggregated_diagnostics
    manifest.error = " | ".join(error_parts) if error_parts else None

    write_manifest_atomic(manifest_path, manifest.to_dict())
    _write_render_log(logs_dir, manifest)
    return manifest


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False
