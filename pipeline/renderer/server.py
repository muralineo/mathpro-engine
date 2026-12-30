"""Embedded local static HTTP server for headless browser lesson rendering.

ES importmaps map `/node_modules/...` and lesson players `fetch('./lesson.config.json')`,
which are blocked under `file://` URLs. This server binds strictly to loopback (`127.0.0.1`)
and enforces root containment so requests cannot traverse outside the repository root.
"""

from __future__ import annotations

import functools
import http.server
import mimetypes
import socketserver
import threading
import urllib.parse
from pathlib import Path
from typing import Dict, Optional

_EXTRA_MIME_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
}


class _ContainedHTTPHandler(http.server.SimpleHTTPRequestHandler):
    """Static handler enforcing strict directory containment and quiet logging."""

    def __init__(self, *args, root_dir: Path, **kwargs):
        self._root_dir = root_dir.resolve()
        super().__init__(*args, directory=str(self._root_dir), **kwargs)

    def translate_path(self, path: str) -> str:  # pragma: no cover - overridden via send_head
        parsed = urllib.parse.urlsplit(path)
        unquoted = urllib.parse.unquote(parsed.path)
        rel = unquoted.lstrip("/")
        candidate = (self._root_dir / rel).resolve()
        return str(candidate)

    def _resolve_safe(self, raw_path: str) -> Optional[Path]:
        parsed = urllib.parse.urlsplit(raw_path)
        unquoted = urllib.parse.unquote(parsed.path)
        if "\x00" in unquoted:
            return None
        # Reject explicit parent segments even if they resolve inside root
        normalized_rel = unquoted.replace("\\", "/").lstrip("/")
        candidate = (self._root_dir / normalized_rel).resolve()
        try:
            candidate.relative_to(self._root_dir)
        except ValueError:
            return None
        return candidate

    def do_GET(self) -> None:
        self._serve(send_body=True)

    def do_HEAD(self) -> None:
        self._serve(send_body=False)

    def _serve(self, *, send_body: bool) -> None:
        target = self._resolve_safe(self.path)
        if target is None:
            self.send_error(403, "Forbidden: path escapes server root")
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            self.send_error(404, "File not found")
            return

        suffix = target.suffix.lower()
        content_type = _EXTRA_MIME_TYPES.get(suffix) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"

        try:
            data = target.read_bytes()
        except OSError:
            self.send_error(500, "Failed to read file")
            return

        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


class _QuietThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


class LocalAssetServer:
    """Lifecycle-managed loopback HTTP server rooted at a repository directory."""

    def __init__(self, root_dir: Path, host: str = "127.0.0.1", port: int = 0) -> None:
        self.root_dir = Path(root_dir).resolve()
        if not self.root_dir.is_dir():
            raise FileNotFoundError(f"Asset server root directory not found: {self.root_dir}")
        self.host = host
        self.requested_port = port
        self._server: Optional[_QuietThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("LocalAssetServer is not started.")
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> "LocalAssetServer":
        if self._server is not None:
            return self
        handler = functools.partial(_ContainedHTTPHandler, root_dir=self.root_dir)
        self._server = _QuietThreadingHTTPServer((self.host, self.requested_port), handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="mathpro-asset-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is None:
            return
        try:
            self._server.shutdown()
        finally:
            try:
                self._server.server_close()
            finally:
                if self._thread is not None:
                    self._thread.join(timeout=2.0)
                self._server = None
                self._thread = None

    def url_for(self, file_path: Path, query: Optional[Dict[str, str]] = None) -> str:
        """Build a safe loopback URL for a file residing inside root_dir."""
        resolved = Path(file_path).resolve()
        try:
            rel = resolved.relative_to(self.root_dir)
        except ValueError as exc:
            raise ValueError(
                f"Path '{resolved}' is outside asset server root '{self.root_dir}'."
            ) from exc
        posix_rel = urllib.parse.quote(rel.as_posix(), safe="/")
        url = f"{self.base_url}/{posix_rel}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        return url

    def __enter__(self) -> "LocalAssetServer":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
