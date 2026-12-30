/**
 * Pythagorean Theorem 3D Lesson Scene Entry (Stage 3).
 *
 * Registers the reusable parametric math module components
 * (`right_triangle_3d`, `grid_square_3d`, `unit_block_transfer_3d`) and
 * schedules cross-scene choreography cues on persisted 3D geometry while
 * keeping Stage 1/1.1 config validation 100% intact.
 */

import { registerMathComponents } from '../../engine/modules/math/index.js';

export async function buildLessonScene(engine, configOrUrl = './lesson.config.json', options = {}) {
  registerMathComponents(engine.componentRegistry, engine.animationManager);

  const onBeforeFinalize = (timeline, eng) => {
    const tri = eng.sceneManager.getComponent('scene1_intro', 'right-triangle-345');
    const sqA = eng.sceneManager.getComponent('scene3_squares', 'square-a');
    const sqB = eng.sceneManager.getComponent('scene3_squares', 'square-b');
    const sqC = eng.sceneManager.getComponent('scene3_squares', 'square-c');
    const cubes = eng.sceneManager.getComponent('scene4_proof', 'unit-cubes-25');
    const hud = eng.sceneManager.getComponent('scene4_proof', 'scene4-hud');

    // Keep Scene 4 HUD progress strictly synchronized with the exact number
    // of landed unit blocks across EVERY timeline seek (including direct
    // non-contiguous cross-scene jumps where scene4_proof is inactive).
    if (cubes && hud) {
      const syncHud = () => {
        const counts = cubes.getLandedCounts();
        hud.setCounterValues({
          counter: counts.total,
          green: counts.green,
          blue: counts.blue
        });
      };
      timeline.eventCallback('onUpdate', syncHud);
      const originalSeek = hud.seek.bind(hud);
      hud.seek = (localTime, ctx) => {
        originalSeek(localTime, ctx);
        syncHud();
      };
      syncHud();
    }

    // Scene 2: reveal gold 90° right-angle marker and pulse hypotenuse c
    if (tri) {
      timeline.to(
        tri.state,
        { rightAngleOpacity: 1.0, duration: 0.7, ease: 'power2.out', immediateRender: false },
        10.2
      );
      timeline.to(
        tri.state,
        {
          hypotenuseGlow: 1.0,
          duration: 0.8,
          ease: 'sine.inOut',
          yoyo: true,
          repeat: 3,
          immediateRender: false
        },
        11.2
      );
    }

    // Scene 4: dim Square C slab to highlight 5x5 grid, then dim A/B as blocks spawn
    if (sqC) {
      timeline.to(
        sqC.state,
        { slabOpacity: 0.22, gridOpacity: 0.78, duration: 1.0, ease: 'power2.out', immediateRender: false },
        30.8
      );
    }
    if (sqA && sqB) {
      timeline.to(
        [sqA.state, sqB.state],
        { slabOpacity: 0.35, duration: 0.8, ease: 'power2.out', immediateRender: false },
        32.8
      );
    }

    // Scene 4 completion glow on Square C once all 25 cubes land
    if (sqC) {
      timeline.to(
        sqC.state,
        { frameGlow: 1.0, duration: 0.6, ease: 'sine.inOut', yoyo: true, repeat: 1, immediateRender: false },
        41.0
      );
      timeline.to(
        sqC.state,
        { slabOpacity: 0.65, duration: 0.9, ease: 'power2.out', immediateRender: false },
        41.2
      );
    }

    // Scene 5: dissolve 25 unit blocks and restore all 3 squares to full color coding
    if (cubes) {
      timeline.to(
        cubes.state,
        { dissolveProgress: 1.0, duration: 1.4, ease: 'power2.inOut', immediateRender: false },
        43.3
      );
    }
    if (sqA && sqB && sqC) {
      timeline.to(
        [sqA.state, sqB.state, sqC.state],
        { slabOpacity: 0.88, duration: 1.4, ease: 'power2.out', immediateRender: false },
        43.5
      );
    }

    if (typeof options.onBeforeFinalize === 'function') {
      options.onBeforeFinalize(timeline, eng);
    }
  };

  await engine.loadConfig(configOrUrl, {
    assetBaseUrl: options.assetBaseUrl || '',
    onBeforeFinalize
  });

  return engine;
}
