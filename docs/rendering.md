# Stage 4.1 Rendering Pipeline

The Stage 4.1 pipeline renders validated Mathpro lesson configurations into deterministic image sequences using Selenium and Headless Chrome.

> Stage 4.1 covers **frame rendering only**. Audio mixing (Stage 4.2), subtitle generation (Stage 4.3), and FFmpeg/FFprobe video encoding & validation (Stage 4.4) remain separate stages.

## Architecture

```text
pipeline/
  render.py                      # CLI entry point (python -m pipeline.render)
  renderer/
    __init__.py
    models.py                    # Dataclasses: FrameRange, FrameSchedule, WorkerTask/Result, RenderManifest
    frame_scheduler.py           # Stage 1-compatible frame schedule & contiguous worker partitioning
    server.py                    # Loopback HTTP server (127.0.0.1:0) with strict root containment
    browser.py                   # Hardened Headless Chrome + CDP capture + readiness checks
    render_worker.py             # Single-worker frame loop with guaranteed browser cleanup
    frame_validator.py           # Pillow-based completeness, decode, and dimension validator
    frame_renderer.py            # Orchestrator, atomic manifest writes, and failure semantics
```

Output layout:

```text
output/
  <lesson_id>/
    frames/
      frame_00000.jpg
      frame_00001.jpg
      ...
    logs/
      render.log
      worker_0.log
      worker_1.log
    render_manifest.json
```

## Deterministic Scheduling

For lesson duration `D` (seconds) and FPS `F`:

- `total_frames = round(D * F)`
- Rendered frame indices are `0 .. total_frames - 1`
- Frame `n` timestamp is `n / F`
- Timestamp `D` is not rendered unless explicitly part of the schedule

Scheduling reuses `compute_frame_schedule()` and `frame_index_to_time()` from `pipeline/validators.py`.

## Player Render Mode Contract (`?render=1`)

Because lessons use ES module importmaps (`/node_modules/...`) and `fetch('./lesson.config.json')`, the renderer serves the repository over a temporary loopback HTTP server (`127.0.0.1:<ephemeral-port>`) instead of `file://`.

When opened with `?render=1`, `lessons/pythagorean_theorem/index.html` + `player.js` and `demo/index.html` + `demo.js`:

1. Set `data-render-mode="true"` on `<html>` to hide interactive controls and make the stage fill `100vw × 100vh` without borders or padding.
2. Disable `autoResize` and pin `pixelRatio: 1` for deterministic viewport dimensions.
3. Capture runtime errors into `window.__SCENE_ERROR__` / `window.__SCENE_ERRORS__`.
4. Seek to `t = 0`, expose `window.renderAtTime(t)`, and set `window.__SCENE_READY__ = true`.

Interactive mode (without `?render=1`) is unchanged.

For each frame, the renderer invokes `window.renderAtTime(t)` via `execute_async_script`, awaits any returned Promise, waits for a `requestAnimationFrame` commit so both WebGL and DOM 2D overlays are flushed, and captures the viewport via CDP `Page.captureScreenshot` with `deviceScaleFactor: 1`.

## CLI Usage

```bash
# Default (lesson config FPS/resolution, 2 workers, JPEG quality 92)
python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json

# Custom resolution, FPS override, PNG output, and explicit output dir
python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json \
  --fps 24 --width 1280 --height 720 --workers 2 --format png --output-dir output

# Emit final render manifest JSON to stdout
python -m pipeline.render demo/demo.config.json --fps 1 --width 640 --height 360 --json
```

### Flags

| Flag | Default | Description |
| --- | --- | --- |
| `--output-dir` | `<repo>/output` | Root output directory (`<output-dir>/<lesson_id>/...`) |
| `--fps` | config `video.fps` | Override FPS (positive integer) |
| `--width` | config `video.width` | Override viewport width in pixels |
| `--height` | config `video.height` | Override viewport height in pixels |
| `--workers` | `2` | Parallel Headless Chrome worker count |
| `--timeout` | `30.0` | Scene readiness timeout in seconds |
| `--format` | `jpg` | Frame format: `jpg`, `jpeg`, or `png` |
| `--quality` | `92` | JPEG quality `1..100` (ignored for PNG) |
| `--player-html` | `index.html` | Lesson-relative HTML player path (traversal rejected) |
| `--chrome-binary` | auto | Optional explicit Chrome/Chromium executable path |
| `--json` | off | Print final manifest JSON to stdout |

## Failure Handling & Atomic Manifest

- Before rendering starts, stale `frame_*` files are cleared and `render_manifest.json` is atomically overwritten (same-directory temp file + `fsync` + `os.replace`) with `"status": "running"`.
- If any worker fails or crashes, the entire render is marked `"failed"` and exits non-zero.
- Frames captured before a failure and all logs are preserved for diagnosis.
- Post-render validation verifies exact expected frame count, zero unexpected files, nonzero file sizes, Pillow decode integrity, and exact `(width, height)` dimensions. Identical consecutive frames are allowed because educational scenes can be static.

## Testing

```bash
# Unit tests (no Chrome required)
python -m unittest discover -s tests -v

# Opt-in real Headless Chrome integration test
MATHPRO_RUN_BROWSER_TESTS=1 python -m unittest tests/test_render_browser_integration.py -v
```
