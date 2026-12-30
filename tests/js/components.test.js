import test from 'node:test';
import assert from 'node:assert/strict';
import gsap from 'gsap';

import {
  ComponentRegistry,
  ComponentConfigError,
  BaseComponent,
  AnimationManager,
  CameraManager,
  ThemeManager,
  registerBuiltInComponents
} from '../../engine/index.js';
import { createMockDocument, MockElement } from './helpers/mockDom.js';

function createComponentContext() {
  return {
    documentRef: createMockDocument(),
    themeManager: new ThemeManager('mathpro-default'),
    cameraManager: new CameraManager(1280, 720),
    width: 1280,
    height: 720,
    duration: 20,
    time: 5,
    sceneIndex: 1,
    sceneCount: 3
  };
}

const VALID_COMPONENT_CONFIGS = [
  { id: 'c_title', type: 'animated_title', props: { title: 'Hello Math', eyebrow: 'Intro', subtitle: 'Sub' } },
  { id: 'c_typo', type: 'typography_overlay', props: { variant: 'callout', title: 'Note', text: 'Key idea.' } },
  {
    id: 'c_eq',
    type: 'equation_renderer',
    props: { formula: 'f(x) = \\frac{1}{2}x^2 + b_0', steps: ['Step 1', 'Step 2'], initialStepProgress: 0.5 }
  },
  { id: 'c_shape', type: 'geometric_shape', props: { shape: 'prism', color: 'blue', size: 1.5 } },
  {
    id: 'c_graph',
    type: 'graph_chart',
    props: { chartType: 'function', series: [{ fn: 'sin', color: 'cyan' }, { fn: 'quadratic', color: 'orange' }] }
  },
  {
    id: 'c_diag',
    type: 'diagram',
    props: {
      mode: '2d',
      nodes: [
        { id: 'a', label: 'A', x: 100, y: 100 },
        { id: 'b', label: 'B', x: 400, y: 100 }
      ],
      edges: [{ from: 'a', to: 'b', label: 'next' }]
    }
  },
  { id: 'c_obj', type: 'object_3d', props: { primitive: 'radial_shader_grid', size: 30 } },
  { id: 'c_arrow', type: 'arrow_annotation', props: { from: [0, 0, 0], to: [2, 1, 0], arcHeight: 0.5 } },
  { id: 'c_lbl', type: 'label_3d', props: { anchor: [0, 1, 0], text: 'Origin', variant: 'pill', color: 'green' } },
  { id: 'c_prog', type: 'progress_indicator', props: { variant: 'bar' } }
];

test('ComponentRegistry registers all 10 built-in components and supports custom extension', () => {
  const registry = new ComponentRegistry();
  registerBuiltInComponents(registry);

  assert.equal(registry.listTypes().length, 10);
  for (const cfg of VALID_COMPONENT_CONFIGS) {
    assert.equal(registry.has(cfg.type), true);
  }

  // Register a custom component without modifying core engine code
  class CustomBadge extends BaseComponent {
    static componentType = 'custom_badge';
    create(ctx) {
      super.create(ctx);
      this.element = this.createElement(ctx.documentRef, 'div', 'custom-badge');
      return this;
    }
  }
  registry.register('custom_badge', CustomBadge);
  const badge = registry.create({ id: 'b1', type: 'custom_badge' }, createComponentContext());
  assert.ok(badge instanceof CustomBadge);
  badge.create(createComponentContext());
  assert.ok(badge.element);
  badge.dispose();

  assert.throws(
    () => registry.create({ id: 'x', type: 'unknown_widget' }),
    ComponentConfigError
  );
});

test('All 10 foundational components fulfill create, update, animate, seek, and dispose lifecycle', () => {
  const registry = new ComponentRegistry();
  registerBuiltInComponents(registry);
  const animManager = new AnimationManager();

  for (const cfg of VALID_COMPONENT_CONFIGS) {
    const ctx = createComponentContext();
    const overlay = new MockElement('div');
    const comp = registry.create(cfg, ctx);

    comp.create(ctx);
    assert.equal(comp.created, true, `${cfg.type} should mark created`);
    assert.ok(comp.object3D || comp.element, `${cfg.type} should produce 3D object or 2D element`);
    if (comp.element) overlay.appendChild(comp.element);

    const tl = gsap.timeline({ paused: true });
    comp.animate(tl, { target: cfg.id, type: 'fade_in', at: 0, duration: 1.0 }, 0, animManager);
    tl.progress(1, true).progress(0, true);

    tl.seek(0.5, false);
    comp.seek(0.5, ctx);
    comp.update(ctx);
    assert.ok(comp.state.opacity > 0.1 && comp.state.opacity < 1.0, `${cfg.type} should animate opacity`);

    comp.dispose();
    assert.equal(comp.disposed, true, `${cfg.type} should mark disposed`);
    assert.equal(comp.object3D, null);
    assert.equal(comp.element, null);
    assert.equal(overlay.children.length, 0);
    tl.kill();
  }
});

test('Invalid component configurations throw ComponentConfigError', () => {
  const registry = new ComponentRegistry();
  registerBuiltInComponents(registry);

  assert.throws(() => registry.create({ id: 'bad1', type: 'animated_title', props: {} }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'bad2', type: 'typography_overlay', props: { text: '' } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'bad3', type: 'equation_renderer', props: {} }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'bad4', type: 'geometric_shape', props: { shape: 'tesseract' } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'bad5', type: 'graph_chart', props: { chartType: 'bar', values: [] } }), ComponentConfigError);
  assert.throws(
    () =>
      registry.create({
        id: 'bad6',
        type: 'diagram',
        props: { nodes: [{ id: 'n1', label: 'N1' }], edges: [{ from: 'n1', to: 'missing' }] }
      }),
    ComponentConfigError
  );
  assert.throws(() => registry.create({ id: 'bad7', type: 'object_3d', props: { primitive: 'black_hole' } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'bad8', type: 'arrow_annotation', props: { from: [0, 0] } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'bad9', type: 'label_3d', props: { anchor: [0, 0, 0] } }), ComponentConfigError);
  assert.throws(() => registry.create({ id: 'bad10', type: 'progress_indicator', props: { variant: 'pie' } }), ComponentConfigError);
});
