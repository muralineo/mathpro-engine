/**
 * Stage 2 Independent Code Audit — Targeted Regression Test Suite
 *
 * Covers all 10 audit areas:
 *  1. Multiple / overlapping animations & sequential delta determinism
 *  2. Backward seeking across scene transitions & interior gaps + curtain sync
 *  3. Repeated configuration loading & invalid reload safety
 *  4. Repeated engine init() / dispose() cycles
 *  5. Concurrent AssetManager loading deduplication, cancellation & eviction
 *  6. Shared Three.js resource ownership & safe disposal
 *  7. Distance-normalized camera projection blends & snapshot serializability
 *  8. Resize while animation is actively playing
 *  9. Invalid component props, smooth straight-arrow draw, math formatting & live theme hooks
 * 10. Invalid animation timing, unsupported animation types & Stage 1/1.1 config parity
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as THREE from 'three';
import gsap from 'gsap';

import {
  MathproEngine,
  ConfigurationManager,
  ConfigurationError,
  CameraManager,
  AnimationManager,
  AssetManager,
  ThemeManager,
  ComponentRegistry,
  ComponentConfigError,
  BaseComponent,
  ArrowAnnotation,
  GraphChart,
  Diagram,
  Object3D,
  EquationRenderer,
  registerBuiltInComponents,
  disposeObject3D
} from '../../engine/index.js';
import { formatMathExpression } from '../../engine/components/EquationRenderer.js';
import {
  MockElement,
  createMockDocument,
  createMockWindow,
  createMockRenderer
} from './helpers/mockDom.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const DEMO_CONFIG = JSON.parse(
  fs.readFileSync(path.resolve(__dirname, '../../demo/demo.config.json'), 'utf8')
);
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
    width: 1280,
    height: 720,
    autoResize: true,
    ...overrides
  });
  return { engine, container, document, window, renderer };
}

// 1. Multiple / overlapping animations & sequential delta determinism
test('Audit 1: Sequential delta move/rotate and overlapping reveal_steps + fade are deterministic', () => {
  const am = new AnimationManager();
  const comp = new BaseComponent({ id: 'delta-box', type: 'base', props: { position: [1, 0, 0], initialOpacity: 0 } });
  const tl = gsap.timeline({ paused: true });

  am.schedule(tl, comp, { target: 'delta-box', type: 'move', duration: 1, ease: 'none', params: { delta: [2, 0, 0] } }, 0);
  am.schedule(tl, comp, { target: 'delta-box', type: 'move', duration: 1, ease: 'none', params: { delta: [3, 0, 0] } }, 1);
  am.schedule(tl, comp, { target: 'delta-box', type: 'rotate', duration: 1, ease: 'none', params: { delta: [0, 45, 0], degrees: true } }, 0);
  am.schedule(tl, comp, { target: 'delta-box', type: 'rotate', duration: 1, ease: 'none', params: { delta: [0, 45, 0], degrees: true } }, 1);
  // Overlapping fade_down_in + reveal_steps must NOT snap opacity to 1.0 at t=0.4
  am.schedule(tl, comp, { target: 'delta-box', type: 'fade_down_in', duration: 1.0, ease: 'none' }, 0);
  am.schedule(tl, comp, { target: 'delta-box', type: 'reveal_steps', duration: 1.0, ease: 'none' }, 0.4);
  tl.progress(1, true).progress(0, true);

  tl.seek(0.4, false);
  assert.ok(Math.abs(comp.state.opacity - 0.4) < 0.05, `opacity snapped during overlapping reveal_steps: ${comp.state.opacity}`);
  tl.seek(1.0, false);
  assert.ok(Math.abs(comp.state.x - 3) < 1e-4);
  assert.ok(Math.abs(comp.state.ry - Math.PI / 4) < 1e-4);
  tl.seek(2.0, false);
  assert.ok(Math.abs(comp.state.x - 6) < 1e-4, `sequential delta move failed: got ${comp.state.x}, expected 6`);
  assert.ok(Math.abs(comp.state.ry - Math.PI / 2) < 1e-4);

  // Backward seeks rewind accurately
  tl.seek(0.0, false);
  assert.ok(Math.abs(comp.state.x - 1) < 1e-4);
  assert.ok(Math.abs(comp.state.ry) < 1e-4);
  assert.ok(Math.abs(comp.state.opacity) < 1e-4);
  tl.seek(2.0, false);
  assert.ok(Math.abs(comp.state.x - 6) < 1e-4);
  tl.kill();
});

// 2. Backward seeking across scene transitions & interior gaps + curtain sync
test('Audit 2: Scene transitions sync curtain and interior gaps return null active scene', async () => {
  const { engine } = makeEngine();
  const gapCfg = {
    schemaVersion: '1.0',
    id: 'gap-test',
    title: 'Gap Test',
    subject: 'general',
    video: { width: 1280, height: 720, fps: 30, duration: 12 },
    scenes: [
      { id: 's1', start: 0, duration: 3, transition: { type: 'none', duration: 0 }, components: [] },
      { id: 's2', start: 5, duration: 3, transition: { type: 'fade', duration: 1.0 }, components: [] },
      { id: 's3', start: 8, duration: 4, transition: { type: 'wipe', duration: 1.0 }, components: [] }
    ]
  };
  await engine.loadConfig(gapCfg);

  // Interior gap t=4.0 -> activeSceneId is null (does not jump to last scene)
  engine.seek(4.0);
  assert.equal(engine.sceneManager.activeSceneId, null);
  assert.equal(engine.transitionCurtainEl.style.opacity, '0');

  // Mid fade transition t=5.5 -> curtain opacity 0.5
  engine.seek(5.5);
  assert.equal(engine.sceneManager.activeSceneId, 's2');
  assert.equal(engine.transitionCurtainEl.style.opacity, '0.5');

  // Mid wipe transition t=8.5 -> curtain clipPath inset(0 0 0 50.00%)
  engine.seek(8.5);
  assert.equal(engine.sceneManager.activeSceneId, 's3');
  assert.equal(engine.transitionCurtainEl.style.clipPath, 'inset(0 0 0 50.00%)');

  // Exact end boundary t=12.0 -> last scene stays active
  engine.seek(12.0);
  assert.equal(engine.sceneManager.activeSceneId, 's3');
  assert.equal(engine.transitionCurtainEl.style.opacity, '0');

  // Backward seek to s2 transition and gap reproduces identical state
  engine.seek(5.5);
  assert.equal(engine.sceneManager.activeSceneId, 's2');
  assert.equal(engine.transitionCurtainEl.style.opacity, '0.5');
  engine.seek(4.0);
  assert.equal(engine.sceneManager.activeSceneId, null);
  engine.seek(1.0);
  assert.equal(engine.sceneManager.activeSceneId, 's1');

  engine.dispose();
});

// 3. Repeated configuration loading & invalid reload safety
test('Audit 3: Repeated loadConfig cleans old scenes/tweens and failed reload preserves valid config', async () => {
  const { engine } = makeEngine();
  await engine.loadConfig(DEMO_CONFIG);
  assert.equal(engine.sceneManager.scenes.length, 3);
  assert.equal(engine.overlayLayerEl.children.length, 4); // 1 curtain + 3 scene overlays

  const smallCfg = {
    schemaVersion: '1.0',
    id: 'small-lesson',
    title: 'Small',
    subject: 'mathematics',
    video: { width: 1280, height: 720, fps: 30, duration: 5 },
    scenes: [
      {
        id: 'only_scene',
        start: 0,
        duration: 5,
        components: [{ id: 't1', type: 'animated_title', props: { title: 'Reloaded' } }],
        animations: [{ target: 't1', type: 'fade_in', at: 0, duration: 1 }]
      }
    ]
  };
  await engine.loadConfig(smallCfg);
  assert.equal(engine.sceneManager.scenes.length, 1);
  assert.equal(engine.sceneManager.activeSceneId, 'only_scene');
  assert.equal(engine.overlayLayerEl.children.length, 2); // 1 curtain + 1 scene overlay
  assert.equal(engine.timelineManager.duration, 5);

  // Invalid reload must fail cleanly without destroying current loaded state
  await assert.rejects(() => engine.loadConfig({ schemaVersion: '1.0', id: 'broken' }), ConfigurationError);
  assert.equal(engine.sceneManager.scenes.length, 1);
  assert.equal(engine.config.id, 'small-lesson');
  assert.equal(engine.sceneManager.activeSceneId, 'only_scene');

  engine.dispose();
});

// 4. Repeated engine init() and dispose() cycles
test('Audit 4: Repeated init -> loadConfig -> seek -> dispose cycles do not leak listeners or DOM nodes', async () => {
  const { engine, container, window, renderer } = makeEngine();
  for (let i = 0; i < 3; i += 1) {
    engine.init();
    await engine.loadConfig(DEMO_CONFIG);
    engine.seek(3.5);
    assert.equal(container.children.length, 1);
    assert.equal(window.listenerCount('resize'), 1);
    engine.dispose();
    assert.equal(container.children.length, 0);
    assert.equal(window.listenerCount('resize'), 0);
    assert.equal(engine.scene, null);
    assert.equal(engine.initialized, false);
  }
  assert.equal(renderer.calls.dispose, 3);
});

// 5. Concurrent AssetManager loading deduplication, cancellation & eviction
test('Audit 5: AssetManager deduplicates concurrent load(), cancels stale in-flight loads, and evicts changed assets', async () => {
  const am = new AssetManager();
  let calls = 0;
  let disposedCount = 0;
  am.registerLoader('data', async (url) => {
    calls += 1;
    await new Promise((r) => setTimeout(r, 25));
    return {
      url,
      userData: {},
      dispose() {
        disposedCount += 1;
      }
    };
  });

  am.registerDeclarations([{ id: 'doc', type: 'data', path: 'assets/doc.json' }]);
  const [a, b, c] = await Promise.all([am.load('doc'), am.load('doc'), am.load('doc')]);
  assert.equal(calls, 1, 'Concurrent calls must trigger only one loader execution');
  assert.equal(a, b);
  assert.equal(b, c);
  assert.equal(a.userData.shared, true);

  // Evict on changed declaration path
  am.registerDeclarations([{ id: 'doc', type: 'data', path: 'assets/doc_v2.json' }]);
  assert.equal(disposedCount, 1);
  assert.equal(am.has('doc'), false);

  // Mid-flight disposal cancels and disposes late result
  const pending = am.load('doc');
  am.dispose();
  await assert.rejects(() => pending, /cancelled/);
  assert.equal(disposedCount, 2);
});

// 6. Shared Three.js resource ownership & safe disposal
test('Audit 6: disposeObject3D preserves userData.shared resources and disposes owned resources', () => {
  let sharedGeoDisposed = 0;
  let sharedMatDisposed = 0;
  let sharedTexDisposed = 0;
  let ownedGeoDisposed = 0;
  let ownedMatDisposed = 0;

  const sharedTex = { userData: { shared: true }, dispose() { sharedTexDisposed += 1; } };
  const sharedGeo = new THREE.BoxGeometry(1, 1, 1);
  sharedGeo.userData = { shared: true };
  sharedGeo.dispose = () => { sharedGeoDisposed += 1; };

  const sharedMat = new THREE.MeshBasicMaterial();
  sharedMat.userData = { shared: true };
  sharedMat.map = sharedTex;
  sharedMat.dispose = () => { sharedMatDisposed += 1; };

  const ownedGeo = new THREE.SphereGeometry(0.5);
  ownedGeo.dispose = () => { ownedGeoDisposed += 1; };
  const ownedMat = new THREE.MeshBasicMaterial();
  ownedMat.dispose = () => { ownedMatDisposed += 1; };

  const group = new THREE.Group();
  group.add(new THREE.Mesh(sharedGeo, sharedMat));
  group.add(new THREE.Mesh(ownedGeo, ownedMat));

  disposeObject3D(group);
  assert.equal(sharedGeoDisposed, 0);
  assert.equal(sharedMatDisposed, 0);
  assert.equal(sharedTexDisposed, 0);
  assert.equal(ownedGeoDisposed, 1);
  assert.equal(ownedMatDisposed, 1);
});

// 7. Distance-normalized camera projection blends & snapshot serializability
test('Audit 7: Distance-normalized camera blend stays well-conditioned across blend values and aspects', async () => {
  for (const [w, h] of [[1920, 1080], [1024, 768], [2560, 1080]]) {
    const cam = new CameraManager(w, h);
    cam.setState({ position: [0, 0, 12], target: [0, 0, 0], fov: 36, orthoBlend: 0 });
    let prevYNear = Infinity;
    let prevYFar = -Infinity;

    for (const b of [0, 0.25, 0.5, 0.75, 1]) {
      cam.setState({ orthoBlend: b });
      const active = cam.getActiveCamera();
      const det = active.projectionMatrix.determinant();
      assert.ok(Math.abs(det) > 1e-4, `Ill-conditioned determinant at b=${b}, aspect=${w}x${h}: ${det}`);

      const pTarget = new THREE.Vector3(0, 2, 0).project(active);
      const pNear = new THREE.Vector3(0, 2, 9).project(active);
      const pFar = new THREE.Vector3(0, 2, -10).project(active);
      const zNear = new THREE.Vector3(0, 0, 12 - 0.1).project(active).z;
      const zFar = new THREE.Vector3(0, 0, 12 - 250).project(active).z;

      assert.ok(Math.abs(zNear + 1) < 1e-4, `Near clip plane mismatch at b=${b}`);
      assert.ok(Math.abs(zFar - 1) < 1e-4, `Far clip plane mismatch at b=${b}`);
      assert.ok(pNear.y <= prevYNear + 1e-6, `Near perspective flattening non-monotonic at b=${b}`);
      assert.ok(pFar.y >= prevYFar - 1e-6, `Far perspective flattening non-monotonic at b=${b}`);
      prevYNear = pNear.y;
      prevYFar = pFar.y;

      const unproj = pTarget.clone().unproject(active);
      assert.ok(unproj.distanceTo(new THREE.Vector3(0, 2, 0)) < 1e-6, `Unproject error too high at b=${b}`);
      assert.ok(Math.abs(pTarget.y - new THREE.Vector3(0, 2, 0).project(cam.perspCam).y) < 1e-4);
    }
    assert.equal(cam.getMode(), 'orthographic');
    cam.setState({ orthoBlend: 0.5 });
    assert.equal(cam.getMode(), 'blend');
    cam.setState({ orthoBlend: 0 });
    assert.equal(cam.getMode(), 'perspective');
  }

  // Snapshots must be JSON-serializable (no circular _gsap references)
  const { engine } = makeEngine();
  await engine.loadConfig(DEMO_CONFIG);
  engine.seek(3.5);
  assert.doesNotThrow(() => JSON.stringify(engine.getStateSnapshot()));
  engine.dispose();
});

// 8. Resize while animation is actively playing
test('Audit 8: resize() while actively playing preserves playback state and updates camera/label projection', async () => {
  const { engine, renderer } = makeEngine({ width: 1280, height: 720 });
  await engine.loadConfig(DEMO_CONFIG);
  engine.seek(3.5);
  engine.play();
  assert.equal(engine.timelineManager.isPlaying, true);

  engine.resize(1600, 900);
  assert.equal(engine.timelineManager.isPlaying, true);
  assert.equal(engine.width, 1600);
  assert.equal(engine.height, 900);
  assert.deepEqual(renderer.calls.setSize.at(-1), [1600, 900]);
  assert.ok(Math.abs(engine.cameraManager.perspCam.aspect - 1600 / 900) < 1e-6);

  engine.dispose();
  assert.equal(engine.timelineManager.isPlaying, false);
});

// 9. Component validation, smooth straight arrow, math formatting & live theme hooks
test('Audit 9: Component validation, smooth straight arrows, superscript formatting, and applyTheme hooks', () => {
  const registry = new ComponentRegistry();
  registerBuiltInComponents(registry);
  const tm = new ThemeManager('mathpro-default');
  const ctx = {
    documentRef: createMockDocument(),
    themeManager: tm,
    cameraManager: new CameraManager(1280, 720),
    scene: { id: 'sc_a' }
  };

  // Superscript formatting must NOT swallow + / - operators outside braces
  assert.equal(formatMathExpression('x^2+1'), 'x<sup>2</sup>+1');
  assert.equal(formatMathExpression('x^{2+1}'), 'x<sup>2+1</sup>');

  // Straight arrow subdivided into >2 vertices for smooth draw_edges
  const arrow = new ArrowAnnotation({ id: 'arr1', type: 'arrow_annotation', props: { from: [0, 0, 0], to: [4, 0, 0] } }, ctx).create(ctx);
  assert.ok(arrow.shaft.geometry.getAttribute('position').count > 2);
  arrow.dispose();

  // Diagram 2D marker IDs are scene-scoped
  const d1 = new Diagram(
    { id: 'd', type: 'diagram', props: { nodes: [{ id: 'n1', label: 'A' }] } },
    { ...ctx, scene: { id: 'scene_one' } }
  ).create({ ...ctx, scene: { id: 'scene_one' } });
  const d2 = new Diagram(
    { id: 'd', type: 'diagram', props: { nodes: [{ id: 'n1', label: 'A' }] } },
    { ...ctx, scene: { id: 'scene_two' } }
  ).create({ ...ctx, scene: { id: 'scene_two' } });
  const m1 = d1.svgEl.children[0].children[0].getAttribute('id');
  const m2 = d2.svgEl.children[0].children[0].getAttribute('id');
  assert.notEqual(m1, m2);
  d1.dispose();
  d2.dispose();

  // Live theme hooks on GraphChart, Diagram(3d), Object3D(coordinate_grid), EquationRenderer
  const chart = new GraphChart(
    { id: 'gc', type: 'graph_chart', props: { series: [{ fn: 'sin', color: 'cyan' }] } },
    ctx
  ).create(ctx);
  const d3 = new Diagram(
    { id: 'd3', type: 'diagram', props: { mode: '3d', nodes: [{ id: 'a', label: 'A', color: 'blue' }], edges: [] } },
    ctx
  ).create(ctx);
  const grid = new Object3D(
    { id: 'g', type: 'object_3d', props: { primitive: 'coordinate_grid', size: 10, divisions: 10 } },
    ctx
  ).create(ctx);
  const eq = new EquationRenderer(
    { id: 'eq', type: 'equation_renderer', props: { formula: 'x^2+1', color: 'blue' } },
    ctx
  ).create(ctx);

  tm.setTheme('mathpro-light');
  chart.applyTheme(tm.getCurrentTheme(), tm);
  d3.applyTheme(tm.getCurrentTheme(), tm);
  grid.applyTheme(tm.getCurrentTheme(), tm);
  eq.applyTheme(tm.getCurrentTheme(), tm);
  assert.equal(`#${chart.seriesMaterials[0].color.getHexString()}`, '#0891b2');
  assert.equal(`#${d3.nodeMeshes[0].material.color.getHexString()}`, '#0284c7');
  assert.equal(eq._mainEl.style.color, '#0284C7');
  chart.dispose();
  d3.dispose();
  grid.dispose();
  eq.dispose();

  // Additional invalid props
  assert.throws(() => registry.create({ id: 'a', type: 'arrow_annotation', props: { from: [0, 0, 0], to: [1, 0, 0], headLength: -1 } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'g', type: 'geometric_shape', props: { shape: 'box', width: -2 } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'c', type: 'graph_chart', props: { xRange: [5, 1] } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'o', type: 'object_3d', props: { primitive: 'point_cloud', count: 0 } }), ComponentConfigError);
});

// 10. Invalid animation timing, unsupported animation types & Stage 1/1.1 config parity
test('Audit 10: Invalid animation timing, unsupported animation types, audio/subtitle traversal & Stage 1 compatibility', () => {
  const am = new AnimationManager();
  const comp = new BaseComponent({ id: 'c1', type: 'base', props: {} });
  const tl = gsap.timeline({ paused: true });

  assert.throws(() => am.schedule(tl, comp, { target: 'c1', type: 'teleport' }, 0), /Unknown animation type/);
  assert.throws(() => am.schedule(tl, comp, { target: 'c1', type: 'fade_in', duration: 1 }, -0.5), RangeError);
  assert.throws(() => am.schedule(tl, comp, { target: 'c1', type: 'fade_in', duration: -1 }, 0), RangeError);
  tl.kill();

  const cm = new ConfigurationManager();
  // Stage 1 Pythagorean config stays fully compatible
  assert.doesNotThrow(() => cm.load(PYTH_CONFIG));

  // Audio/subtitle path traversal & invalid camera keyframe / animation durations rejected
  const badAudio = structuredClone(DEMO_CONFIG);
  badAudio.audio = { narration: [{ id: 'n1', sceneId: 'scene1_primitives', file: '../../evil.wav', start: 0 }], bgm: null, sfx: [] };
  assert.throws(
    () => cm.load(badAudio),
    (e) => e instanceof ConfigurationError && e.errors.some((x) => x.code === 'PATH_TRAVERSAL' && x.path === 'audio.narration[0].file')
  );

  const badSub = structuredClone(DEMO_CONFIG);
  badSub.subtitles = { mode: 'external_srt', file: '../../evil.srt' };
  assert.throws(
    () => cm.load(badSub),
    (e) => e instanceof ConfigurationError && e.errors.some((x) => x.code === 'PATH_TRAVERSAL' && x.path === 'subtitles.file')
  );

  const badCamKf = structuredClone(DEMO_CONFIG);
  badCamKf.scenes[0].camera.keyframes.push({ at: 99, duration: 1 });
  assert.throws(
    () => cm.load(badCamKf),
    (e) => e instanceof ConfigurationError && e.errors.some((x) => x.code === 'CAMERA_KEYFRAME_OUT_OF_BOUNDS')
  );

  const badAnimDur = structuredClone(DEMO_CONFIG);
  badAnimDur.scenes[0].animations[0].duration = -2;
  assert.throws(
    () => cm.load(badAnimDur),
    (e) => e instanceof ConfigurationError && e.errors.some((x) => x.code === 'INVALID_ANIMATION_DURATION')
  );
});

// 11. Atomic loadConfig rollback on runtime validation errors & clean cleanup on component create() throw
test('Audit 11: loadConfig pre-validates runtime definitions atomically and cleans up on create() errors', async () => {
  const { engine } = makeEngine();
  await engine.loadConfig(DEMO_CONFIG);
  engine.seek(3.5);
  assert.equal(engine.config.id, 'engine-stage2-demo');
  assert.equal(engine.sceneManager.scenes.length, 3);

  // Schema-valid config with unknown animation type must fail WITHOUT disturbing loaded lesson
  const badAnimType = structuredClone(DEMO_CONFIG);
  badAnimType.id = 'bad-anim-type';
  badAnimType.scenes[0].animations[0].type = 'teleport_now';
  await assert.rejects(() => engine.loadConfig(badAnimType), /Unknown animation type/);
  assert.equal(engine.config.id, 'engine-stage2-demo');
  assert.equal(engine.sceneManager.scenes.length, 3);
  assert.equal(engine.sceneManager.activeSceneId, 'scene1_primitives');

  // Schema-valid config with invalid component prop must fail WITHOUT disturbing loaded lesson
  const badCompProp = structuredClone(DEMO_CONFIG);
  badCompProp.id = 'bad-comp-prop';
  badCompProp.scenes[0].components.push({
    id: 'bad-box',
    type: 'geometric_shape',
    props: { shape: 'box', width: -5 }
  });
  await assert.rejects(() => engine.loadConfig(badCompProp), ComponentConfigError);
  assert.equal(engine.config.id, 'engine-stage2-demo');
  assert.equal(engine.sceneManager.scenes.length, 3);

  // Verify uniform fade transition does not double-fade 2D overlay when curtain is active
  engine.seek(8.2);
  assert.equal(engine.sceneManager.activeSceneId, 'scene2_graphs_equations');
  assert.equal(engine.sceneManager.getScene('scene2_graphs_equations').overlay.style.opacity, '1');
  assert.ok(Number(engine.transitionCurtainEl.style.opacity) > 0 && Number(engine.transitionCurtainEl.style.opacity) < 1);

  // Component throwing inside create() must clear scenes, orphaned tweens, and broken config
  class ExplodingComponent extends BaseComponent {
    static componentType = 'exploding_widget';
    create() {
      throw new Error('boom during create');
    }
  }
  engine.componentRegistry.register('exploding_widget', ExplodingComponent);
  const throwingCfg = {
    schemaVersion: '1.0',
    id: 'throwing-lesson',
    title: 'Boom',
    subject: 'general',
    video: { width: 1280, height: 720, fps: 30, duration: 5 },
    scenes: [
      {
        id: 's1',
        start: 0,
        duration: 5,
        camera: { position: [0, 5, 10], keyframes: [{ at: 0, duration: 2, position: [2, 5, 10] }] },
        components: [{ id: 'boom', type: 'exploding_widget', props: {} }]
      }
    ]
  };
  await assert.rejects(() => engine.loadConfig(throwingCfg), /boom during create/);
  assert.equal(engine.config, null);
  assert.equal(engine.sceneManager.scenes.length, 0);
  assert.equal(engine.timelineManager.timeline.getChildren(true, true, true).length, 0);

  engine.dispose();
});
