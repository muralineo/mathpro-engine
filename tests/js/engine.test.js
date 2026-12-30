import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  MathproEngine,
  ConfigurationManager,
  ConfigurationError,
  ThemeManager,
  AssetManager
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

function createTestEngine(overrides = {}) {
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

test('MathproEngine initializes layers, loads demo config, resizes, and disposes cleanly', async () => {
  const { engine, container, window, renderer } = createTestEngine();
  assert.equal(engine.initialized, false);

  await engine.loadConfig(DEMO_CONFIG);
  assert.equal(engine.initialized, true);
  assert.equal(container.children.length, 1); // .mp-stage mounted
  assert.equal(engine.stageEl.children.length, 3); // webgl, vignette, overlay kept separate
  assert.equal(engine.sceneManager.scenes.length, 3);
  assert.ok(renderer.calls.render >= 1);

  engine.resize(1920, 1080);
  assert.equal(engine.width, 1920);
  assert.equal(engine.height, 1080);
  const lastSize = renderer.calls.setSize.at(-1);
  assert.deepEqual(lastSize, [1920, 1080]);

  // Simulate window resize event
  container.clientWidth = 960;
  container.clientHeight = 540;
  window.dispatchEvent('resize');
  assert.equal(engine.width, 960);
  assert.equal(engine.height, 540);

  engine.dispose();
  assert.equal(engine.disposed, true);
  assert.equal(renderer.calls.dispose, 1);
  assert.equal(container.children.length, 0);
  assert.equal(window.listenerCount('resize'), 0);
});

test('ThemeManager loads dark, Pythagorean classic, light, and custom themes', async () => {
  const { engine } = createTestEngine();
  await engine.loadConfig(DEMO_CONFIG);

  const tm = engine.themeManager;
  assert.ok(tm.hasTheme('mathpro-default'));
  assert.ok(tm.hasTheme('pythagorean-classic'));
  assert.ok(tm.hasTheme('mathpro-light'));

  assert.equal(tm.getCurrentTheme().mode, 'dark');
  assert.equal(tm.resolveColor('blue'), '#38BDF8');

  // Switch to Pythagorean classic and verify exact palette preservation
  engine.setTheme('pythagorean-classic');
  assert.equal(tm.resolveColor('background'), '#040914');
  assert.equal(tm.resolveColor('orange'), '#FB923C');
  assert.equal(tm.resolveColor('green'), '#34D399');

  // Switch to light mode and confirm DOM CSS vars + Three.js background + SVG diagram update
  engine.setTheme('mathpro-light');
  assert.equal(tm.getCurrentTheme().mode, 'light');
  assert.equal(engine.stageEl.getAttribute('data-mp-theme-mode'), 'light');
  assert.equal(engine.stageEl.style.getPropertyValue('--mp-bg'), '#F8FAFC');
  assert.equal(`#${engine.scene.background.getHexString()}`, '#eef2f7');
  const diag = engine.sceneManager.getComponent('scene3_diagram_architecture', 'diagram-s3');
  assert.ok(diag && diag._svgNodes.length === 3);
  assert.equal(diag._svgNodes[0].rect.getAttribute('fill'), 'rgba(255, 255, 255, 0.92)');
  assert.equal(diag._svgNodes[0].title.getAttribute('fill'), '#0F172A');

  // Register custom theme extending light theme
  tm.registerTheme('chalk-studio', {
    extends: 'mathpro-light',
    palette: { primary: '#9333EA' }
  });
  engine.setTheme('chalk-studio');
  assert.equal(tm.resolveColor('primary'), '#9333EA');
  assert.throws(() => tm.setTheme('does-not-exist'), /Unknown theme/);

  engine.dispose();
});

test('ConfigurationManager validates required fields, duplicate component IDs, animation targets, and path safety', () => {
  const cm = new ConfigurationManager();
  assert.doesNotThrow(() => cm.load(DEMO_CONFIG));

  assert.throws(() => cm.load({ schemaVersion: '1.0', id: 'bad' }), ConfigurationError);

  const dupComp = structuredClone(DEMO_CONFIG);
  dupComp.scenes[0].components.push({ id: dupComp.scenes[0].components[0].id, type: 'object_3d' });
  assert.throws(
    () => cm.load(dupComp),
    (err) => err instanceof ConfigurationError && err.errors.some((e) => e.code === 'DUPLICATE_COMPONENT_ID')
  );

  const badTarget = structuredClone(DEMO_CONFIG);
  badTarget.scenes[0].animations.push({ target: 'missing-comp', type: 'fade_in', at: 0.5, duration: 0.5 });
  assert.throws(
    () => cm.load(badTarget),
    (err) => err instanceof ConfigurationError && err.errors.some((e) => e.code === 'UNKNOWN_ANIMATION_TARGET')
  );

  const badPath = structuredClone(DEMO_CONFIG);
  badPath.assets = [{ id: 'leak', type: 'data', path: '../../secret.json' }];
  assert.throws(
    () => cm.load(badPath),
    (err) => err instanceof ConfigurationError && err.errors.some((e) => e.code === 'PATH_TRAVERSAL')
  );
});

test('AssetManager enforces safe paths, caches loaded assets, and disposes resources', async () => {
  const am = new AssetManager();
  assert.throws(() => am.registerDeclarations([{ id: 'evil', type: 'data', path: '../escape.json' }]), /Unsafe asset path/);

  let loads = 0;
  let disposed = 0;
  am.registerLoader('custom', async (url) => {
    loads += 1;
    return {
      url,
      dispose() {
        disposed += 1;
      }
    };
  });

  am.registerDeclarations([{ id: 'item', type: 'custom', path: 'assets/item.bin', required: true }]);
  const first = await am.load('item', '/lesson');
  const second = await am.load('item', '/lesson');
  assert.equal(first, second);
  assert.equal(loads, 1);
  assert.equal(am.has('item'), true);

  am.dispose();
  assert.equal(disposed, 1);
  assert.equal(am.has('item'), false);
});
