"""Unit tests for Stage 4.1 deterministic frame rendering pipeline (no Chrome required)."""

from __future__ import annotations

import base64
import io
import json
import math
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

from PIL import Image

from pipeline.config_loader import ENGINE_ROOT
from pipeline.render import build_parser, main as render_cli_main
from pipeline.renderer.browser import (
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
    render_lesson,
    resolve_player_html,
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
from pipeline.renderer.models import FrameRange, WorkerResult, WorkerTask
from pipeline.renderer.render_worker import run_render_worker
from pipeline.renderer.server import LocalAssetServer


def _make_image_bytes(
    width: int = 64,
    height: int = 36,
    color: tuple[int, int, int] = (12, 34, 56),
    fmt: str = "JPEG",
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format=fmt)
    return buf.getvalue()


def _create_minimal_lesson(root: Path, *, lesson_id: str = "test-lesson", duration: float = 0.5, fps: int = 10) -> Path:
    lesson_dir = root / lesson_id
    lesson_dir.mkdir(parents=True, exist_ok=True)
    (lesson_dir / "scene.js").write_text("export function build() {}\n", encoding="utf-8", newline="\n")
    (lesson_dir / "index.html").write_text("<!doctype html><html><body></body></html>\n", encoding="utf-8", newline="\n")
    config = {
        "schemaVersion": "1.0",
        "id": lesson_id,
        "title": "Test Lesson",
        "subject": "mathematics",
        "video": {"width": 320, "height": 180, "fps": fps, "duration": duration},
        "sceneEntry": "scene.js",
        "scenes": [
            {
                "id": "s1",
                "title": "Scene 1",
                "start": 0.0,
                "duration": duration,
                "components": [],
                "animations": [],
            }
        ],
    }
    config_path = lesson_dir / "lesson.config.json"
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8", newline="\n")
    return config_path


class FakeDriver:
    """Minimal mock Selenium WebDriver supporting readiness, async render, CDP, and logs."""

    def __init__(
        self,
        *,
        readiness_sequence: Optional[List[Dict[str, Any]]] = None,
        render_responses: Optional[List[Dict[str, Any]]] = None,
        render_exc: Optional[Exception] = None,
        navigate_url_override: Optional[str] = None,
        navigate_exc: Optional[Exception] = None,
        capture_bytes: Optional[bytes] = None,
        capture_empty: bool = False,
        console_logs: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        self.readiness_sequence = list(
            readiness_sequence
            if readiness_sequence is not None
            else [
                {
                    "readyState": "complete",
                    "sceneReady": True,
                    "hasRenderAtTime": True,
                    "sceneError": None,
                    "sceneErrors": [],
                    "currentUrl": "http://127.0.0.1/index.html?render=1",
                }
            ]
        )
        self._readiness_calls = 0
        self.render_responses = list(render_responses or [])
        self.render_exc = render_exc
        self.navigate_url_override = navigate_url_override
        self.navigate_exc = navigate_exc
        self.capture_bytes = capture_bytes if capture_bytes is not None else _make_image_bytes()
        self.capture_empty = capture_empty
        self.console_logs = list(console_logs or [])

        self.current_url = ""
        self.navigated_urls: List[str] = []
        self.rendered_timestamps: List[float] = []
        self.cdp_commands: List[tuple[str, Dict[str, Any]]] = []
        self.quit_called = 0

    def set_script_timeout(self, timeout: float) -> None:
        pass

    def set_page_load_timeout(self, timeout: float) -> None:
        pass

    def get(self, url: str) -> None:
        self.navigated_urls.append(url)
        if self.navigate_exc is not None:
            raise self.navigate_exc
        self.current_url = self.navigate_url_override if self.navigate_url_override is not None else url

    def execute_script(self, script: str, *args):
        if "__SCENE_ERRORS__" in script and "readyState" not in script:
            return []
        if self._readiness_calls < len(self.readiness_sequence):
            result = self.readiness_sequence[self._readiness_calls]
            self._readiness_calls += 1
            return result
        return self.readiness_sequence[-1]

    def execute_async_script(self, script: str, *args):
        ts = float(args[0])
        self.rendered_timestamps.append(ts)
        if self.render_exc is not None:
            raise self.render_exc
        if self.render_responses:
            return self.render_responses.pop(0)
        return {"ok": True, "result": {"time": ts}}

    def execute_cdp_cmd(self, cmd: str, params: Dict[str, Any]):
        self.cdp_commands.append((cmd, params))
        if cmd == "Page.captureScreenshot":
            if self.capture_empty:
                return {"data": ""}
            return {"data": base64.b64encode(self.capture_bytes).decode("ascii")}
        return {}

    def get_log(self, log_type: str):
        return list(self.console_logs)

    def quit(self) -> None:
        self.quit_called += 1


class TestFrameScheduler(unittest.TestCase):
    def test_schedule_24fps(self) -> None:
        sched = build_frame_schedule(5.0, 24)
        self.assertEqual(sched.total_frames, 120)
        self.assertAlmostEqual(sched.timestamp_for(0), 0.0)
        self.assertAlmostEqual(sched.timestamp_for(119), 119.0 / 24.0)
        self.assertLess(sched.last_frame_time, sched.duration)
        with self.assertRaises(ValueError):
            sched.timestamp_for(120)

    def test_schedule_30fps(self) -> None:
        sched = build_frame_schedule(55.0, 30)
        self.assertEqual(sched.total_frames, 1650)
        self.assertAlmostEqual(sched.frame_interval, 1.0 / 30.0)
        self.assertAlmostEqual(sched.timestamp_for(0), 0.0)
        self.assertAlmostEqual(sched.timestamp_for(1649), 1649.0 / 30.0)
        self.assertLess(sched.last_frame_time, 55.0)

    def test_schedule_non_integer_product(self) -> None:
        sched = build_frame_schedule(1.33, 30)
        # round(1.33 * 30) = round(39.9) = 40
        self.assertEqual(sched.total_frames, 40)
        self.assertAlmostEqual(sched.timestamp_for(0), 0.0)
        self.assertAlmostEqual(sched.timestamp_for(39), 39.0 / 30.0)
        self.assertLess(sched.last_frame_time, 1.33)

        sched2 = build_frame_schedule(1.01, 24)
        # round(1.01 * 24) = round(24.24) = 24
        self.assertEqual(sched2.total_frames, 24)
        self.assertAlmostEqual(sched2.timestamp_for(23), 23.0 / 24.0)

    def test_schedule_rejects_invalid_inputs(self) -> None:
        for bad_dur, bad_fps in [
            (0, 30),
            (-1.5, 30),
            (float("nan"), 30),
            (float("inf"), 30),
            (True, 30),
            (5.0, 0),
            (5.0, -24),
            (5.0, 29.97),
            (5.0, True),
            (0.01, 1),  # round(0.01) == 0 frames
        ]:
            with self.assertRaises(ValueError):
                build_frame_schedule(bad_dur, bad_fps)

    def test_frame_filename_and_format_normalization(self) -> None:
        self.assertEqual(normalize_capture_format("JPG"), "jpg")
        self.assertEqual(normalize_capture_format("jpeg"), "jpg")
        self.assertEqual(normalize_capture_format(".png"), "png")
        self.assertEqual(frame_filename(0, "jpeg"), "frame_00000.jpg")
        self.assertEqual(frame_filename(42, "png"), "frame_00042.png")
        with self.assertRaises(ValueError):
            normalize_capture_format("bmp")
        with self.assertRaises(ValueError):
            frame_filename(-1, "jpg")

    def test_partition_frame_ranges_even_uneven_and_clamped(self) -> None:
        even = partition_frame_ranges(12, 3)
        self.assertEqual([(r.start_index, r.end_index) for r in even], [(0, 4), (4, 8), (8, 12)])

        uneven = partition_frame_ranges(10, 3)
        self.assertEqual([(r.start_index, r.end_index) for r in uneven], [(0, 4), (4, 7), (7, 10)])

        clamped = partition_frame_ranges(2, 5)
        self.assertEqual([(r.start_index, r.end_index) for r in clamped], [(0, 1), (1, 2)])

        single = partition_frame_ranges(7, 1)
        self.assertEqual([(r.start_index, r.end_index) for r in single], [(0, 7)])

    def test_validate_frame_ranges_detects_gaps_overlaps_and_bounds(self) -> None:
        with self.assertRaises(ValueError):
            validate_frame_ranges([], 10)
        with self.assertRaises(ValueError):
            validate_frame_ranges([FrameRange(0, 0, 4), FrameRange(1, 5, 10)], 10)
        with self.assertRaises(ValueError):
            validate_frame_ranges([FrameRange(0, 0, 6), FrameRange(1, 5, 10)], 10)
        with self.assertRaises(ValueError):
            validate_frame_ranges([FrameRange(0, 0, 9)], 10)
        with self.assertRaises(ValueError):
            validate_frame_ranges([FrameRange(0, 0, 11)], 10)
        with self.assertRaises(ValueError):
            validate_frame_ranges([FrameRange(0, 5, 5)], 10)


class TestBrowserSession(unittest.TestCase):
    def test_readiness_immediate_and_delayed(self) -> None:
        driver = FakeDriver(
            readiness_sequence=[
                {"readyState": "loading", "sceneReady": False, "hasRenderAtTime": False, "sceneError": None, "sceneErrors": []},
                {"readyState": "complete", "sceneReady": False, "hasRenderAtTime": True, "sceneError": None, "sceneErrors": []},
                {"readyState": "complete", "sceneReady": True, "hasRenderAtTime": True, "sceneError": None, "sceneErrors": []},
            ]
        )
        with BrowserSession(64, 36, timeout_seconds=5.0, poll_interval=0.01, driver_factory=lambda *_: driver) as session:
            session.navigate("http://127.0.0.1/index.html?render=1")
            state = session.wait_for_ready()
            self.assertTrue(state["sceneReady"])
            self.assertTrue(state["hasRenderAtTime"])
        self.assertEqual(driver.quit_called, 1)

    def test_readiness_timeout_and_cleanup(self) -> None:
        driver = FakeDriver(
            readiness_sequence=[
                {"readyState": "complete", "sceneReady": False, "hasRenderAtTime": False, "sceneError": None, "sceneErrors": []}
            ],
            console_logs=[{"level": "SEVERE", "message": "Module load error"}],
        )
        session = BrowserSession(64, 36, timeout_seconds=0.05, poll_interval=0.01, driver_factory=lambda *_: driver)
        with session:
            session.navigate("http://127.0.0.1/index.html?render=1")
            with self.assertRaises(SceneReadinessError) as ctx:
                session.wait_for_ready()
            self.assertIn("Timed out", str(ctx.exception))
            self.assertIn("Module load error", str(ctx.exception))
        self.assertEqual(driver.quit_called, 1)

    def test_readiness_fast_fails_on_scene_error(self) -> None:
        driver = FakeDriver(
            readiness_sequence=[
                {
                    "readyState": "complete",
                    "sceneReady": False,
                    "hasRenderAtTime": True,
                    "sceneError": "SyntaxError: bad lesson",
                    "sceneErrors": ["SyntaxError: bad lesson"],
                }
            ]
        )
        with BrowserSession(64, 36, timeout_seconds=5.0, poll_interval=0.01, driver_factory=lambda *_: driver) as session:
            session.navigate("http://127.0.0.1/index.html?render=1")
            with self.assertRaises(SceneReadinessError) as ctx:
                session.wait_for_ready()
            self.assertIn("SyntaxError: bad lesson", str(ctx.exception))
        self.assertEqual(driver.quit_called, 1)

    def test_navigation_render_and_capture_errors(self) -> None:
        nav_driver = FakeDriver(navigate_url_override="chrome-error://chromewebdata/")
        with BrowserSession(64, 36, driver_factory=lambda *_: nav_driver) as session:
            with self.assertRaises(BrowserNavigationError):
                session.navigate("http://127.0.0.1/missing.html")
        self.assertEqual(nav_driver.quit_called, 1)

        render_driver = FakeDriver(render_responses=[{"ok": False, "error": "boom"}])
        with BrowserSession(64, 36, driver_factory=lambda *_: render_driver) as session:
            with self.assertRaises(FrameRenderError) as ctx:
                session.render_frame(1.0)
            self.assertIn("boom", str(ctx.exception))
        self.assertEqual(render_driver.quit_called, 1)

        cap_driver = FakeDriver(capture_empty=True)
        with BrowserSession(64, 36, driver_factory=lambda *_: cap_driver) as session:
            with self.assertRaises(FrameCaptureError):
                session.capture_viewport("jpg", 92)
        self.assertEqual(cap_driver.quit_called, 1)

    def test_startup_failure_raises_browser_startup_error(self) -> None:
        def boom(*_args):
            raise RuntimeError("chromedriver missing")

        session = BrowserSession(64, 36, driver_factory=boom)
        with self.assertRaises(BrowserStartupError):
            session.start()

    def test_capture_viewport_formats_and_device_metrics(self) -> None:
        png_bytes = _make_image_bytes(64, 36, fmt="PNG")
        driver = FakeDriver(capture_bytes=png_bytes)
        with BrowserSession(64, 36, driver_factory=lambda *_: driver) as session:
            out_png = session.capture_viewport("png")
            out_jpg = session.capture_viewport("jpg", 88)
        self.assertEqual(out_png, png_bytes)
        self.assertEqual(out_jpg, png_bytes)
        self.assertEqual(driver.cdp_commands[0][0], "Emulation.setDeviceMetricsOverride")
        self.assertEqual(driver.cdp_commands[0][1]["deviceScaleFactor"], 1)
        self.assertEqual(driver.cdp_commands[1], ("Page.captureScreenshot", {"format": "png", "fromSurface": True}))
        self.assertEqual(driver.cdp_commands[2], ("Page.captureScreenshot", {"format": "jpeg", "fromSurface": True, "quality": 88}))


class TestRenderWorkerAndValidation(unittest.TestCase):
    def test_worker_single_navigation_and_full_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver = FakeDriver(capture_bytes=_make_image_bytes(64, 36, fmt="JPEG"))
            task = WorkerTask(
                worker_id=0,
                url="http://127.0.0.1/index.html?render=1",
                frame_range=FrameRange(0, 2, 5),
                fps=10,
                width=64,
                height=36,
                frames_dir=root / "frames",
                logs_dir=root / "logs",
                capture_format="jpg",
                quality=90,
                timeout_seconds=5.0,
            )
            result = run_render_worker(
                task,
                session_factory=lambda _t: BrowserSession(
                    64, 36, timeout_seconds=5.0, poll_interval=0.01, driver_factory=lambda *_: driver
                ),
            )
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(result.rendered_count, 3)
            self.assertEqual(driver.navigated_urls, [task.url])
            self.assertEqual(driver.rendered_timestamps, [0.2, 0.3, 0.4])
            self.assertEqual(driver.quit_called, 1)
            self.assertTrue((root / "frames" / "frame_00002.jpg").is_file())
            self.assertTrue((root / "frames" / "frame_00004.jpg").is_file())
            self.assertTrue((root / "logs" / "worker_0.log").is_file())

    def test_worker_failure_preserves_frames_and_closes_browser(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver = FakeDriver(
                capture_bytes=_make_image_bytes(64, 36, fmt="JPEG"),
                render_responses=[
                    {"ok": True, "result": {"time": 0.0}},
                    {"ok": False, "error": "WebGL context lost"},
                ],
            )
            task = WorkerTask(
                worker_id=1,
                url="http://127.0.0.1/index.html?render=1",
                frame_range=FrameRange(1, 0, 3),
                fps=10,
                width=64,
                height=36,
                frames_dir=root / "frames",
                logs_dir=root / "logs",
                capture_format="jpg",
                quality=90,
                timeout_seconds=5.0,
            )
            result = run_render_worker(
                task,
                session_factory=lambda _t: BrowserSession(
                    64, 36, timeout_seconds=5.0, poll_interval=0.01, driver_factory=lambda *_: driver
                ),
            )
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.rendered_count, 1)
            self.assertEqual(result.failed_frame_indices, [1])
            self.assertIn("WebGL context lost", result.error or "")
            self.assertEqual(driver.quit_called, 1)
            self.assertTrue((root / "frames" / "frame_00000.jpg").is_file())
            self.assertTrue((root / "logs" / "worker_1.log").is_file())

    def test_frame_validator_accepts_identical_consecutive_frames(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frames = Path(tmp) / "frames"
            frames.mkdir()
            identical = _make_image_bytes(64, 36, (10, 20, 30), fmt="JPEG")
            for idx in range(4):
                (frames / frame_filename(idx, "jpg")).write_bytes(identical)

            res = validate_rendered_frames(frames, 4, 64, 36, "jpg")
            self.assertTrue(res.valid)
            self.assertEqual(res.valid_frames, 4)
            self.assertEqual(res.errors, [])

    def test_frame_validator_reports_missing_corrupt_dimension_and_unexpected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            frames = Path(tmp) / "frames"
            frames.mkdir()
            # 0: valid
            (frames / "frame_00000.jpg").write_bytes(_make_image_bytes(64, 36, fmt="JPEG"))
            # 1: missing
            # 2: 0-byte corrupt
            (frames / "frame_00002.jpg").write_bytes(b"")
            # 3: undecodable bytes
            (frames / "frame_00003.jpg").write_bytes(b"not-a-jpeg")
            # 4: wrong dimensions
            (frames / "frame_00004.jpg").write_bytes(_make_image_bytes(32, 18, fmt="JPEG"))
            # unexpected extra index
            (frames / "frame_00005.jpg").write_bytes(_make_image_bytes(64, 36, fmt="JPEG"))

            res = validate_rendered_frames(frames, 5, 64, 36, "jpg")
            self.assertFalse(res.valid)
            self.assertEqual(res.valid_frames, 1)
            self.assertEqual(res.missing_indices, [1])
            self.assertEqual(res.corrupt_indices, [2, 3])
            self.assertEqual(res.dimension_mismatch_indices, [4])
            self.assertEqual(res.unexpected_files, ["frame_00005.jpg"])


class _DummyServer:
    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir
        self.started = False
        self.stopped = False

    def start(self) -> "_DummyServer":
        self.started = True
        return self

    def stop(self) -> None:
        self.stopped = True

    def url_for(self, file_path: Path, query: Optional[Dict[str, str]] = None) -> str:
        return "http://127.0.0.1:0/index.html?render=1"


class TestOrchestrationManifestAndCLI(unittest.TestCase):
    def test_orchestrator_success_and_atomic_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, duration=0.4, fps=10)  # 4 frames
            out_dir = root / "out"
            img = _make_image_bytes(64, 36, fmt="PNG")

            def fake_worker(task: WorkerTask) -> WorkerResult:
                for i in range(task.frame_range.start_index, task.frame_range.end_index):
                    (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                return WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="succeeded",
                    rendered_count=task.frame_range.count,
                )

            manifest = render_lesson(
                cfg,
                output_dir=out_dir,
                width=64,
                height=36,
                workers=2,
                capture_format="png",
                worker_runner=fake_worker,
                server_factory=_DummyServer,
            )
            self.assertEqual(manifest.status, "succeeded")
            self.assertEqual(manifest.rendered_frame_count, 4)
            self.assertEqual(manifest.total_expected_frames, 4)
            self.assertEqual(manifest.worker_count, 2)
            self.assertEqual(manifest.failed_frame_indices, [])

            manifest_path = out_dir / "test-lesson" / "render_manifest.json"
            self.assertTrue(manifest_path.is_file())
            disk_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(disk_data["status"], "succeeded")
            self.assertIsNone(disk_data["quality"])
            leftover_tmp = [p for p in manifest_path.parent.iterdir() if ".tmp." in p.name]
            self.assertEqual(leftover_tmp, [])

    def test_partial_worker_failure_invalidates_stale_success_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, duration=0.4, fps=10)
            out_dir = root / "out"
            lesson_out = out_dir / "test-lesson"
            lesson_out.mkdir(parents=True, exist_ok=True)
            manifest_path = lesson_out / "render_manifest.json"
            write_manifest_atomic(manifest_path, {"status": "succeeded", "rendered_frame_count": 4})

            img = _make_image_bytes(64, 36, fmt="JPEG")

            def flaky_worker(task: WorkerTask) -> WorkerResult:
                if task.worker_id == 0:
                    for i in range(task.frame_range.start_index, task.frame_range.end_index):
                        (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                    return WorkerResult(
                        worker_id=0,
                        start_index=task.frame_range.start_index,
                        end_index=task.frame_range.end_index,
                        status="succeeded",
                        rendered_count=task.frame_range.count,
                    )
                raise RuntimeError("Worker 1 crashed unexpectedly")

            manifest = render_lesson(
                cfg,
                output_dir=out_dir,
                width=64,
                height=36,
                workers=2,
                capture_format="jpg",
                worker_runner=flaky_worker,
                server_factory=_DummyServer,
            )
            self.assertEqual(manifest.status, "failed")
            self.assertIn("Worker 1 crashed", manifest.error or "")
            self.assertEqual(manifest.failed_frame_indices, [2, 3])
            disk_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(disk_data["status"], "failed")
            # Captured frames from worker 0 are preserved for diagnosis
            self.assertTrue((lesson_out / "frames" / "frame_00000.jpg").is_file())
            self.assertTrue((lesson_out / "logs" / "render.log").is_file())

    def test_atomic_manifest_uses_os_replace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / "render_manifest.json"
            with mock.patch("pipeline.renderer.frame_renderer.os.replace", wraps= __import__("os").replace) as rep:
                write_manifest_atomic(manifest_path, {"status": "succeeded"})
                self.assertEqual(rep.call_count, 1)
            self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["status"], "succeeded")

    def test_player_html_traversal_and_missing_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root)
            lesson_dir = cfg.parent
            with self.assertRaises(RenderConfigError):
                resolve_player_html(lesson_dir, "../../outside.html")
            with self.assertRaises(RenderConfigError):
                resolve_player_html(lesson_dir, "missing_player.html")

    def test_invalid_lesson_config_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_cfg = Path(tmp) / "bad.json"
            bad_cfg.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(RenderConfigError):
                render_lesson(bad_cfg, output_dir=Path(tmp) / "out")

    def test_cli_rejects_invalid_arguments(self) -> None:
        cases = [
            ["lessons/pythagorean_theorem/lesson.config.json", "--fps", "0"],
            ["lessons/pythagorean_theorem/lesson.config.json", "--width", "-10"],
            ["lessons/pythagorean_theorem/lesson.config.json", "--workers", "0"],
            ["lessons/pythagorean_theorem/lesson.config.json", "--timeout", "0"],
            ["lessons/pythagorean_theorem/lesson.config.json", "--format", "bmp"],
            ["lessons/pythagorean_theorem/lesson.config.json", "--quality", "101"],
        ]
        for argv in cases:
            with self.assertRaises(SystemExit) as ctx:
                render_cli_main(argv)
            self.assertEqual(ctx.exception.code, 2)

    def test_cli_returns_2_on_path_traversal_player_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _create_minimal_lesson(Path(tmp))
            exit_code = render_cli_main(
                [str(cfg), "--player-html", "../../escape.html", "--output-dir", str(Path(tmp) / "out")]
            )
            self.assertEqual(exit_code, 2)


