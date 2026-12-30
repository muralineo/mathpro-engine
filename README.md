# Mathpro Animation Engine V1

Reusable educational animation production engine for **Mathpro** (Mathematics, Science, and Artificial Intelligence), built on Three.js, GSAP, Python, Selenium, Headless Chrome, and FFmpeg/FFprobe.

## Current Implementation Status

- **Stage 1 (Complete):** Project scaffold, untouched Pythagorean Theorem baseline (`baseline/pythagorean_theorem_3d/`), declarative lesson configuration format, JSON Schema (`schemas/lesson.schema.json`), configuration loader, timeline/asset/narration/subtitle validators, CLI validator, documentation, and unit tests.
- **Stage 1.1 (Complete):** Hardening update adding SHA-256 baseline integrity manifest (`baseline/pythagorean_theorem_3d.sha256.json`), lesson-directory path traversal protection (`PATH_TRAVERSAL`), per-scene component ID uniqueness (`DUPLICATE_COMPONENT_ID`), and animation target validation (`UNKNOWN_ANIMATION_TARGET`).
- **Stage 2 (Pending):** Core JS Engine, Mathpro theme, and foundational reusable visual components.
- **Stage 3 (Pending):** Pythagorean Theorem migration & reusable examples.
- **Stage 4 (Pending):** Hardened rendering, audio mixing, subtitle generation, and FFprobe validation pipeline.
- **Stage 5 (Pending):** End-to-end smoke rendering, sample MP4, and final documentation.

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
