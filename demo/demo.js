import { MathproEngine } from '../engine/index.js';

const container = document.getElementById('engine-container');
const btnPlay = document.getElementById('btn-play');
const btnPause = document.getElementById('btn-pause');
const btnRestart = document.getElementById('btn-restart');
const scrubber = document.getElementById('scrubber');
const timeReadout = document.getElementById('time-readout');
const themeSelect = document.getElementById('theme-select');
const sceneStatus = document.getElementById('scene-status');

const engine = new MathproEngine({ container, autoResize: true });
window.demoEngine = engine;
window.renderAtTime = (t) => engine.seek(t);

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

    // Start at t=3.5s so the initial frame immediately showcases 3D shapes, labels, and arrow
    engine.seek(3.5);
    btnPause.disabled = true;
    window.__DEMO_READY__ = true;
  } catch (err) {
    console.error('Failed to initialize Mathpro demo:', err);
    sceneStatus.textContent = `Error: ${err.message}`;
  }
}

bootstrap();
