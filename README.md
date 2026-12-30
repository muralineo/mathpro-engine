# Mathpro Animation Engine V1

Reusable educational animation production engine for **Mathpro** (Mathematics, Science, and Artificial Intelligence), built on Three.js, GSAP, Python, Selenium, Headless Chrome, and FFmpeg/FFprobe.

## Current Implementation Status

- **Stage 1 (Complete):** Project scaffold, untouched Pythagorean Theorem baseline (`baseline/pythagorean_theorem_3d/`), declarative lesson configuration format, JSON Schema (`schemas/lesson.schema.json`), configuration loader, timeline/asset/narration/subtitle validators, CLI validator, documentation, and unit tests.
- **Stage 1.1 (Complete):** Hardening update adding SHA-256 baseline integrity manifest (`baseline/pythagorean_theorem_3d.sha256.json`), lesson-directory path traversal protection (`PATH_TRAVERSAL`), per-scene component ID uniqueness (`DUPLICATE_COMPONENT_ID`), and animation target validation (`UNKNOWN_ANIMATION_TARGET`).
- **Stage 2 (Complete):** Core JS engine (`engine/core/`), Mathpro dark/light/Pythagorean theme system (`engine/styles/mathpro-theme.css`), 10 foundational reusable visual components (`engine/components/`), standalone interactive browser demo (`demo/`), automated JS unit tests (`tests/js/`), and architecture documentation (`docs/architecture.md`).
- **Stage 3 (Complete):** Reusable parametric math module (`engine/modules/math/` — `RightTriangle3D`, `GridSquare3D`, `UnitBlockTransfer3D`), minimal generic engine enhancements (`props.persist`/`persistUntil`, custom component lookup, generic `EquationRenderer` color tokens & `animate_counter`), complete 5-scene / 55-second Pythagorean Theorem migration (`lessons/pythagorean_theorem/`), interactive lesson browser player, and lesson regression tests.
- **Stage 4 (Pending):** Hardened rendering, audio mixing, subtitle generation, and FFprobe validation pipeline.
- **Stage 5 (Pending):** End-to-end smoke rendering, sample MP4, and final documentation.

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
