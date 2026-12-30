# Mathpro Animation Engine V1 — Stage 2 Architecture

This document describes the reusable JavaScript animation engine introduced in **Stage 2** (`engine/`).

---

## 1. Design Principles

- **Zero extra runtime dependencies:** Uses `three` (`^0.188.0`) and `gsap` (`^3.15.1`) already declared in `package.json`, native ES modules, browser `<script type="importmap">`, and Node.js built-in `node:test`.
- **Declarative config-driven scenes:** Driven by the Stage 1/1.1 `lesson.config.json` schema (`schemaVersion: "1.0"`).
- **Deterministic bidirectional seeking:** Every component stores plain-JS `this.state`. A single paused master GSAP timeline tweens `state` objects. Seeking forward, backward, or repeatedly to any timestamp produces identical camera state, projection matrices, scene visibility, transitions, and component states.
- **Strict 2D / 3D layer separation:** WebGL renders inside `.mp-webgl-layer`, vignette sits in `.mp-vignette`, and HTML/CSS/SVG overlays render inside `.mp-overlay-layer` with per-scene `.mp-scene-overlay` containers.
- **Extensible without modifying core code:** New visual components register via `ComponentRegistry.register()`, and new animation behaviors register via `AnimationManager.register()`.

### Camera Perspective-to-Orthographic Blend Strategy

`CameraManager` uses **distance-normalized homogeneous projection interpolation**:

```js
ae[i] = pe[i] * (1 - blend) + (oe[i] * dist) * blend
```

Because scaling an orthographic projection matrix by a positive scalar (`dist`, the camera-to-target distance) represents the exact same projection in homogeneous coordinates, this keeps `M[0]` and `M[5]` constant at the target plane, preserves exact `[-1, 1]` near/far clipping and monotonic depth, avoids the determinant collapse caused by raw unnormalized element blending, and achieves smooth perspective-to-orthographic flattening across `blend ∈ [0, 1]`.

**Trade-off:** Objects far in front of or behind the target plane shift nonlinearly in `1/w` depth space during mid-blend (`0 < blend < 1`), which is expected for any single-matrix perspective↔orthographic morph. Exact endpoints (`blend = 0` / `blend = 1`) copy the pure perspective or orthographic projection matrices directly.

### Shared Resource Ownership

`disposeObject3D()` skips disposing any Three.js geometry, material, or texture flagged with `userData.shared = true`. Resources loaded via `AssetManager` are automatically marked shared and remain owned by `AssetManager` until evicted or `AssetManager.dispose()` is called.

---

## 2. Core Modules (`engine/core/`)

| Module | Responsibility |
| :--- | :--- |
| `MathproEngine.js` | Lifecycle orchestrator, Three.js renderer/scene/lights, layer mounting, responsive resize, public API (`init`, `loadConfig`, `play`, `pause`, `restart`, `seek`, `seekFrame`, `setTheme`, `getStateSnapshot`, `dispose`). |
| `ConfigurationManager.js` | Normalizes and validates declarative lesson configs at runtime, including duplicate component IDs, unknown animation targets, scene overlaps, and safe relative paths. |
| `ThemeManager.js` | Manages built-in dark (`mathpro-default`, `pythagorean-classic`), light (`mathpro-light`), and custom themes; syncs CSS custom properties and Three.js background/fog/lighting. |
| `CameraManager.js` | Dual `PerspectiveCamera` / `OrthographicCamera` with smooth projection matrix blending (`orthoBlend` in `[0, 1]`), GSAP keyframe scheduling, and `projectToScreen()`. |
| `AssetManager.js` | Lesson-relative path validation, loader dispatch (`data`, `svg`, `image`, `texture`, custom), caching, and resource disposal. |
| `ComponentRegistry.js` | Extensible factory mapping component `type` strings to classes, invoking `validateProps()` prior to instantiation. |
| `AnimationManager.js` | Unified GSAP animation registry (`fade_in`, `fade_out`, `fade_up_in`, `fade_up_out`, `fade_down_in`, `fade_down_out`, `scale_in`, `scale_out`, `draw_edges`, `move`, `rotate`, `reveal`, `radial_reveal`, `reveal_steps`, `pulse`). |
| `TimelineManager.js` | Paused master `gsap.timeline`, deterministic frame-to-time math, `finalize()` lock, `play`/`pause`/`restart`/`seek`/`seekFrame`, and listener hooks. |
| `SceneManager.js` | Builds per-scene `THREE.Group` + `.mp-scene-overlay` containers, instantiates components, schedules camera & component animations, and applies `none`, `fade`, `wipe`, and `camera_bridge` transitions. |

---

## 3. Component Lifecycle (`engine/components/BaseComponent.js`)

Every visual component implements:
1. `create(context)` — Builds Three.js `object3D` and/or DOM `element`.
2. `update(context)` — Applies `this.state` deterministically to scene/DOM objects.
3. `animate(timeline, spec, absStart, animationManager)` — Schedules animations onto the master GSAP timeline.
4. `seek(localTime, context)` — Per-timestamp deterministic hook.
5. `dispose()` — Disposes Three.js geometries/materials/textures and removes DOM nodes.

