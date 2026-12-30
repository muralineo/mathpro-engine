"""Selenium Headless Chrome lifecycle and deterministic frame capture."""

from __future__ import annotations

import base64
import re
import time
from typing import Any, Callable, Dict, List, Optional

from pipeline.renderer.frame_scheduler import normalize_capture_format
from pipeline.renderer.models import ConsoleDiagnostic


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


_HARMLESS_ICON_PATTERNS = (
    "favicon.ico",
    "apple-touch-icon",
)

_WEBGL_ERROR_PATTERNS = (
    "webgl",
    "three.webglrenderer",
    "context_lost_webgl",
    "error creating webgl context",
    "webgl context lost",
    "gl_invalid_",
    "shader compile",
    "shader link",
    "program link",
)

_JS_RUNTIME_ERROR_PATTERNS = (
    "uncaught",
    "unhandled promise rejection",
    "unhandledrejection",
    "typeerror",
    "referenceerror",
    "syntaxerror",
    "rangeerror",
    "urierror",
    "evalerror",
    "failed to resolve module specifier",
    "failed to fetch dynamically imported module",
    "script error",
)

_CRITICAL_RESOURCE_PATTERNS = (
    ".js",
    ".mjs",
    ".json",
    ".css",
    "lesson.config",
    "demo.config",
    "/engine/",
    "/node_modules/",
    "err_connection_refused",
    "err_connection_reset",
    "err_name_not_resolved",
    "err_failed",
)

_HTTP_5XX_RE = re.compile(r"\bstatus of 5\d\d\b", re.IGNORECASE)
_HTTP_404_RE = re.compile(r"\bstatus of 404\b", re.IGNORECASE)
_MAP_SUFFIX_RE = re.compile(r"\.map(?:[\s?#:'\"\-]|$)", re.IGNORECASE)
_SOURCEMAP_404_RE = re.compile(r"\b(?:status(?: code)?(?::|\s+of)?\s*404|404\b)", re.IGNORECASE)


def classify_console_message(
    message: str,
    *,
    level: str = "SEVERE",
    source: str = "console",
) -> ConsoleDiagnostic:
    """Classify a browser console or runtime error into fatal vs non-fatal diagnostics.

    Precedence policy:
    1. Errors reported via window.__SCENE_ERROR__ / window.__SCENE_ERRORS__ are fatal.
    2. WebGL initialization/context/shader failures are fatal even at WARNING level.
    3. JavaScript runtime exceptions and module execution errors are fatal (checked
       before resource and source-map checks so e.g. ``items.map is not a function``
       is never misclassified as a source map).
    4. Harmless browser icon noise (favicon.ico, apple-touch-icon) is non-fatal.
    5. Resource-load messages:
       - Source-map (``.map``) loads with a confirmed HTTP 404 response are non-fatal.
       - Critical assets (JS/MJS/JSON/CSS, lesson/demo configs, /engine/, /node_modules/),
         network failures, and HTTP 5xx errors (including non-404 ``.map`` failures) are fatal.
       - Other non-critical HTTP 404/resource warnings are non-fatal.
    6. Remaining SEVERE messages are fatal; remaining non-SEVERE messages are non-fatal.
    """
    text = str(message or "").strip()
    norm_level = str(level or "").upper() or "UNKNOWN"
    lower = text.lower()

    if source == "window_error":
        return ConsoleDiagnostic(
            message=text,
            source=source,
            level=norm_level,
            category="js_runtime_error",
            fatal=True,
            reason="Uncaught runtime or initialization error reported by page error handler.",
        )

    if any(pat in lower for pat in _WEBGL_ERROR_PATTERNS):
        if any(
            marker in lower
            for marker in (
                "error",
                "lost",
                "fail",
                "invalid",
                "unable",
                "could not",
                "cannot",
                "not supported",
            )
        ):
            return ConsoleDiagnostic(
                message=text,
                source=source,
                level=norm_level,
                category="webgl_error",
                fatal=True,
                reason="WebGL initialization, context, or shader error.",
            )

    if any(pat in lower for pat in _JS_RUNTIME_ERROR_PATTERNS):
        return ConsoleDiagnostic(
            message=text,
            source=source,
            level=norm_level,
            category="js_runtime_error",
            fatal=True,
            reason="JavaScript runtime exception or module execution error.",
        )

    if any(pat in lower for pat in _HARMLESS_ICON_PATTERNS):
        return ConsoleDiagnostic(
            message=text,
            source=source,
            level=norm_level,
            category="harmless_resource",
            fatal=False,
            reason="Harmless optional browser resource (favicon or touch icon).",
        )

    if (
        "failed to load resource" in lower
        or "net::err_" in lower
        or "devtools failed to load sourcemap" in lower
        or "devtools failed to load source map" in lower
    ):
        is_5xx = bool(_HTTP_5XX_RE.search(lower))
        is_sourcemap_404 = (
            bool(_MAP_SUFFIX_RE.search(lower))
            and bool(_SOURCEMAP_404_RE.search(lower))
            and not is_5xx
            and "err_connection_" not in lower
            and "err_name_not_resolved" not in lower
        )
        if is_sourcemap_404:
            return ConsoleDiagnostic(
                message=text,
                source=source,
                level=norm_level,
                category="harmless_resource",
                fatal=False,
                reason="Harmless missing source map (confirmed HTTP 404).",
            )
        is_critical = is_5xx or any(pat in lower for pat in _CRITICAL_RESOURCE_PATTERNS)
        if is_critical:
            return ConsoleDiagnostic(
                message=text,
                source=source,
                level=norm_level,
                category="critical_module_error",
                fatal=True,
                reason="Failed to load critical script, stylesheet, config, or network resource.",
            )
        if _HTTP_404_RE.search(lower):
            return ConsoleDiagnostic(
                message=text,
                source=source,
                level=norm_level,
                category="resource_warning",
                fatal=False,
                reason="Non-critical HTTP 404 resource warning.",
            )
        return ConsoleDiagnostic(
            message=text,
            source=source,
            level=norm_level,
            category="resource_warning",
            fatal=False,
            reason="Non-critical resource load warning.",
        )

    if norm_level == "SEVERE":
        return ConsoleDiagnostic(
            message=text,
            source=source,
            level=norm_level,
            category="console_severe",
            fatal=True,
            reason="Unclassified SEVERE browser console error.",
        )

    return ConsoleDiagnostic(
        message=text,
        source=source,
        level=norm_level,
        category="console_warning",
        fatal=False,
        reason="Non-fatal browser console warning.",
    )


