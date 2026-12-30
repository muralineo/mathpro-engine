/**
 * Stage 3 — Pythagorean Theorem Lesson & Math Module Regression Tests.
 *
 * Covers:
 *  - RightTriangle3D parametric geometry (3-4-5, 5-12-13), right-angle marker, invalid props, disposal
 *  - GridSquare3D parametric dimensions, outward extrusion, orientation, theme switch, invalid props, disposal
 *  - UnitBlockTransfer3D integer Pythagorean triple validation, exact 25 cube coordinates, zero overlap
 *  - Cross-scene persistence (`persist` / `persistUntil`) forward/backward seeking & gaps
 *  - EquationRenderer generic color tokens & deterministic `animate_counter`
 *  - Full 5-scene, 55s Pythagorean lesson integration, deterministic seeking, themes & disposal
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import gsap from 'gsap';

import {
  MathproEngine,
  ThemeManager,
  CameraManager,
  ComponentRegistry,
  ComponentConfigError,
  AnimationManager,
  EquationRenderer
} from '../../engine/index.js';
import { formatMathExpression } from '../../engine/components/EquationRenderer.js';
import {
  RightTriangle3D,
  GridSquare3D,
  UnitBlockTransfer3D,
  computePythagoreanUnitSlots,
  registerMathComponents
} from '../../engine/modules/math/index.js';
import { buildLessonScene } from '../../lessons/pythagorean_theorem/scene.js';
import {
  MockElement,
  createMockDocument,
  createMockWindow,
  createMockRenderer
} from './helpers/mockDom.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const PYTH_CONFIG = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, '../../lessons/pythagorean_theorem/lesson.config.json'), 'utf8')
);

function makeEngine(overrides = {}) {
  const container = new MockElement('div');
  const document = createMockDocument();
  const window = createMockWindow();
  const renderer = createMockRenderer();
  const engine = new MathproEngine({
    container,
    document,
    window,
    renderer,
    width: 1920,
    height: 1080,
    autoResize: false,
    ...overrides
  });
  return { engine, container, document, window, renderer };
}

test('RightTriangle3D supports parametric legs, accurate hypotenuse, invalid props, and disposal', () => {
  const ctx = { themeManager: new ThemeManager('pythagorean-classic') };

  const tri345 = new RightTriangle3D({ id: 't1', type: 'custom', props: { a: 3, b: 4 } }, ctx).create(ctx);
  const m1 = tri345.getGeometryMetrics();
  assert.equal(m1.a, 3);
  assert.equal(m1.b, 4);
  assert.equal(m1.c, 5);
  assert.ok(Math.abs(m1.hypAngle - -Math.atan2(3, 4)) < 1e-12);
  assert.equal(m1.a * m1.a + m1.b * m1.b, m1.c * m1.c);
  tri345.dispose();
  assert.equal(tri345.disposed, true);
  assert.equal(tri345.object3D, null);

  const tri512 = new RightTriangle3D({ id: 't2', type: 'custom', props: { a: 5, b: 12 } }, ctx).create(ctx);
  assert.equal(tri512.getGeometryMetrics().c, 13);
  tri512.dispose();

  const reg = new ComponentRegistry();
  registerMathComponents(reg);
  assert.throws(() => reg.create({ id: 'bad', type: 'right_triangle_3d', props: { a: 0, b: 4 } }), ComponentConfigError);
  assert.throws(() => reg.create({ id: 'bad', type: 'right_triangle_3d', props: { a: 3, b: -2 } }), ComponentConfigError);
});

test('GridSquare3D builds parametric squares with outward extrusion, theme switching, and disposal', () => {
  const tm = new ThemeManager('pythagorean-classic');
  const ctx = { themeManager: tm };

  const sq = new GridSquare3D(
    { id: 'sqC', type: 'custom', props: { side: 5, divisions: 5, color: 'orange', extrudeAxis: '-z', rotationY: -Math.atan2(3, 4) } },
    ctx
  ).create(ctx);

  sq.state.extrudeProgress = 0;
  sq.update(ctx);
  assert.equal(sq.object3D.visible, false);

  sq.state.extrudeProgress = 0.5;
  sq.update(ctx);
  assert.equal(sq.object3D.visible, true);
  assert.ok(Math.abs(sq.object3D.scale.z - 0.5) < 1e-6);

  sq.state.extrudeProgress = 1;
  sq.update(ctx);
  assert.ok(Math.abs(sq.object3D.scale.z - 1) < 1e-6);

  tm.setTheme('mathpro-light');
  sq.applyTheme(tm.getCurrentTheme(), tm);
  assert.equal(`#${sq.gridLineMat.color.getHexString()}`, '#0f172a');

  sq.dispose();
  assert.equal(sq.disposed, true);
  assert.equal(sq.object3D, null);

  assert.throws(() => GridSquare3D.validateProps({ side: -3 }, { id: 'bad' }), ComponentConfigError);
  assert.throws(() => GridSquare3D.validateProps({ side: 3, extrudeAxis: 'diagonal' }, { id: 'bad' }), ComponentConfigError);
  assert.throws(() => GridSquare3D.validateProps({ side: 3, divisions: 1.5 }, { id: 'bad' }), ComponentConfigError);
});

test('UnitBlockTransfer3D enforces integer Pythagorean triples and places all 25 cubes with zero overlap', () => {
  // Reject non-integer and non-Pythagorean triples
  assert.throws(() => computePythagoreanUnitSlots(1.5, 2, 2.5), ComponentConfigError);
  assert.throws(() => computePythagoreanUnitSlots(3, 4, 6), ComponentConfigError);
  assert.throws(() => computePythagoreanUnitSlots(0, 4, 4), ComponentConfigError);

  const layout = computePythagoreanUnitSlots(3, 4, 5);
  assert.equal(layout.blueBlocks.length, 9);
  assert.equal(layout.greenBlocks.length, 16);

  const all = [...layout.greenBlocks, ...layout.blueBlocks];
  assert.equal(all.length, 25);

  // Every (i, j) slot in the 5×5 lattice must appear exactly once
  const seenSlots = new Set(all.map((b) => `${b.i},${b.j}`));
  assert.equal(seenSlots.size, 25);
  for (let i = 0; i < 5; i += 1) {
    for (let j = 0; j < 5; j += 1) {
      assert.ok(seenSlots.has(`${i},${j}`), `Missing lattice slot (${i},${j})`);
    }
  }

  // Exact pairwise zero-overlap check (unit spacing = 1.0 > cubeSize = 0.88)
  for (let p = 0; p < all.length; p += 1) {
    for (let q = p + 1; q < all.length; q += 1) {
      const dist = Math.hypot(all[p].tx - all[q].tx, all[p].tz - all[q].tz);
      assert.ok(dist >= 0.999, `Blocks ${p} and ${q} overlap (dist=${dist})`);
    }
  }

  // Component lifecycle + landed positions match exact targets
  const ctx = { themeManager: new ThemeManager('pythagorean-classic') };
  const comp = new UnitBlockTransfer3D({ id: 'u25', type: 'custom', props: { a: 3, b: 4, c: 5 } }, ctx).create(ctx);
  comp.state.spawnProgress = 1;
  comp.state.transferGreen = 1;
  comp.state.transferBlue = 1;
  comp.state.dissolveProgress = 0;
  comp.update(ctx);
  assert.equal(comp.greenBlocks[0].mesh.visible, true);
  assert.ok(Math.abs(comp.greenBlocks[0].mesh.position.x - layout.greenBlocks[0].tx) < 1e-6);
  assert.ok(Math.abs(comp.greenBlocks[0].mesh.position.z - layout.greenBlocks[0].tz) < 1e-6);
  assert.ok(Math.abs(comp.blueBlocks[8].mesh.position.x - layout.blueBlocks[8].tx) < 1e-6);

  // Full dissolve hides all blocks cleanly
  comp.state.dissolveProgress = 1;
  comp.update(ctx);
  assert.equal(comp.blueBlocks[0].mesh.visible, false);
  comp.dispose();
  assert.equal(comp.object3D, null);
});

test('EquationRenderer supports generic color tokens and deterministic animate_counter', () => {
  assert.equal(
    formatMathExpression('{blue:a}^2 + {green:b}^2 = {orange:c}^2'),
    '<span class="mp-hl-blue">a</span><sup>2</sup> + <span class="mp-hl-green">b</span><sup>2</sup> = <span class="mp-hl-orange">c</span><sup>2</sup>'
  );
  // Safe against XSS inside token text
  assert.equal(
    formatMathExpression('{blue:<script>}'),
    '<span class="mp-hl-blue">&lt;script&gt;</span>'
  );

  const ctx = { documentRef: createMockDocument(), themeManager: new ThemeManager('mathpro-default') };
  const eq = new EquationRenderer(
    {
      id: 'cnt',
      type: 'equation_renderer',
      props: {
        expression: 'Total = {orange:{{counter}}}',
        counterZeroText: '?',
        counterSubtitles: [
          { max: 0, text: 'Waiting' },
          { max: 24, text: 'Progress: {{counter}}/25' },
          { max: 99, text: 'Complete: {{counter}}!' }
        ]
      }
    },
    ctx
  ).create(ctx);

  const am = new AnimationManager();
  const tl = gsap.timeline({ paused: true });
  am.schedule(tl, eq, { target: 'cnt', type: 'animate_counter', duration: 2, ease: 'none', params: { from: 0, to: 25 } }, 0);
  tl.progress(1, true).progress(0, true);

  tl.seek(0, false);
  eq.update(ctx);
  assert.ok(eq._mainEl.innerHTML.includes('>?</'));
  assert.equal(eq._subtitleEl.textContent, 'Waiting');

  tl.seek(1.0, false);
  eq.update(ctx);
  assert.ok(eq._mainEl.innerHTML.includes('>13<') || eq._mainEl.innerHTML.includes('>12<'));
  assert.ok(eq._subtitleEl.textContent.startsWith('Progress: '));

  tl.seek(2.0, false);
  eq.update(ctx);
  assert.ok(eq._mainEl.innerHTML.includes('>25<'));
  assert.equal(eq._subtitleEl.textContent, 'Complete: 25!');

  // Backward seek restores '?' and 'Waiting'
  tl.seek(0, false);
  eq.update(ctx);
  assert.ok(eq._mainEl.innerHTML.includes('>?</'));
  assert.equal(eq._subtitleEl.textContent, 'Waiting');

  eq.dispose();
  tl.kill();
});

test('SceneManager cross-scene persistence handles forward/backward seeks, gaps, and disposal', async () => {
  const { engine } = makeEngine();
  registerMathComponents(engine.componentRegistry, engine.animationManager);

  const cfg = {
    schemaVersion: '1.0',
    id: 'persist-test',
    title: 'Persist Test',
    subject: 'mathematics',
    video: { width: 1280, height: 720, fps: 30, duration: 12 },
    scenes: [
      {
        id: 's1',
        start: 0,
        duration: 3,
        components: [
          { id: 'tri', type: 'custom', props: { component: 'right_triangle_3d', a: 3, b: 4, persist: true, initialDrawProgress: 1 } }
        ]
      },
      {
        id: 's2',
        start: 3,
        duration: 3,
        components: [
          { id: 'sq', type: 'custom', props: { component: 'grid_square_3d', side: 3, persistUntil: 's2', initialExtrudeProgress: 1 } }
        ]
      },
      { id: 's3', start: 8, duration: 4, components: [] }
    ]
  };
  await engine.loadConfig(cfg);

  // At t=1 (s1): tri visible, future sq hidden
  engine.seek(1);
  assert.equal(engine.sceneManager.getComponent('s1', 'tri').object3D.visible, true);
  assert.equal(engine.sceneManager.getComponent('s2', 'sq').object3D.visible, false);

  // At t=4.5 (s2): both tri and sq visible
  engine.seek(4.5);
  assert.equal(engine.sceneManager.getComponent('s1', 'tri').object3D.visible, true);
  assert.equal(engine.sceneManager.getComponent('s2', 'sq').object3D.visible, true);

  // At t=7 (interior gap): persistent group hidden
  engine.seek(7);
  assert.equal(engine.sceneManager.activeSceneId, null);
  assert.equal(engine.sceneManager.persistentGroup.visible, false);

  // At t=9 (s3): tri still visible (persist: true), sq hidden (persistUntil: 's2')
  engine.seek(9);
  assert.equal(engine.sceneManager.persistentGroup.visible, true);
  assert.equal(engine.sceneManager.getComponent('s1', 'tri').object3D.visible, true);
  assert.equal(engine.sceneManager.getComponent('s2', 'sq').object3D.visible, false);

  // Backward seek to s1 hides sq again
  engine.seek(1);
  assert.equal(engine.sceneManager.getComponent('s2', 'sq').object3D.visible, false);

  engine.dispose();
  assert.equal(engine.sceneManager, null);
});

test('Full Pythagorean Theorem 5-scene lesson loads, seeks deterministically, switches themes, and disposes cleanly', async () => {
  const { engine, container } = makeEngine();
  await buildLessonScene(engine, PYTH_CONFIG);

  assert.equal(engine.config.id, 'pythagorean-theorem-3d');
  assert.equal(engine.sceneManager.scenes.length, 5);
  assert.equal(engine.timelineManager.duration, 55.0);
  assert.equal(engine.timelineManager.totalFrames, 1650);

  // Verify equation content in Scene 5
  const panel = engine.sceneManager.getComponent('scene5_theorem', 'theorem-panel');
  assert.ok(panel.props.formula.includes('{blue:a}^2'));
  assert.ok(panel.props.formula.includes('{green:b}^2'));
  assert.ok(panel.props.formula.includes('{orange:c}^2'));
  assert.deepEqual(panel.props.steps, [
    '{blue:3}^2 + {green:4}^2 = {orange:5}^2',
    '{blue:9} + {green:16} = {orange:25}'
  ]);

  // All keyframe timestamps must reproduce identical JSON-serializable state forward, backward, and scrambled
  const timestamps = [0, 4.5, 12.5, 19.0, 25.0, 27.5, 33.2, 39.2, 41.8, 53.0, 55.0];
  const forward = new Map();
  for (const t of timestamps) {
    engine.seek(t);
    const snap = engine.getStateSnapshot();
    assert.doesNotThrow(() => JSON.stringify(snap));
    forward.set(t, snap);
  }

  // Verify key scene states
  assert.equal(forward.get(4.5).activeSceneId, 'scene1_intro');
  assert.equal(forward.get(12.5).activeSceneId, 'scene2_triangle');
  assert.equal(forward.get(25.0).activeSceneId, 'scene3_squares');
  assert.equal(forward.get(39.2).activeSceneId, 'scene4_proof');
  assert.ok(forward.get(41.8).camera.orthoBlend > 0.99);
  assert.equal(forward.get(53.0).activeSceneId, 'scene5_theorem');
  assert.ok(forward.get(53.0).camera.orthoBlend < 0.01);

  // Backward pass matches bit-for-bit
  for (const t of [...timestamps].reverse()) {
    engine.seek(t);
    assert.deepEqual(engine.getStateSnapshot(), forward.get(t), `Backward seek mismatch at t=${t}`);
  }

  // Theme switching across dark, Pythagorean classic, and light
  engine.setTheme('mathpro-light');
  assert.equal(engine.themeManager.getCurrentTheme().mode, 'light');
  assert.equal(`#${engine.scene.background.getHexString()}`, '#eef2f7');
  engine.setTheme('pythagorean-classic');
  assert.equal(`#${engine.scene.background.getHexString()}`, '#040b18');

  engine.dispose();
  assert.equal(container.children.length, 0);
});

test('Scene 4 HUD separates block-transfer progress from final 9 + 16 = 25 equality and matches landed meshes', async () => {
  const { engine } = makeEngine();
  await buildLessonScene(engine, PYTH_CONFIG);

  const cubes = engine.sceneManager.getComponent('scene4_proof', 'unit-cubes-25');
  const hud = engine.sceneManager.getComponent('scene4_proof', 'scene4-hud');

  const countPhysicallyLanded = () => {
    let green = 0;
    let blue = 0;
    if (cubes.state.spawnProgress > 0.001) {
      for (const b of cubes.greenBlocks) {
        if (Math.hypot(b.mesh.position.x - b.tx, b.mesh.position.z - b.tz) < 1e-4) green += 1;
      }
      for (const b of cubes.blueBlocks) {
        if (Math.hypot(b.mesh.position.x - b.tx, b.mesh.position.z - b.tz) < 1e-4) blue += 1;
      }
    }
    return { green, blue, total: green + blue };
  };

  // Sample across Scene 4 before transfer, during green transfer, during blue transfer, and after completion
  const sampleTimes = [31.5, 34.5, 36.0, 37.2, 39.2, 40.6, 41.8];
  const seenAt = new Map();

  for (const t of sampleTimes) {
    engine.seek(t);
    const actual = countPhysicallyLanded();
    const reported = cubes.getLandedCounts();
    assert.deepEqual(
      { green: reported.green, blue: reported.blue, total: reported.total },
      actual,
      `Landed count mismatch at t=${t}`
    );

    const html = hud._mainEl.innerHTML;
    const plain = html.replace(/<[^>]+>/g, '');
    const sub = hud._subtitleEl.textContent || hud._subtitleEl.innerHTML;
    const subPlain = sub.replace(/<[^>]+>/g, '');
    seenAt.set(t, { total: actual.total, html, plain, sub, subPlain });

    if (actual.total < 25) {
      assert.equal(plain, `${actual.total} / 25 blocks placed`, `Expected exact progress text at t=${t}`);
      assert.ok(!plain.includes('='), `False equality displayed before 25/25 at t=${t}: ${plain}`);
      if (actual.total === 0) {
        assert.ok(subPlain.includes('Ready: 0/16 green + 0/9 blue'), `Expected ready subtitle at t=${t}: ${subPlain}`);
      } else {
        assert.ok(
          subPlain.includes(`Placed: ${actual.green}/16 green + ${actual.blue}/9 blue`),
          `Expected exact green/blue breakdown at t=${t}: ${subPlain}`
        );
      }
    } else {
      assert.equal(plain, '9 + 16 = 25', `Expected final equality at t=${t}: ${plain}`);
      assert.ok(subPlain.includes('Exact match: 9 cm² + 16 cm² = 25 cm²'), `Expected final match subtitle at t=${t}: ${subPlain}`);
    }
  }

  // Explicitly confirm completion before Scene 5 (t=43.0)
  assert.equal(seenAt.get(41.8).total, 25);
  assert.equal(seenAt.get(40.6).total, 25);
  assert.ok(seenAt.get(39.2).total > 16 && seenAt.get(39.2).total < 25, `Expected mid-blue transfer at 39.2s, got ${seenAt.get(39.2).total}`);

  // Backward seek from 41.8s -> 39.2s -> 36.0s -> 31.5s restores exact progress text & hides final equality
  for (const t of [41.8, 39.2, 36.0, 31.5]) {
    engine.seek(t);
    assert.equal(hud._mainEl.innerHTML, seenAt.get(t).html, `Backward seek HUD mismatch at t=${t}`);
    assert.equal(hud._subtitleEl.textContent || hud._subtitleEl.innerHTML, seenAt.get(t).sub);
  }

  engine.dispose();
});

test('Direct cross-scene seek (4.5 -> 41.8 -> 4.5) resets inactive scene4-hud counterValue deterministically', async () => {
  const { engine } = makeEngine();
  await buildLessonScene(engine, PYTH_CONFIG);

  engine.seek(0);
  engine.seek(4.5);
  const snapA = engine.getStateSnapshot();
  assert.equal(engine.sceneManager.getComponent('scene4_proof', 'scene4-hud').state.counterValue, 0);

  engine.seek(41.8);
  assert.equal(engine.sceneManager.getComponent('scene4_proof', 'scene4-hud').state.counterValue, 25);

  // Direct jump back to Scene 1 without passing through any earlier Scene 4 frame
  engine.seek(4.5);
  const snapB = engine.getStateSnapshot();
  assert.equal(engine.sceneManager.getComponent('scene4_proof', 'scene4-hud').state.counterValue, 0);
  assert.deepEqual(snapB, snapA);

  // Transfer-completion contract: getLandedCounts() stays 25 after Scene 5 dissolves meshes
  engine.seek(46.0);
  const cubes = engine.sceneManager.getComponent('scene4_proof', 'unit-cubes-25');
  assert.equal(cubes.state.dissolveProgress, 1);
  assert.equal(cubes.greenBlocks[0].mesh.visible, false);
  assert.deepEqual(cubes.getLandedCounts(), {
    green: 16,
    blue: 9,
    total: 25,
    greenTotal: 16,
    blueTotal: 9,
    totalExpected: 25
  });

  engine.dispose();
});

test('Block landing boundary timestamps transition counts and final equality exactly on landing frames', async () => {
  const { engine } = makeEngine();
  await buildLessonScene(engine, PYTH_CONFIG);

  const cubes = engine.sceneManager.getComponent('scene4_proof', 'unit-cubes-25');
  const hud = engine.sceneManager.getComponent('scene4_proof', 'scene4-hud');
  const plain = () => hud._mainEl.innerHTML.replace(/<[^>]+>/g, '');

  const cases = [
    { t: 35.29, green: 0, blue: 0, total: 0, text: '0 / 25 blocks placed' },
    { t: 35.30, green: 1, blue: 0, total: 1, text: '1 / 25 blocks placed' },
    { t: 37.20, green: 16, blue: 0, total: 16, text: '16 / 25 blocks placed' },
    { t: 38.86, green: 16, blue: 0, total: 16, text: '16 / 25 blocks placed' },
    { t: 38.87, green: 16, blue: 1, total: 17, text: '17 / 25 blocks placed' },
    { t: 40.59, green: 16, blue: 8, total: 24, text: '24 / 25 blocks placed' },
    { t: 40.60, green: 16, blue: 9, total: 25, text: '9 + 16 = 25' }
  ];

  for (const c of cases) {
    engine.seek(c.t);
    const counts = cubes.getLandedCounts();
    assert.deepEqual(
      { green: counts.green, blue: counts.blue, total: counts.total },
      { green: c.green, blue: c.blue, total: c.total },
      `Boundary count mismatch at t=${c.t}`
    );
    assert.equal(plain(), c.text, `Boundary HUD mismatch at t=${c.t}`);
    if (c.total < 25) {
      assert.ok(!plain().includes('='), `Premature equality at t=${c.t}`);
    }
  }

  engine.dispose();
});

test('EquationRenderer supports counterExpressions alone, out-of-range thresholds, named vars, and math subtitles', () => {
  const ctx = { documentRef: createMockDocument(), themeManager: new ThemeManager('mathpro-default') };

  // Configured with counterExpressions ONLY (no expression/formula prop)
  const eq = new EquationRenderer(
    {
      id: 'eq-only-ce',
      type: 'equation_renderer',
      props: {
        counterExpressions: [
          { max: 0, expression: 'Start: {{label}}' },
          { max: 10, expression: '{{done}}/10 ({blue:{{label}}})' },
          { max: 20, expression: 'Done = {{done}}' }
        ],
        counterSubtitles: [
          { max: 20, text: 'Area = x^2 + y_1 + \\frac{1}{2}' }
        ],
        initialCounterValues: { done: 0, label: 'idle' }
      }
    },
    ctx
  ).create(ctx);

  // Below lowest threshold (-5 <= 0)
  eq.setCounterValues({ counter: -5, done: 0, label: 'pre' });
  eq.update(ctx);
  assert.equal(eq._mainEl.innerHTML, 'Start: pre');

  // Subtitle math markup formatted even WITHOUT color tokens
  assert.ok(eq._subtitleEl.innerHTML.includes('<sup>2</sup>'));
  assert.ok(eq._subtitleEl.innerHTML.includes('<sub>1</sub>'));
  assert.ok(eq._subtitleEl.innerHTML.includes('mp-frac'));

  // Mid threshold with color token + named variable interpolation
  eq.setCounterValues({ counter: 5, done: 5, label: 'run' });
  eq.update(ctx);
  assert.equal(eq._mainEl.innerHTML, '5/10 (<span class="mp-hl-blue">run</span>)');

  // Above highest threshold (9999 > 20 -> falls back to last rule)
  eq.setCounterValues({ counter: 9999, done: 20, label: 'end' });
  eq.update(ctx);
  assert.equal(eq._mainEl.innerHTML, 'Done = 20');

  eq.dispose();
});
