"""Selenium Headless Chrome lifecycle and deterministic frame capture."""

from __future__ import annotations

import base64
import time
from typing import Any, Callable, Dict, List, Optional

from pipeline.renderer.frame_scheduler import normalize_capture_format


class BrowserError(RuntimeError):
    """Base exception for browser lifecycle and rendering errors."""


class BrowserStartupError(BrowserError):
    """Raised when Headless Chrome fails to start."""


class BrowserNavigationError(BrowserError):
    """Raised when navigating to the lesson URL fails."""


class SceneReadinessError(BrowserError):
    """Raised when the lesson scene fails to report ready before timeout."""


class FrameRenderError(BrowserError):
    """Raised when window.renderAtTime(t) throws or reports runtime errors."""


class FrameCaptureError(BrowserError):
    """Raised when CDP viewport capture fails or returns empty image data."""


_READINESS_SCRIPT = """
return {
  readyState: document.readyState || '',
  sceneReady: window.__SCENE_READY__ === true,
  hasRenderAtTime: typeof window.renderAtTime === 'function',
  sceneError: window.__SCENE_ERROR__ || null,
  sceneErrors: Array.isArray(window.__SCENE_ERRORS__) ? window.__SCENE_ERRORS__.slice() : [],
  currentUrl: window.location ? String(window.location.href) : ''
};
"""

_RENDER_AND_FLUSH_SCRIPT = """
const ts = arguments[0];
const done = arguments[arguments.length - 1];
(async () => {
  try {
    if (typeof window.renderAtTime !== 'function') {
      done({ ok: false, error: 'window.renderAtTime is not a function' });
      return;
    }
    const result = window.renderAtTime(ts);
    if (result && typeof result.then === 'function') {
      await result;
    }
    if (window.__SCENE_ERROR__) {
      done({ ok: false, error: String(window.__SCENE_ERROR__) });
      return;
    }
    if (Array.isArray(window.__SCENE_ERRORS__) && window.__SCENE_ERRORS__.length > 0) {
      done({ ok: false, error: window.__SCENE_ERRORS__.join(' | ') });
      return;
    }
    if (typeof window.requestAnimationFrame === 'function') {
      window.requestAnimationFrame(() => {
        done({ ok: true, result: result ?? null });
      });
    } else {
      done({ ok: true, result: result ?? null });
    }
  } catch (err) {
    done({ ok: false, error: err && err.message ? err.message : String(err) });
  }
})();
"""


def build_chrome_options(
    width: int,
    height: int,
    *,
    chrome_binary: Optional[str] = None,
) -> Any:
    """Build hardened Headless Chrome options with WebGL/SwiftShader support."""
    from selenium.webdriver.chrome.options import Options

    options = Options()
    if chrome_binary:
        options.binary_location = chrome_binary

    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--use-gl=angle")
    options.add_argument("--use-angle=swiftshader")
    options.add_argument("--enable-webgl")
    options.add_argument("--enable-unsafe-swiftshader")
    options.add_argument("--ignore-gpu-blocklist")
    options.add_argument(f"--window-size={int(width)},{int(height)}")
    options.add_argument("--hide-scrollbars")
    options.add_argument("--mute-audio")
    options.add_argument("--disable-background-timer-throttling")
    options.add_argument("--disable-renderer-backgrounding")
    options.add_argument("--disable-backgrounding-occluded-windows")
    options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    return options


def _default_driver_factory(
    width: int,
    height: int,
    chrome_binary: Optional[str] = None,
) -> Any:
    from selenium import webdriver

    options = build_chrome_options(width, height, chrome_binary=chrome_binary)
    return webdriver.Chrome(options=options)


