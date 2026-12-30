# Mathpro Animation Engine V1

Reusable educational animation production engine for **Mathpro** (Mathematics, Science, and Artificial Intelligence), built on Three.js, GSAP, Python, Selenium, Headless Chrome, and FFmpeg/FFprobe.

## Current Implementation Status

- **Stage 1 (Complete):** Project scaffold, untouched Pythagorean Theorem baseline (`baseline/pythagorean_theorem_3d/`), declarative lesson configuration format, JSON Schema (`schemas/lesson.schema.json`), configuration loader, timeline/asset/narration/subtitle validators, CLI validator, documentation, and unit tests.
- **Stage 1.1 (Complete):** Hardening update adding SHA-256 baseline integrity manifest (`baseline/pythagorean_theorem_3d.sha256.json`), lesson-directory path traversal protection (`PATH_TRAVERSAL`), per-scene component ID uniqueness (`DUPLICATE_COMPONENT_ID`), and animation target validation (`UNKNOWN_ANIMATION_TARGET`).
- **Stage 2 (Complete):** Core JS engine (`engine/core/`), Mathpro dark/light/Pythagorean theme system (`engine/styles/mathpro-theme.css`), 10 foundational reusable visual components (`engine/components/`), standalone interactive browser demo (`demo/`), automated JS unit tests (`tests/js/`), and architecture documentation (`docs/architecture.md`).
- **Stage 3 (Complete):** Reusable parametric math module (`engine/modules/math/` — `RightTriangle3D`, `GridSquare3D`, `UnitBlockTransfer3D`), minimal generic engine enhancements (`props.persist`/`persistUntil`, custom component lookup, generic `EquationRenderer` color tokens & `animate_counter`), complete 5-scene / 55-second Pythagorean Theorem migration (`lessons/pythagorean_theorem/`), interactive lesson browser player, and lesson regression tests.
- **Stage 4.1 (Complete):** Reusable Python deterministic frame rendering pipeline (`pipeline/render.py`, `pipeline/renderer/`) using Selenium + Headless Chrome, loopback asset server with root containment, parallel non-overlapping workers, Pillow frame validation, atomic `render_manifest.json`, unit tests, and opt-in real-browser integration test.
- **Stage 4.2 (Complete):** FFmpeg MP4 video assembly and FFprobe output validation (`pipeline/assemble.py`, `pipeline/video/`), atomic temporary MP4 promotion, existing-output preservation, atomic `video_manifest.json`, opt-in `--assemble`/`--assemble-only`/`--validate-video` flags on `pipeline.render`, unit tests, and auto-gated real FFmpeg integration test.
- **Stage 4.3.1 (Complete):** Narration audio integration (`pipeline/video/narration.py`), sample-accurate placement and deterministic overlap mixing via FFmpeg without time-stretching, lesson-config AAC encoding (`video.audioCodec`, `video.audioSampleRate`, `video.audioBitrate`), extended FFprobe audio checks, `--silent`/`--require-narration` CLI options, and unit + real-FFmpeg integration tests.
- **Stage 4.3.2 (Complete):** Optional BGM and SFX configuration and deterministic 3-bus mixing (`pipeline/video/audio_tracks.py`) with independent volume (`volume`/`volumeDb`), looping/trimming, fades, concurrency-bounded sub-bus headroom, transparent multi-bus peak limiting (`alimiter`), manifest `bgm`/`sfx`/`audio_mix` sections, and unit + real-FFmpeg integration tests.
- **Stage 4.3.3 (Complete):** Deterministic BGM ducking (`volume` envelope automation from merged narration intervals), two-pass EBU R128 `loudnorm` loudness normalization with 192 kHz resampling safeguard, post-encode `ebur128=peak=true+sample` + float32 clipping quality measurement (`pipeline/video/audio_quality.py`), manifest `audio_ducking`/`audio_normalization`/`audio_quality` sections, and unit + real-FFmpeg integration tests.
- **Stage 4.3.4+ (Pending):** Subtitle generation and burn-in.
- **Stage 5 (Pending):** End-to-end smoke rendering, sample MP4, and final documentation.

## Stage 4.2 Quick Start

Assemble a validated Stage 4.1 frame sequence into a verified MP4:
```bash
python -m pipeline.assemble output/pythagorean-theorem-3d
python -m pipeline.assemble output/pythagorean-theorem-3d --validate-only
```

See [docs/video_assembly.md](docs/video_assembly.md) for FFmpeg/FFprobe setup, encoding options, and `video_manifest.json` details.

## Stage 4.1 Quick Start

Render deterministic frame sequences with Headless Chrome:
```bash
python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json --fps 24 --width 1280 --height 720 --workers 2
```

See [docs/rendering.md](docs/rendering.md) for the Stage 4.1 architecture, CLI options, and `?render=1` player contract.

## Stage 3 Quick Start

Preview the migrated Pythagorean Theorem 3D lesson interactively in your browser:
```bash
npm run demo
# Open http://127.0.0.1:4173/lessons/pythagorean_theorem/index.html
```

## Stage 2 Quick Start

Install JS dependencies (`three`, `gsap`):
```bash
npm install
```

Run the JS engine, component, and deterministic seeking tests:
```bash
npm test
```

Launch the standalone interactive browser demo:
```bash
npm run demo
# Open http://127.0.0.1:4173/demo/index.html
```

See [docs/architecture.md](docs/architecture.md) for the Stage 2 core engine and component reference.

## Stage 1 Quick Start

Install Python dependencies (if not already installed):
```bash
pip install -r requirements.txt
```

Validate the Pythagorean Theorem lesson configuration:
```bash
python3 -m pipeline.validate lessons/pythagorean_theorem/lesson.config.json
```

Run the Stage 1 unit test suite:
```bash
python3 -m unittest discover -s tests -v
```

See [docs/configuration.md](docs/configuration.md) for the full lesson configuration reference.
