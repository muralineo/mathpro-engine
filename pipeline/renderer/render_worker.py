"""Single-worker deterministic frame rendering execution."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable, List, Optional

from pipeline.renderer.browser import BrowserSession
from pipeline.renderer.frame_scheduler import frame_filename
from pipeline.renderer.models import WorkerResult, WorkerTask
from pipeline.validators import frame_index_to_time


def _create_worker_logger(log_path: Path, worker_id: int) -> tuple[logging.Logger, logging.FileHandler]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"mathpro.renderer.worker.{worker_id}.{id(log_path)}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    return logger, handler


def run_render_worker(
    task: WorkerTask,
    *,
    session_factory: Optional[Callable[[WorkerTask], BrowserSession]] = None,
) -> WorkerResult:
    """Render a contiguous half-open frame range using a single browser session.

    Guarantees that the browser instance is closed in a finally block even if
    startup, navigation, readiness, rendering, or screenshot capture fails.
    """
    started = time.monotonic()
    frames_dir = Path(task.frames_dir)
    logs_dir = Path(task.logs_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    log_path = logs_dir / f"worker_{task.worker_id}.log"
    logger, handler = _create_worker_logger(log_path, task.worker_id)

    rendered_count = 0
    failed_indices: List[int] = []
    console_errors: List[str] = []
    fatal_console_errors: List[str] = []
    console_diagnostics: List[dict] = []
    error_message: Optional[str] = None
    session: Optional[BrowserSession] = None

    try:
        logger.info(
            "Worker %d starting range [%d, %d) (%d frames) @ %dx%d %dfps (%s, sandbox=%s)",
            task.worker_id,
            task.frame_range.start_index,
            task.frame_range.end_index,
            task.frame_range.count,
            task.width,
            task.height,
            task.fps,
            task.capture_format,
            "disabled" if task.no_sandbox else "enabled",
        )

        if session_factory is not None:
            session = session_factory(task)
        else:
            session = BrowserSession(
                width=task.width,
                height=task.height,
                timeout_seconds=task.timeout_seconds,
                chrome_binary=task.chrome_binary,
                no_sandbox=task.no_sandbox,
            )

        session.start()
        logger.info("Worker %d navigating once to %s", task.worker_id, task.url)
        session.navigate(task.url)
        session.wait_for_ready(task.timeout_seconds)
        logger.info("Worker %d scene ready; beginning frame capture", task.worker_id)

        total_assigned = task.frame_range.count
        progress_step = max(1, total_assigned // 10)

        for offset, frame_index in enumerate(
            range(task.frame_range.start_index, task.frame_range.end_index), start=1
        ):
            timestamp = frame_index_to_time(frame_index, task.fps)
            out_path = frames_dir / frame_filename(frame_index, task.capture_format)
            try:
                session.render_frame(timestamp)
                payload = session.capture_viewport(task.capture_format, task.quality)
                if not payload:
                    raise RuntimeError("Captured frame payload is empty.")
                out_path.write_bytes(payload)
                rendered_count += 1
            except Exception as exc:
                failed_indices.append(frame_index)
                error_message = (
                    f"Worker {task.worker_id} failed on frame {frame_index} "
                    f"(t={timestamp:.6f}s): {exc}"
                )
                logger.error("%s", error_message)
                break

            if offset == 1 or offset == total_assigned or offset % progress_step == 0:
                logger.info(
                    "Worker %d progress: %d/%d (frame %d, t=%.3fs)",
                    task.worker_id,
                    offset,
                    total_assigned,
                    frame_index,
                    timestamp,
                )

    except Exception as exc:
        error_message = f"Worker {task.worker_id} failed: {exc}"
        logger.error("%s", error_message)
    finally:
        if session is not None:
            try:
                diagnostics = session.collect_console_diagnostics()
                console_diagnostics = [d.to_dict() for d in diagnostics]
                console_errors = [d.message for d in diagnostics]
                fatal_console_errors = [d.message for d in diagnostics if d.fatal]

                for diag in diagnostics:
                    tag = "FATAL" if diag.fatal else "NON-FATAL"
                    log_fn = logger.error if diag.fatal else logger.warning
                    log_fn(
                        "Worker %d console [%s|%s] %s — %s",
                        task.worker_id,
                        tag,
                        diag.category,
                        diag.message,
                        diag.reason,
                    )

                if error_message is None and fatal_console_errors:
                    preview = " | ".join(fatal_console_errors[:3])
                    error_message = (
                        f"Worker {task.worker_id} encountered "
                        f"{len(fatal_console_errors)} fatal browser console error(s): {preview}"
                    )
                    logger.error("%s", error_message)
            except Exception as diag_exc:
                logger.warning(
                    "Worker %d failed collecting console diagnostics: %s",
                    task.worker_id,
                    diag_exc,
                )
            finally:
                session.close()
                logger.info("Worker %d browser session closed", task.worker_id)

        elapsed = round(time.monotonic() - started, 4)
        status = (
            "succeeded"
            if error_message is None and not failed_indices and not fatal_console_errors
            else "failed"
        )
        logger.info(
            "Worker %d finished with status=%s rendered=%d failed=%s fatal_console=%d elapsed=%.3fs",
            task.worker_id,
            status,
            rendered_count,
            failed_indices,
            len(fatal_console_errors),
            elapsed,
        )
        logger.removeHandler(handler)
        handler.close()

    return WorkerResult(
        worker_id=task.worker_id,
        start_index=task.frame_range.start_index,
        end_index=task.frame_range.end_index,
        status=status,
        rendered_count=rendered_count,
        failed_frame_indices=failed_indices,
        elapsed_seconds=elapsed,
        console_errors=console_errors,
        fatal_console_errors=fatal_console_errors,
        console_diagnostics=console_diagnostics,
        error=error_message,
        log_path=str(log_path),
    )