class BrowserSession:
    """Manages a single Headless Chrome instance for deterministic frame rendering."""

    def __init__(
        self,
        width: int,
        height: int,
        *,
        timeout_seconds: float = 30.0,
        chrome_binary: Optional[str] = None,
        driver_factory: Optional[Callable[[int, int, Optional[str]], Any]] = None,
        poll_interval: float = 0.1,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.timeout_seconds = float(timeout_seconds)
        self.chrome_binary = chrome_binary
        self._driver_factory = driver_factory or _default_driver_factory
        self.poll_interval = float(poll_interval)
        self.driver: Any = None

    def start(self) -> "BrowserSession":
        if self.driver is not None:
            return self
        try:
            self.driver = self._driver_factory(self.width, self.height, self.chrome_binary)
        except Exception as exc:
            self.driver = None
            raise BrowserStartupError(f"Failed to start Headless Chrome: {exc}") from exc

        try:
            if hasattr(self.driver, "set_script_timeout"):
                self.driver.set_script_timeout(max(10.0, self.timeout_seconds))
            if hasattr(self.driver, "set_page_load_timeout"):
                self.driver.set_page_load_timeout(max(15.0, self.timeout_seconds))
            self.driver.execute_cdp_cmd(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": self.width,
                    "height": self.height,
                    "deviceScaleFactor": 1,
                    "mobile": False,
                },
            )
        except Exception as exc:
            self.close()
            raise BrowserStartupError(
                f"Failed to configure Headless Chrome viewport ({self.width}x{self.height}): {exc}"
            ) from exc

        return self

    def navigate(self, url: str) -> None:
        self._require_driver()
        try:
            self.driver.get(url)
        except Exception as exc:
            raise BrowserNavigationError(f"Failed to navigate to '{url}': {exc}") from exc

        current_url = getattr(self.driver, "current_url", "") or ""
        if current_url.startswith("chrome-error://"):
            raise BrowserNavigationError(
                f"Browser failed to load '{url}' (landed on '{current_url}')."
            )

    def wait_for_ready(self, timeout_seconds: Optional[float] = None) -> Dict[str, Any]:
        self._require_driver()
        timeout = self.timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        deadline = time.monotonic() + timeout
        last_state: Dict[str, Any] = {}

        while True:
            try:
                state = self.driver.execute_script(_READINESS_SCRIPT) or {}
            except Exception as exc:
                last_state = {"probe_error": str(exc)}
            else:
                last_state = state
                scene_error = state.get("sceneError")
                scene_errors = state.get("sceneErrors") or []
                if scene_error or scene_errors:
                    details = scene_error or " | ".join(str(e) for e in scene_errors)
                    raise SceneReadinessError(
                        f"Lesson reported JavaScript error during initialization: {details}"
                    )

                current_url = str(state.get("currentUrl") or "")
                if current_url.startswith("chrome-error://"):
                    raise BrowserNavigationError(
                        f"Browser landed on error page during readiness check: {current_url}"
                    )

                if (
                    state.get("readyState") == "complete"
                    and state.get("sceneReady") is True
                    and state.get("hasRenderAtTime") is True
                ):
                    return state

            if time.monotonic() >= deadline:
                console_errors = self.collect_console_errors()
                diag_parts = [f"state={last_state}"]
                if console_errors:
                    diag_parts.append(f"console_errors={console_errors}")
                raise SceneReadinessError(
                    f"Timed out after {timeout:.1f}s waiting for scene readiness "
                    f"(document.readyState==='complete', window.__SCENE_READY__===true, "
                    f"typeof window.renderAtTime==='function'). {'; '.join(diag_parts)}"
                )

            time.sleep(min(self.poll_interval, max(0.0, deadline - time.monotonic())))

    def render_frame(self, timestamp: float) -> Any:
        self._require_driver()
        try:
            response = self.driver.execute_async_script(
                _RENDER_AND_FLUSH_SCRIPT, float(timestamp)
            )
        except Exception as exc:
            raise FrameRenderError(
                f"Failed executing renderAtTime({timestamp:.6f}): {exc}"
            ) from exc

        if not isinstance(response, dict) or not response.get("ok"):
            error = response.get("error") if isinstance(response, dict) else f"Unexpected response: {response!r}"
            raise FrameRenderError(
                f"renderAtTime({timestamp:.6f}) reported failure: {error}"
            )
        return response.get("result")

    def capture_viewport(self, capture_format: str = "jpg", quality: int = 92) -> bytes:
        self._require_driver()
        norm_fmt = normalize_capture_format(capture_format)
        cdp_params: Dict[str, Any] = {
            "format": "jpeg" if norm_fmt == "jpg" else "png",
            "fromSurface": True,
        }
        if norm_fmt == "jpg":
            cdp_params["quality"] = int(quality)

        try:
            result = self.driver.execute_cdp_cmd("Page.captureScreenshot", cdp_params)
        except Exception as exc:
            raise FrameCaptureError(f"CDP Page.captureScreenshot failed: {exc}") from exc

        b64_data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(b64_data, str) or not b64_data:
            raise FrameCaptureError("CDP Page.captureScreenshot returned empty image data.")

        try:
            image_bytes = base64.b64decode(b64_data)
        except Exception as exc:
            raise FrameCaptureError(f"Failed to decode screenshot base64 data: {exc}") from exc

        if not image_bytes:
            raise FrameCaptureError("Decoded screenshot image payload is empty.")
        return image_bytes

    def collect_console_errors(self) -> List[str]:
        """Collect SEVERE browser console logs and captured window.__SCENE_ERRORS__."""
        if self.driver is None:
            return []
        errors: List[str] = []
        try:
            entries = self.driver.get_log("browser") or []
            for entry in entries:
                level = str(entry.get("level", "")).upper()
                if level == "SEVERE":
                    msg = str(entry.get("message", "")).strip()
                    if msg:
                        errors.append(msg)
        except Exception:
            # Some driver configurations do not expose browser log retrieval
            pass

        try:
            js_errors = self.driver.execute_script(
                "return Array.isArray(window.__SCENE_ERRORS__) ? window.__SCENE_ERRORS__.slice() : [];"
            )
            if isinstance(js_errors, list):
                for item in js_errors:
                    text = str(item).strip()
                    if text and text not in errors:
                        errors.append(text)
        except Exception:
            pass

        return errors

    def close(self) -> None:
        driver = self.driver
        self.driver = None
        if driver is None:
            return
        try:
            driver.quit()
        except Exception:
            pass

    def _require_driver(self) -> None:
        if self.driver is None:
            raise BrowserError("BrowserSession is not started.")

    def __enter__(self) -> "BrowserSession":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
