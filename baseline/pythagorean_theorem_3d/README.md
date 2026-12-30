# The Pythagorean Theorem – 3D Educational Animation (Three.js + GSAP + FFmpeg)

Improved source code for the 55-second 1920×1080 3D educational animation demonstrating the Pythagorean theorem ($a^2 + b^2 = c^2$).

## Project Structure

- `index.html` — Complete Three.js WebGL 3D scene, dual perspective/orthographic camera system, geometrically accurate 3-4-5 right triangle & outward-growing squares, 25 animated unit cubes (`9 + 16 = 25`), and 55-second GSAP master timeline.
- `package.json` — Node.js dependencies (`three`, `gsap`).
- `render_preview.py` — Captures a 3×3 keyframe contact sheet across all 5 scenes using headless Chromium + Selenium.
- `render_video.py` — Renders all 1,320 frames (55s @ 24 fps, 1920×1080) in parallel and encodes `output/pythagorean_theorem_3d.mp4` via FFmpeg (`libx264`, `crf 18`, `yuv420p`).
- `mux_narration.py` — Trims, aligns, loudness-normalizes (`-16 LUFS`), and muxes 5 scene-synced WAV voiceover clips from `./audio/` into `output/pythagorean_theorem_3d_narrated.mp4`.

## Quick Start

### 1. Install JavaScript dependencies
```bash
npm install
```

### 2. Install Python dependencies & system tools
Ensure **Google Chrome / Chromium**, **ChromeDriver**, and **FFmpeg** are installed on your system, then install the Python packages:
```bash
pip install selenium pillow pydub
```

### 3. Preview keyframes (fast check)
```bash
python3 render_preview.py
```
Outputs `output/pythagoras_preview_sheet.png`.

### 4. Render the full 1080p MP4 video
```bash
python3 render_video.py
```
Outputs `output/pythagorean_theorem_3d.mp4`.

### 5. (Optional) Add voiceover narration
Place your 5 WAV narration clips in `./audio/` (`scene1_intro.wav`, `scene2_triangle_v2.wav`, `scene3_squares_v2.wav`, `scene4_proof_v2.wav`, `scene5_theorem_v2.wav`) and run:
```bash
python3 mux_narration.py
```
Outputs `output/pythagorean_theorem_3d_narrated.mp4`.

### Tip: Scrubbing the animation live in a browser
Serve this folder with any static server (for example `npx serve .` or `python3 -m http.server 8000`), open `index.html`, and call `window.renderAtTime(seconds)` in the browser console (from `0` to `55`) or run `masterTl.play()` to preview in real time.


## Improvements in this revision

- The opening title and learning question appear earlier, reducing the visually
  quiet opening and giving viewers an immediate learning hook.
- The render script now fails clearly if the browser scene does not initialize.
- The render script verifies that every expected frame exists before encoding.
- Render dimensions, frame rate, duration, worker count, CRF and preset can be
  configured with environment variables.
- Temporary frames are retained when rendering or encoding fails, helping
  diagnose problems.
- The narration script validates required files, reports clip timing, warns
  about overlapping narration windows, and supports larger tempo adjustments
  using a chained FFmpeg `atempo` filter.

The archive does not include the original WAV narration clips. Place the five
named clips in `./audio/` before running `mux_narration.py`.
