import { MathproEngine } from '../engine/index.js';

const container = document.getElementById('engine-container');
const btnPlay = document.getElementById('btn-play');
const btnPause = document.getElementById('btn-pause');
const btnRestart = document.getElementById('btn-restart');
const scrubber = document.getElementById('scrubber');
const timeReadout = document.getElementById('time-readout');
const themeSelect = document.getElementById('theme-select');
const sceneStatus = document.getElementById('scene-status');

const isRenderMode = new URLSearchParams(window.location.search).get('render') === '1';
if (isRenderMode) {
  document.documentElement.setAttribute('data-render-mode', 'true');
}

window.__SCENE_ERRORS__ = [];
window.__SCENE_ERROR__ = null;

function recordSceneError(err) {
  const message = err?.message || String(err);
  if (!window.__SCENE_ERROR__) {
    window.__SCENE_ERROR__ = message;
  }
  window.__SCENE_ERRORS__.push(message);
}

window.addEventListener('error', (event) => {
  recordSceneError(event?.error || event?.message || 'Unknown window error');
});
window.addEventListener('unhandledrejection', (event) => {
  recordSceneError(event?.reason || 'Unhandled promise rejection');
});

const engineOptions = {
  container,
  autoResize: !isRenderMode
};
if (isRenderMode) {
  engineOptions.pixelRatio = 1;
  engineOptions.width = window.innerWidth;
  engineOptions.height = window.innerHeight;
}

const engine = new MathproEngine(engineOptions);
window.demoEngine = engine;
window.renderAtTime = (t) => {
  engine.seek(t);
  return {
    time: engine.timelineManager.currentTime,
    frame: engine.timelineManager.timeToFrameIndex(engine.timelineManager.currentTime)
  };
};

function updateReadout(time, frame) {
  const dur = engine.timelineManager.duration;
  scrubber.value = String(time);
  timeReadout.textContent = `${time.toFixed(2)}s / ${dur.toFixed(2)}s • F${frame}`;
  const active = engine.sceneManager?.activeSceneId || '—';
  sceneStatus.textContent = `Active: ${active} • Theme: ${engine.themeManager.getCurrentTheme().name}`;
}

async function bootstrap() {
  try {
    await engine.loadConfig('./demo.config.json');
    scrubber.max = String(engine.timelineManager.duration);
    scrubber.step = String(1 / engine.timelineManager.fps);

    engine.timelineManager.onSeek((t, frame) => updateReadout(t, frame));
    engine.timelineManager.onPlayStateChange((playing) => {
      btnPlay.disabled = playing;
      btnPause.disabled = !playing;
    });

    btnPlay.addEventListener('click', () => engine.play());
    btnPause.addEventListener('click', () => engine.pause());
    btnRestart.addEventListener('click', () => engine.restart());
    scrubber.addEventListener('input', (e) => {
      engine.pause();
      engine.seek(parseFloat(e.target.value));
    });

    document.querySelectorAll('[data-jump]').forEach((btn) => {
      btn.addEventListener('click', () => {
        engine.pause();
        engine.seek(parseFloat(btn.getAttribute('data-jump')));
      });
    });

    themeSelect.addEventListener('change', (e) => {
      engine.setTheme(e.target.value);
      updateReadout(
        engine.timelineManager.currentTime,
        engine.timelineManager.timeToFrameIndex(engine.timelineManager.currentTime)
      );
    });

    if (isRenderMode) {
      engine.resize(window.innerWidth, window.innerHeight);
      engine.seek(0);
    } else {
      // Start at t=3.5s so the initial frame immediately showcases 3D shapes, labels, and arrow
      engine.seek(3.5);
    }
    btnPause.disabled = true;
    window.__SCENE_READY__ = true;
    window.__DEMO_READY__ = true;
  } catch (err) {
    recordSceneError(err);
    console.error('Failed to initialize Mathpro demo:', err);
    sceneStatus.textContent = `Error: ${err.message}`;
  }
}

bootstrap();