class TestLocalAssetServerSecurity(unittest.TestCase):
    def test_serves_mime_types_and_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            (root / "app.js").write_text("export const x = 1;\n", encoding="utf-8", newline="\n")
            (root / "secret.txt").write_text("nope", encoding="utf-8")
            sub = root / "sub"
            sub.mkdir()
            (sub / "index.html").write_text("<html>ok</html>", encoding="utf-8")
            outside = Path(tmp) / "outside.txt"
            outside.write_text("secret", encoding="utf-8")

            with LocalAssetServer(root) as server:
                url = server.url_for(root / "app.js", query={"render": "1"})
                with urllib.request.urlopen(url) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("javascript", resp.headers.get("Content-Type", ""))
                    self.assertEqual(resp.read().decode("utf-8"), "export const x = 1;\n")

                # Raw HTTP traversal attempt
                traversal_url = f"{server.base_url}/sub/../../outside.txt"
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(traversal_url)
                self.assertEqual(ctx.exception.code, 403)

                with self.assertRaises(ValueError):
                    server.url_for(outside)


class TestSandboxSecurity(unittest.TestCase):
    def test_default_chrome_options_keep_sandbox_enabled_and_preserve_webgl(self) -> None:
        opts = build_chrome_options(1280, 720)
        args = list(opts.arguments)
        self.assertNotIn("--no-sandbox", args)
        self.assertIn("--headless=new", args)
        self.assertIn("--use-gl=angle", args)
        self.assertIn("--use-angle=swiftshader", args)
        self.assertIn("--enable-webgl", args)
        self.assertIn("--enable-unsafe-swiftshader", args)

    def test_explicit_no_sandbox_adds_argument(self) -> None:
        opts = build_chrome_options(1280, 720, no_sandbox=True)
        self.assertIn("--no-sandbox", list(opts.arguments))

    def test_cli_no_sandbox_is_opt_in(self) -> None:
        parser = build_parser()
        default_args = parser.parse_args(["lessons/pythagorean_theorem/lesson.config.json"])
        self.assertFalse(default_args.no_sandbox)
        explicit_args = parser.parse_args(
            ["lessons/pythagorean_theorem/lesson.config.json", "--no-sandbox"]
        )
        self.assertTrue(explicit_args.no_sandbox)