### Foundational Reusable Components

| Type | Class | Highlights |
| :--- | :--- | :--- |
| `animated_title` | `AnimatedTitle` | Eyebrow, title, subtitle, gradient accent rule, alignment options. |
| `typography_overlay` | `TypographyOverlay` | `caption-bar`, `bottom-banner`, `callout`, and `floating` overlays. |
| `equation_renderer` | `EquationRenderer` | Safe math formatting (`^`, `_`, `\frac{a}{b}`) with progressive `reveal_steps`. |
| `geometric_shape` | `GeometricShape` | `box`, `sphere`, `cylinder`, `cone`, `torus`, `plane`, `polygon`, `prism`, `line_segment` with animated wireframe edges. |
| `graph_chart` | `GraphChart` | `function` (`sin`, `cos`, `quadratic`, `linear`, `gaussian`, `exp`, custom points), `bar`, and `scatter` charts. |
| `diagram` | `Diagram` | Node-and-edge schematics in `2d` SVG or `3d` Three.js layout. |
| `object_3d` | `Object3D` | `radial_shader_grid` (GLSL anti-aliased grid), `coordinate_grid`, `axes`, `floor`, deterministic `point_cloud`, `group`. |
| `arrow_annotation` | `ArrowAnnotation` | Straight or curved 3D vector arrows with cone arrowhead and `draw_edges`. |
| `label_3d` | `Label3D` | 3D world-anchor labels projected into the 2D overlay (`pill`, `angle-badge`, `card`, `plain`). |
| `progress_indicator` | `ProgressIndicator` | `chip`, `bar`, and `steps` indicators synced to timeline state. |

### Registering a Custom Component

```js
import { MathproEngine, BaseComponent } from './engine/index.js';

class VectorField extends BaseComponent {
  static componentType = 'vector_field';
  create(context) {
    super.create(context);
    // Build Three.js Group on this.object3D
    return this;
  }
  update() {
    this.applyTransformToObject3D();
  }
}

const engine = new MathproEngine({ container });
engine.componentRegistry.register('vector_field', VectorField);
```

---

## 4. Running the Standalone Demo & Tests

```bash
npm install     # Installs three and gsap
npm test        # Runs automated Node.js engine/component/seek tests
npm run demo    # Serves http://127.0.0.1:4173/demo/index.html
```

Stage 1/1.1 Python tests continue to run unchanged:

```bash
python -m unittest discover -s tests -v
python -m pipeline.validate demo/demo.config.json
python -m pipeline.validate lessons/pythagorean_theorem/lesson.config.json
```

---

## 5. Stage 3 Reusable Math Module & Enhancements

### Parametric Math Components (`engine/modules/math/`)
Registered via `registerMathComponents(engine.componentRegistry, engine.animationManager)` and referenced in declarative configs with `"type": "custom"` and `"props": { "component": "<name>", ... }` (preserving Stage 1 JSON Schema compatibility):

- **`RightTriangle3D` (`right_triangle_3d`)** — Supports arbitrary positive legs `(a, b)`, computes exact `c = hypot(a, b)` and `hypAngle = -atan2(a, b)`, renders beveled interior slab, 3 pivoted color-coded edge bars, vertex pins, and a gold `90°` marker.
- **`GridSquare3D` (`grid_square_3d`)** — Parametric `side × side` translucent clearcoat square with 4-bar glowing border, internal `divisions × divisions` unit gridlines, and hinged outward extrusion along `-x`, `+x`, `-z`, or `+z`.
- **`UnitBlockTransfer3D` (`unit_block_transfer_3d`)** — Discrete unit-cube rearrangement proof strictly validated for **positive integer Pythagorean triples** (`a, b, c ∈ Z⁺` with `a² + b² = c²`). Uses `computePythagoreanUnitSlots(a, b, c)` to tile `b²` green and `a²` blue blocks into Square C's `c × c` rotated lattice with zero overlap. Arbitrary non-integer triangles are rejected with `ComponentConfigError`.

### Generic Engine Enhancements (Zero Pythagorean Hardcoding)
- **Cross-scene persistence (`SceneManager.js`):** Components with `props.persist: true` or `props.persistUntil: "<sceneId>"` mount into a shared persistent 3D group / 2D overlay layer, remain visible only inside `[ownerScene.start, persistEnd]` (hiding on interior gaps or backward seeks prior to `ownerScene.start`), and dispose cleanly with their owning scene.
- **Generic equation color tokens & counter (`EquationRenderer.js`, `AnimationManager.js`):** Safe `{colorKey:text}` tokens render `<span class="mp-hl-colorKey">text</span>`, and `animate_counter` deterministically tweens `state.counterValue` for `{{counter}}` templates and `counterSubtitles`.
- **Pre-finalize lesson hook (`MathproEngine.loadConfig`):** Optional `onBeforeFinalize(timeline, engine)` lets lesson `sceneEntry` modules schedule cross-scene choreography deterministically inside the engine's atomic load/rollback lifecycle.
