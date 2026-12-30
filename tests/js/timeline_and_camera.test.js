import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import gsap from 'gsap';

import {
  MathproEngine,
  AnimationManager,
  CameraManager,
  BaseComponent
} from '../../engine/index.js';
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

test('AnimationManager supports all built-in animation types', () => {
  const manager = new AnimationManager();
  const expected = [
    'animate_counter',
    'draw_edges',
    'fade_down_in',
    'fade_down_out',
    'fade_in',
    'fade_out',
    'fade_up_in',
    'fade_up_out',
    'move',
    'pulse',
    'radial_reveal',
    'reveal',
    'reveal_steps',
    'rotate',
    'scale_in',
    'scale_out'
  ];
  assert.deepEqual(manager.listTypes(), expected);

  const comp = new BaseComponent({ id: 'anim-target', type: 'base', props: {} });
  const tl = gsap.timeline({ paused: true });
  manager.schedule(tl, comp, { target: 'anim-target', type: 'move', params: { to: [3, 4, 5] }, duration: 1 }, 0);
  manager.schedule(tl, comp, { target: 'anim-target', type: 'rotate', params: { to: [0, 90, 0], degrees: true }, duration: 1 }, 0);
  manager.schedule(tl, comp, { target: 'anim-target', type: 'pulse', params: { intensity: 1 }, duration: 2 }, 1);
  tl.progress(1, true).progress(0, true);

  tl.seek(1.0, false);
  assert.equal(comp.state.x, 3);
  assert.equal(comp.state.y, 4);
  assert.equal(comp.state.z, 5);
  assert.ok(Math.abs(comp.state.ry - Math.PI / 2) < 1e-4);

  tl.seek(2.0, false);
  assert.ok(Math.abs(comp.state.emissiveBoost - 1.0) < 1e-3);
  tl.seek(3.0, false);
  assert.ok(Math.abs(comp.state.emissiveBoost) < 1e-3);
  tl.kill();
});

test('CameraManager handles perspective, orthographic, matrix blending, resize, and projection', () => {
  const cam = new CameraManager(1280, 720);
  cam.setState({ position: [0, 0, 10], target: [0, 0, 0], fov: 40, orthoBlend: 0 });
  const perspProj = Array.from(cam.getActiveCamera().projectionMatrix.elements);

  cam.setState({ orthoBlend: 1 });
  const orthoProj = Array.from(cam.getActiveCamera().projectionMatrix.elements);
  assert.notDeepEqual(perspProj, orthoProj);

  cam.setState({ orthoBlend: 0.5 });
  const blendProj = Array.from(cam.getActiveCamera().projectionMatrix.elements);
  // Distance-normalized homogeneous blend: ae[i] = pe[i]*(1-b) + (oe[i]*dist)*b (dist = 10)
  const dist = 10;
  assert.ok(Math.abs(blendProj[0] - (perspProj[0] * 0.5 + orthoProj[0] * dist * 0.5)) < 1e-5);
  assert.ok(Math.abs(blendProj[0] - perspProj[0]) < 1e-5);

  const center = cam.projectToScreen([0, 0, 0], 1280, 720);
  assert.equal(center.visible, true);
  assert.ok(Math.abs(center.x - 640) < 0.5);
  assert.ok(Math.abs(center.y - 360) < 0.5);

  cam.setAspect(1920, 1080);
  assert.equal(cam.width, 1920);
  assert.equal(cam.height, 1080);
});

test('Deterministic seeking reproduces identical engine state forward, backward, and repeatedly', async () => {
  const engine = new MathproEngine({
    container: new MockElement('div'),
    document: createMockDocument(),
    window: createMockWindow(),
    renderer: createMockRenderer(),
    width: 1280,
    height: 720,
    autoResize: false
  });
  await engine.loadConfig(DEMO_CONFIG);

  const timestamps = [0.0, 2.5, 6.0, 8.2, 11.5, 16.25, 20.5, 24.0];

  // Forward pass
  const forward = new Map();
  for (const t of timestamps) {
    engine.seek(t);
    forward.set(t, engine.getStateSnapshot());
  }

  // Verify scene transitions were computed accurately
  assert.equal(forward.get(0.0).activeSceneId, 'scene1_primitives');
  assert.equal(forward.get(8.2).activeSceneId, 'scene2_graphs_equations');
  assert.equal(forward.get(8.2).transition.type, 'fade');
  assert.ok(forward.get(8.2).transition.progress > 0 && forward.get(8.2).transition.progress < 1);
  assert.equal(forward.get(16.25).activeSceneId, 'scene3_diagram_architecture');
  assert.equal(forward.get(16.25).transition.type, 'wipe');
  assert.ok(forward.get(16.25).transition.clipPath.includes('inset'));

  // Backward pass must match forward pass bit-for-bit
  for (const t of [...timestamps].reverse()) {
    engine.seek(t);
    const snap = engine.getStateSnapshot();
    assert.deepEqual(snap, forward.get(t), `Backward seek mismatch at t=${t}`);
  }

  // Repeated scrambled seeks must match forward pass bit-for-bit
  for (const t of [11.5, 2.5, 20.5, 2.5, 11.5, 0.0, 24.0, 6.0]) {
    engine.seek(t);
    const snap = engine.getStateSnapshot();
    assert.deepEqual(snap, forward.get(t), `Repeated seek mismatch at t=${t}`);
  }

  // Frame-accurate playback controls
  engine.restart();
  assert.equal(engine.timelineManager.currentTime, 0);
  assert.equal(engine.timelineManager.isPlaying, false);
  engine.seekFrame(105);
  assert.ok(Math.abs(engine.timelineManager.currentTime - 3.5) < 1e-6);

  engine.dispose();
});