class TestConsoleErrorClassification(unittest.TestCase):
    def test_harmless_resources_are_non_fatal(self) -> None:
        samples = [
            "http://127.0.0.1:62394/favicon.ico - Failed to load resource: the server responded with a status of 404 (File not found)",
            "http://127.0.0.1:62394/apple-touch-icon.png - Failed to load resource: the server responded with a status of 404 (Not Found)",
            "http://127.0.0.1:62394/node_modules/three/build/three.module.js.map - Failed to load resource: the server responded with a status of 404",
            "http://127.0.0.1:62394/assets/optional-poster.png - Failed to load resource: the server responded with a status of 404 (Not Found)",
        ]
        for msg in samples:
            diag = classify_console_message(msg, level="SEVERE", source="console")
            self.assertFalse(diag.fatal, msg=f"Expected non-fatal for: {msg}")

    def test_js_module_and_webgl_errors_are_fatal(self) -> None:
        samples = [
            ("SEVERE", "console", "Uncaught TypeError: Cannot read properties of undefined"),
            ("SEVERE", "console", "Unhandled promise rejection: Error: missing scene"),
            ("SEVERE", "console", "http://127.0.0.1:62394/engine/core/SceneManager.js - Failed to load resource: the server responded with a status of 404"),
            ("SEVERE", "console", "http://127.0.0.1:62394/lessons/pythagorean_theorem/lesson.config.json - Failed to load resource: net::ERR_CONNECTION_REFUSED"),
            ("SEVERE", "console", "Failed to resolve module specifier 'three'"),
            ("SEVERE", "console", "THREE.WebGLRenderer: Error creating WebGL context."),
            ("WARNING", "console", "THREE.WebGLRenderer: Context Lost (CONTEXT_LOST_WEBGL)"),
            ("SEVERE", "window_error", "Initialization exploded"),
        ]
        for level, source, msg in samples:
            diag = classify_console_message(msg, level=level, source=source)
            self.assertTrue(diag.fatal, msg=f"Expected fatal for [{level}/{source}]: {msg}")

    def test_js_exception_containing_dot_map_is_fatal_and_sourcemap_404_is_non_fatal(self) -> None:
        js_exc = "Uncaught TypeError: items.map is not a function"
        diag = classify_console_message(js_exc, level="SEVERE", source="console")
        self.assertTrue(diag.fatal)
        self.assertEqual(diag.category, "js_runtime_error")

        # Worker must fail when this exception appears in console logs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver = FakeDriver(
                capture_bytes=_make_image_bytes(64, 36, fmt="JPEG"),
                console_logs=[{"level": "SEVERE", "message": js_exc}],
            )
            task = WorkerTask(
                worker_id=0,
                url="http://127.0.0.1/index.html?render=1",
                frame_range=FrameRange(0, 0, 1),
                fps=10,
                width=64,
                height=36,
                frames_dir=root / "frames",
                logs_dir=root / "logs",
                capture_format="jpg",
                quality=90,
                timeout_seconds=5.0,
            )
            result = run_render_worker(
                task,
                session_factory=lambda _t: BrowserSession(
                    64, 36, timeout_seconds=5.0, poll_interval=0.01, driver_factory=lambda *_: driver
                ),
            )
            self.assertEqual(result.status, "failed")
            self.assertEqual(result.fatal_console_errors, [js_exc])

        # Genuine source-map 404 remains non-fatal
        map_404 = (
            "http://127.0.0.1:62394/node_modules/three/build/three.module.js.map "
            "- Failed to load resource: the server responded with a status of 404 (Not Found)"
        )
        map_diag = classify_console_message(map_404, level="SEVERE", source="console")
        self.assertFalse(map_diag.fatal)
        self.assertEqual(map_diag.category, "harmless_resource")

        devtools_map_404 = (
            "DevTools failed to load source map: Could not load content for "
            "http://127.0.0.1:62394/node_modules/three/build/three.module.js.map: "
            "HTTP error: status code 404, net::ERR_HTTP_RESPONSE_CODE_FAILURE"
        )
        devtools_diag = classify_console_message(devtools_map_404, level="WARNING", source="console")
        self.assertFalse(devtools_diag.fatal)
        self.assertEqual(devtools_diag.category, "harmless_resource")

        map_500 = (
            "http://127.0.0.1:62394/node_modules/three/build/three.module.js.map "
            "- Failed to load resource: the server responded with a status of 500 (Internal Server Error)"
        )
        self.assertTrue(classify_console_message(map_500, level="SEVERE", source="console").fatal)
        map_conn = (
            "http://127.0.0.1:62394/node_modules/three/build/three.module.js.map "
            "- Failed to load resource: net::ERR_CONNECTION_REFUSED"
        )
        self.assertTrue(classify_console_message(map_conn, level="SEVERE", source="console").fatal)

    def test_worker_succeeds_with_harmless_favicon_404_and_records_diagnostic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            favicon_msg = (
                "http://127.0.0.1:1234/favicon.ico - Failed to load resource: "
                "the server responded with a status of 404 (File not found)"
            )
            driver = FakeDriver(
                capture_bytes=_make_image_bytes(64, 36, fmt="JPEG"),
                console_logs=[{"level": "SEVERE", "message": favicon_msg}],
            )
            task = WorkerTask(
                worker_id=0,
                url="http://127.0.0.1/index.html?render=1",
                frame_range=FrameRange(0, 0, 2),
                fps=10,
                width=64,
                height=36,
                frames_dir=root / "frames",
                logs_dir=root / "logs",
                capture_format="jpg",
                quality=90,
                timeout_seconds=5.0,
            )
            result = run_render_worker(
                task,
                session_factory=lambda _t: BrowserSession(
                    64, 36, timeout_seconds=5.0, poll_interval=0.01, driver_factory=lambda *_: driver
                ),
            )
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(result.fatal_console_errors, [])
            self.assertEqual(len(result.console_diagnostics), 1)
            self.assertEqual(result.console_diagnostics[0]["category"], "harmless_resource")
            self.assertFalse(result.console_diagnostics[0]["fatal"])
            log_text = (root / "logs" / "worker_0.log").read_text(encoding="utf-8")
            self.assertIn("[NON-FATAL|harmless_resource]", log_text)

    def test_worker_fails_on_fatal_js_and_webgl_console_errors(self) -> None:
        cases = [
            ("SEVERE", "Uncaught ReferenceError: foo is not defined", "js_runtime_error"),
            ("WARNING", "THREE.WebGLRenderer: Error creating WebGL context.", "webgl_error"),
            (
                "SEVERE",
                "http://127.0.0.1:1234/engine/core/MathproEngine.js - Failed to load resource: the server responded with a status of 404",
                "critical_module_error",
            ),
        ]
        for level, msg, expected_category in cases:
            with self.subTest(msg=msg):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    driver = FakeDriver(
                        capture_bytes=_make_image_bytes(64, 36, fmt="JPEG"),
                        console_logs=[{"level": level, "message": msg}],
                    )
                    task = WorkerTask(
                        worker_id=0,
                        url="http://127.0.0.1/index.html?render=1",
                        frame_range=FrameRange(0, 0, 1),
                        fps=10,
                        width=64,
                        height=36,
                        frames_dir=root / "frames",
                        logs_dir=root / "logs",
                        capture_format="jpg",
                        quality=90,
                        timeout_seconds=5.0,
                    )
                    result = run_render_worker(
                        task,
                        session_factory=lambda _t: BrowserSession(
                            64, 36, timeout_seconds=5.0, poll_interval=0.01, driver_factory=lambda *_: driver
                        ),
                    )
                    self.assertEqual(result.status, "failed")
                    self.assertEqual(result.fatal_console_errors, [msg])
                    self.assertEqual(result.console_diagnostics[0]["category"], expected_category)
                    self.assertTrue(result.console_diagnostics[0]["fatal"])
                    log_text = (root / "logs" / "worker_0.log").read_text(encoding="utf-8")
                    self.assertIn(f"[FATAL|{expected_category}]", log_text)