def build_chrome_options(
    width: int,
    height: int,
    *,
    chrome_binary: Optional[str] = None,
    no_sandbox: bool = False,
) -> Any:
    """Build hardened Headless Chrome options with WebGL/SwiftShader support.

    The Chrome sandbox remains enabled by default. Pass ``no_sandbox=True`` only
    in restricted container environments where Linux user namespaces are unavailable.
    """
    from selenium.webdriver.chrome.options import Options

    options = Options()
    if chrome_binary:
        options.binary_location = chrome_binary

    options.add_argument("--headless=new")
    if no_sandbox:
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
    *,
    no_sandbox: bool = False,
) -> Any:
    from selenium import webdriver

    options = build_chrome_options(
        width,
        height,
        chrome_binary=chrome_binary,
        no_sandbox=no_sandbox,
    )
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
        no_sandbox: bool = False,
        driver_factory: Optional[Callable[[int, int, Optional[str]], Any]] = None,
        poll_interval: float = 0.1,
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.timeout_seconds = float(timeout_seconds)
        self.chrome_binary = chrome_binary
        self.no_sandbox = bool(no_sandbox)
        self._driver_factory = driver_factory or _default_driver_factory
        self.poll_interval = float(poll_interval)
        self.driver: Any = None

    def start(self) -> "BrowserSession":
        if self.driver is not None:
            return self
        try:
            if self._driver_factory is _default_driver_factory:
                self.driver = _default_driver_factory(
                    self.width,
                    self.height,
                    self.chrome_binary,
                    no_sandbox=self.no_sandbox,
                )
            else:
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

    def collect_console_diagnostics(self) -> List[ConsoleDiagnostic]:
        """Collect and classify browser console logs and captured window errors."""
        if self.driver is None:
            return []
        diagnostics: List[ConsoleDiagnostic] = []
        seen_messages: set[str] = set()

        try:
            entries = self.driver.get_log("browser") or []
            for entry in entries:
                level = str(entry.get("level", "")).upper()
                msg = str(entry.get("message", "")).strip()
                if not msg:
                    continue
                if level == "SEVERE":
                    diag = classify_console_message(msg, level=level, source="console")
                    if diag.message not in seen_messages:
                        seen_messages.add(diag.message)
                        diagnostics.append(diag)
                elif level == "WARNING":
                    diag = classify_console_message(msg, level=level, source="console")
                    if diag.fatal and diag.message not in seen_messages:
                        seen_messages.add(diag.message)
                        diagnostics.append(diag)
        except Exception:
            # Some driver configurations do not expose browser log retrieval
            pass

        try:
            js_payload = self.driver.execute_script(
                "const errs = Array.isArray(window.__SCENE_ERRORS__) ? window.__SCENE_ERRORS__.slice() : []; "
                "if (window.__SCENE_ERROR__ && !errs.includes(window.__SCENE_ERROR__)) { errs.unshift(window.__SCENE_ERROR__); } "
                "return errs;"
            )
            if isinstance(js_payload, list):
                for item in js_payload:
                    text = str(item).strip()
                    if text and text not in seen_messages:
                        seen_messages.add(text)
                        diagnostics.append(
                            classify_console_message(
                                text, level="SEVERE", source="window_error"
                            )
                        )
        except Exception:
            pass

        return diagnostics

    def collect_console_errors(self) -> List[str]:
        """Collect browser console and window error messages (backward-compatible)."""
        return [d.message for d in self.collect_console_diagnostics()]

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