class TestStaleManifestHandling(unittest.TestCase):
    def test_invalid_schema_config_invalidates_prior_success_without_deleting_frames_or_other_lesson(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, lesson_id="lesson-a", duration=0.2, fps=10)
            out_dir = root / "out"
            img = _make_image_bytes(64, 36, fmt="JPEG")

            def ok_worker(task: WorkerTask) -> WorkerResult:
                for i in range(task.frame_range.start_index, task.frame_range.end_index):
                    (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                return WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="succeeded",
                    rendered_count=task.frame_range.count,
                )

            first = render_lesson(
                cfg, output_dir=out_dir, width=64, height=36, workers=1,
                worker_runner=ok_worker, server_factory=_DummyServer,
            )
            self.assertEqual(first.status, "succeeded")

            # Create an unrelated lesson manifest that must stay untouched
            other_manifest = out_dir / "lesson-b" / "render_manifest.json"
            write_manifest_atomic(other_manifest, {"lesson_id": "lesson-b", "status": "succeeded"})

            # Break lesson-a schema while keeping id="lesson-a"
            broken = json.loads(cfg.read_text(encoding="utf-8"))
            del broken["title"]
            cfg.write_text(json.dumps(broken, indent=2), encoding="utf-8", newline="\n")

            with self.assertRaises(RenderConfigError):
                render_lesson(cfg, output_dir=out_dir, width=64, height=36, workers=1)

            manifest_a = json.loads((out_dir / "lesson-a" / "render_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest_a["status"], "failed")
            self.assertEqual(manifest_a["rendered_frame_count"], 0)
            self.assertIn("invalid", manifest_a["error"].lower())
            # Existing diagnostic frames preserved
            self.assertTrue((out_dir / "lesson-a" / "frames" / "frame_00000.jpg").is_file())
            # Unrelated lesson manifest untouched
            self.assertEqual(json.loads(other_manifest.read_text(encoding="utf-8"))["status"], "succeeded")

    def test_malformed_json_invalidates_matching_manifest_and_unknown_config_creates_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, lesson_id="lesson-json", duration=0.2, fps=10)
            out_dir = root / "out"
            img = _make_image_bytes(64, 36, fmt="JPEG")

            def ok_worker(task: WorkerTask) -> WorkerResult:
                for i in range(task.frame_range.start_index, task.frame_range.end_index):
                    (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                return WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="succeeded",
                    rendered_count=task.frame_range.count,
                )

            render_lesson(
                cfg, output_dir=out_dir, width=64, height=36, workers=1,
                worker_runner=ok_worker, server_factory=_DummyServer,
            )
            # Corrupt JSON completely so lesson id cannot be read directly from file
            cfg.write_text("{corrupt json", encoding="utf-8")

            with self.assertRaises(RenderConfigError):
                render_lesson(cfg, output_dir=out_dir, width=64, height=36, workers=1)

            manifest_data = json.loads(
                (out_dir / "lesson-json" / "render_manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest_data["status"], "failed")
            self.assertIn("INVALID_JSON", manifest_data["error"])

            # Unknown invalid config with no existing manifest must NOT create a misleading directory/manifest
            unknown_cfg = root / "unknown_bad.json"
            unknown_cfg.write_text("{still corrupt", encoding="utf-8")
            before_dirs = sorted(p.name for p in out_dir.iterdir())
            with self.assertRaises(RenderConfigError):
                render_lesson(unknown_cfg, output_dir=out_dir, width=64, height=36, workers=1)
            after_dirs = sorted(p.name for p in out_dir.iterdir())
            self.assertEqual(before_dirs, after_dirs)

    def test_browser_startup_failure_invalidates_prior_success_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, lesson_id="lesson-boot", duration=0.2, fps=10)
            out_dir = root / "out"
            img = _make_image_bytes(64, 36, fmt="JPEG")

            def ok_worker(task: WorkerTask) -> WorkerResult:
                for i in range(task.frame_range.start_index, task.frame_range.end_index):
                    (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                return WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="succeeded",
                    rendered_count=task.frame_range.count,
                )

            first = render_lesson(
                cfg, output_dir=out_dir, width=64, height=36, workers=1,
                worker_runner=ok_worker, server_factory=_DummyServer,
            )
            self.assertEqual(first.status, "succeeded")

            def failing_startup_worker(task: WorkerTask) -> WorkerResult:
                return run_render_worker(
                    task,
                    session_factory=lambda _t: BrowserSession(
                        64, 36, driver_factory=lambda *_: (_ for _ in ()).throw(RuntimeError("chrome failed to launch"))
                    ),
                )

            second = render_lesson(
                cfg, output_dir=out_dir, width=64, height=36, workers=1,
                worker_runner=failing_startup_worker, server_factory=_DummyServer,
            )
            self.assertEqual(second.status, "failed")
            self.assertIn("chrome failed to launch", second.error or "")
            disk = json.loads((out_dir / "lesson-boot" / "render_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["status"], "failed")
            self.assertIn("chrome failed to launch", disk["error"])

    def test_successful_render_recovers_after_failed_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, lesson_id="lesson-recover", duration=0.2, fps=10)
            out_dir = root / "out"
            img = _make_image_bytes(64, 36, fmt="JPEG")

            def fail_worker(task: WorkerTask) -> WorkerResult:
                return WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="failed",
                    rendered_count=0,
                    failed_frame_indices=[0],
                    error="transient failure",
                )

            def ok_worker(task: WorkerTask) -> WorkerResult:
                for i in range(task.frame_range.start_index, task.frame_range.end_index):
                    (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                return WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="succeeded",
                    rendered_count=task.frame_range.count,
                )

            failed = render_lesson(
                cfg, output_dir=out_dir, width=64, height=36, workers=1,
                worker_runner=fail_worker, server_factory=_DummyServer,
            )
            self.assertEqual(failed.status, "failed")

            recovered = render_lesson(
                cfg, output_dir=out_dir, width=64, height=36, workers=1,
                worker_runner=ok_worker, server_factory=_DummyServer,
            )
            self.assertEqual(recovered.status, "succeeded")
            self.assertIsNone(recovered.error)
            self.assertEqual(recovered.failed_frame_indices, [])
            disk = json.loads((out_dir / "lesson-recover" / "render_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(disk["status"], "succeeded")
            self.assertIsNone(disk["error"])

    def test_atomic_manifest_write_failure_preserves_existing_file_and_cleans_temp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / "render_manifest.json"
            original = {"status": "succeeded", "rendered_frame_count": 10}
            write_manifest_atomic(manifest_path, original)

            with mock.patch("pipeline.renderer.frame_renderer.os.replace", side_effect=OSError("replace denied")):
                with self.assertRaises(OSError):
                    write_manifest_atomic(manifest_path, {"status": "failed"})

            self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8")), original)
            leftovers = [p for p in Path(tmp).iterdir() if ".tmp." in p.name]
            self.assertEqual(leftovers, [])

    def test_cli_invalid_parameters_invalidate_matching_manifest_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, lesson_id="lesson-cli", duration=0.2, fps=10)
            out_dir = root / "out"
            img = _make_image_bytes(64, 36, fmt="JPEG")

            def ok_worker(task: WorkerTask) -> WorkerResult:
                for i in range(task.frame_range.start_index, task.frame_range.end_index):
                    (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                return WorkerResult(
                    worker_id=task.worker_id,
                    start_index=task.frame_range.start_index,
                    end_index=task.frame_range.end_index,
                    status="succeeded",
                    rendered_count=task.frame_range.count,
                )

            other_manifest = out_dir / "lesson-other" / "render_manifest.json"
            write_manifest_atomic(other_manifest, {"lesson_id": "lesson-other", "status": "succeeded"})

            cli_cases = [
                ["--fps", "0"],
                ["--width", "-10"],
                ["--workers", "0"],
                ["--format", "bmp"],
                ["--quality", "101"],
            ]
            for bad_flags in cli_cases:
                with self.subTest(bad_flags=bad_flags):
                    # Reset lesson-cli manifest to succeeded before each invalid CLI attempt
                    first = render_lesson(
                        cfg, output_dir=out_dir, width=64, height=36, workers=1,
                        worker_runner=ok_worker, server_factory=_DummyServer,
                    )
                    self.assertEqual(first.status, "succeeded")

                    with self.assertRaises(SystemExit) as ctx:
                        render_cli_main([str(cfg), "--output-dir", str(out_dir), *bad_flags])
                    self.assertEqual(ctx.exception.code, 2)

                    disk = json.loads(
                        (out_dir / "lesson-cli" / "render_manifest.json").read_text(encoding="utf-8")
                    )
                    self.assertEqual(disk["status"], "failed")
                    self.assertIn("Invalid CLI arguments", disk["error"])
                    self.assertEqual(
                        json.loads(other_manifest.read_text(encoding="utf-8"))["status"],
                        "succeeded",
                    )

            # Invalid CLI parameter against a config with no existing manifest creates nothing
            fresh_cfg = _create_minimal_lesson(root, lesson_id="lesson-fresh", duration=0.2, fps=10)
            before_dirs = sorted(p.name for p in out_dir.iterdir())
            with self.assertRaises(SystemExit) as ctx:
                render_cli_main([str(fresh_cfg), "--output-dir", str(out_dir), "--fps", "0"])
            self.assertEqual(ctx.exception.code, 2)
            self.assertEqual(sorted(p.name for p in out_dir.iterdir()), before_dirs)

    def test_cli_normal_success_unaffected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = _create_minimal_lesson(root, lesson_id="lesson-cli-ok", duration=0.2, fps=10)
            out_dir = root / "out"
            img = _make_image_bytes(64, 36, fmt="JPEG")

            def fake_render_lesson(config_path, **kwargs):
                return render_lesson(
                    config_path,
                    output_dir=kwargs["output_dir"],
                    width=64,
                    height=36,
                    workers=1,
                    worker_runner=lambda task: (
                        [
                            (task.frames_dir / frame_filename(i, task.capture_format)).write_bytes(img)
                            for i in range(task.frame_range.start_index, task.frame_range.end_index)
                        ]
                        and WorkerResult(
                            worker_id=task.worker_id,
                            start_index=task.frame_range.start_index,
                            end_index=task.frame_range.end_index,
                            status="succeeded",
                            rendered_count=task.frame_range.count,
                        )
                    ),
                    server_factory=_DummyServer,
                )

            with mock.patch("pipeline.render.render_lesson", side_effect=fake_render_lesson):
                stdout_buf = io.StringIO()
                with mock.patch("sys.stdout", stdout_buf):
                    code = render_cli_main([str(cfg), "--output-dir", str(out_dir), "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(stdout_buf.getvalue())
            self.assertEqual(payload["status"], "succeeded")
            self.assertEqual(payload["lesson_id"], "lesson-cli-ok")


if __name__ == "__main__":
    unittest.main()
