/**
 * MathproEngine — Reusable declarative 3D/2D educational animation engine.
 * Orchestrates Three.js rendering, GSAP deterministic timelines, themes,
 * cameras, assets, scenes, and extensible visual components.
 */

import * as THREE from 'three';
import { ConfigurationManager } from './ConfigurationManager.js';
import { ThemeManager } from './ThemeManager.js';
import { CameraManager } from './CameraManager.js';
import { AssetManager } from './AssetManager.js';
import { ComponentRegistry } from './ComponentRegistry.js';
import { AnimationManager } from './AnimationManager.js';
import { TimelineManager } from './TimelineManager.js';
import { SceneManager } from './SceneManager.js';
import { ComponentConfigError, registerBuiltInComponents } from '../components/index.js';

export class MathproEngine {
  constructor(options = {}) {
    this.container = options.container || null;
    this.documentRef = options.document || (typeof document !== 'undefined' ? document : null);
    this.windowRef = options.window || (typeof window !== 'undefined' ? window : null);
    this.width = options.width || 1920;
    this.height = options.height || 1080;
    this.pixelRatio = options.pixelRatio ?? null;
    this.autoResize = options.autoResize !== false;
    this._injectedRenderer = options.renderer || null;

    this.configurationManager = new ConfigurationManager();
    this.themeManager = new ThemeManager(options.theme || 'mathpro-default');
    this.cameraManager = new CameraManager(this.width, this.height);
    this.assetManager = new AssetManager();
    this.componentRegistry = new ComponentRegistry();
    this.animationManager = new AnimationManager();
    this.timelineManager = new TimelineManager({ windowRef: this.windowRef });

    if (options.registerBuiltIns !== false) {
      registerBuiltInComponents(this.componentRegistry);
    }

    this.scene = null;
    this.renderer = null;
    this.lights = {};
    this.stageEl = null;
    this.webglLayerEl = null;
    this.vignetteEl = null;
    this.overlayLayerEl = null;
    this.transitionCurtainEl = null;
    this.sceneManager = null;
    this.config = null;
    this.initialized = false;
    this.disposed = false;
    this._resizeObserver = null;
    this._boundResize = null;
    this._lastTransition = { type: 'none', progress: 1 };
    this._themeUnsub = null;
    this._seekUnsub = null;
  }

  init() {
    if (this.initialized) return this;
    this.disposed = false;

    this.scene = new THREE.Scene();
    this.timelineManager.configure({
      duration: this.config?.video?.duration || 10,
      fps: this.config?.video?.fps || 30
    });
    this._setupLayers();
    this._setupRenderer();
    this._setupLighting();

    this.sceneManager = new SceneManager({
      rootScene: this.scene,
      overlayRoot: this.overlayLayerEl,
      transitionCurtain: this.transitionCurtainEl,
      componentRegistry: this.componentRegistry,
      animationManager: this.animationManager,
      cameraManager: this.cameraManager,
      themeManager: this.themeManager,
      assetManager: this.assetManager,
      documentRef: this.documentRef
    });

    this._applyThemeToScene(this.themeManager.getCurrentTheme());
    this._themeUnsub = this.themeManager.onChange((theme) => {
      this._applyThemeToScene(theme);
      if (this.sceneManager) {
        this.sceneManager.applyTheme(theme);
      }
      this.syncAndRender(this.timelineManager.currentTime);
    });

    this._seekUnsub = this.timelineManager.onSeek((time) => {
      this.syncAndRender(time);
    });

    this._setupResizeHandling();
    this.initialized = true;
    return this;
  }

  _setupLayers() {
    if (!this.container || !this.documentRef) return;

    this.stageEl = this.documentRef.createElement('div');
    this.stageEl.className = 'mp-stage';

    this.webglLayerEl = this.documentRef.createElement('div');
    this.webglLayerEl.className = 'mp-webgl-layer';

    this.vignetteEl = this.documentRef.createElement('div');
    this.vignetteEl.className = 'mp-vignette';

    this.overlayLayerEl = this.documentRef.createElement('div');
    this.overlayLayerEl.className = 'mp-overlay-layer';

    // Keep curtain inside overlayLayerEl so stageEl keeps its 3-layer structure
    // (webgl, vignette, overlay) while curtain sits above scene overlays (z-index: 10).
    this.transitionCurtainEl = this.documentRef.createElement('div');
    this.transitionCurtainEl.className = 'mp-transition-curtain';
    this.transitionCurtainEl.style.zIndex = '10';
    this.transitionCurtainEl.style.opacity = '0';
    this.overlayLayerEl.appendChild(this.transitionCurtainEl);

    this.stageEl.appendChild(this.webglLayerEl);
    this.stageEl.appendChild(this.vignetteEl);
    this.stageEl.appendChild(this.overlayLayerEl);
    this.container.appendChild(this.stageEl);

    if (this.container.clientWidth > 0 && this.container.clientHeight > 0) {
      this.width = this.container.clientWidth;
      this.height = this.container.clientHeight;
      this.cameraManager.setAspect(this.width, this.height);
    }
  }

  _setupRenderer() {
    if (this._injectedRenderer) {
      this.renderer = this._injectedRenderer;
    } else {
      this.renderer = new THREE.WebGLRenderer({
        antialias: true,
        powerPreference: 'high-performance',
        preserveDrawingBuffer: true
      });
    }

    this.renderer.setSize(this.width, this.height);
    const dpr = this.pixelRatio ?? Math.min(this.windowRef?.devicePixelRatio || 1, 2);
    if (typeof this.renderer.setPixelRatio === 'function') {
      this.renderer.setPixelRatio(dpr);
    }
    if (this.renderer.shadowMap) {
      this.renderer.shadowMap.enabled = true;
      this.renderer.shadowMap.type = THREE.PCFShadowMap;
    }
    if ('toneMapping' in this.renderer) {
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    }
    if (this.webglLayerEl && this.renderer.domElement) {
      this.webglLayerEl.appendChild(this.renderer.domElement);
    }
  }

  _setupLighting() {
    const hemi = new THREE.HemisphereLight(0x60a5fa, 0x060d1f, 0.8);
    this.scene.add(hemi);

    const key = new THREE.DirectionalLight(0xfff7ed, 2.2);
    key.position.set(10, 18, 11);
    key.castShadow = true;
    key.shadow.mapSize.width = 1024;
    key.shadow.mapSize.height = 1024;
    key.shadow.camera.near = 2;
    key.shadow.camera.far = 50;
    key.shadow.camera.left = -14;
    key.shadow.camera.right = 14;
    key.shadow.camera.top = 14;
    key.shadow.camera.bottom = -14;
    key.shadow.bias = -0.0005;
    this.scene.add(key);

    const rim = new THREE.DirectionalLight(0x38bdf8, 1.15);
    rim.position.set(-12, 8, -10);
    this.scene.add(rim);

    const warmFill = new THREE.PointLight(0xfb923c, 1.25, 28, 1.5);
    warmFill.position.set(5.5, 4.5, -4.0);
    this.scene.add(warmFill);

    const coolFill = new THREE.PointLight(0x38bdf8, 1.15, 28, 1.5);
    coolFill.position.set(-5.5, 4.0, 3.0);
    this.scene.add(coolFill);

    this.lights = { hemi, key, rim, warmFill, coolFill };
  }

  _applyThemeToScene(theme) {
    if (!theme || !this.scene) return;
    const p = theme.palette;
    const l = theme.lighting || {};

    this.scene.background = new THREE.Color(p.sceneBackground || p.background);
    this.scene.fog = new THREE.FogExp2(p.sceneBackground || p.background, l.fogDensity ?? 0.018);

    if (this.lights.hemi) {
      this.lights.hemi.color.set(p.ambientSky || '#60A5FA');
      this.lights.hemi.groundColor.set(p.ambientGround || '#060D1F');
      this.lights.hemi.intensity = l.hemiIntensity ?? 0.8;
    }
    if (this.lights.key) {
      this.lights.key.color.set(p.keyLight || '#FFF7ED');
      this.lights.key.intensity = l.keyIntensity ?? 2.2;
    }
    if (this.lights.rim) {
      this.lights.rim.color.set(p.rimLight || '#38BDF8');
      this.lights.rim.intensity = l.rimIntensity ?? 1.15;
    }
    if (this.lights.warmFill) {
      this.lights.warmFill.color.set(p.warmFill || '#FB923C');
      this.lights.warmFill.intensity = l.fillIntensity ?? 1.25;
    }
    if (this.lights.coolFill) {
      this.lights.coolFill.color.set(p.coolFill || '#38BDF8');
      this.lights.coolFill.intensity = l.fillIntensity ?? 1.15;
    }
    if (this.renderer && 'toneMappingExposure' in this.renderer) {
      this.renderer.toneMappingExposure = l.exposure ?? 1.18;
    }
    if (this.stageEl) {
      this.themeManager.applyToDOM(this.stageEl);
    }
  }

  _setupResizeHandling() {
    if (!this.autoResize) return;
    if (typeof ResizeObserver !== 'undefined' && this.container) {
      this._resizeObserver = new ResizeObserver((entries) => {
        for (const entry of entries) {
          const { width, height } = entry.contentRect;
          if (width > 0 && height > 0) this.resize(width, height);
        }
      });
      this._resizeObserver.observe(this.container);
    } else if (this.windowRef && typeof this.windowRef.addEventListener === 'function') {
      this._boundResize = () => {
        const w = this.container?.clientWidth || this.windowRef.innerWidth || this.width;
        const h = this.container?.clientHeight || this.windowRef.innerHeight || this.height;
        if (w > 0 && h > 0) this.resize(w, h);
      };
      this.windowRef.addEventListener('resize', this._boundResize);
    }
  }

  _validateRuntimeDefinitions(loadedConfig) {
    for (const sceneConfig of loadedConfig.scenes || []) {
      for (const compConfig of sceneConfig.components || []) {
        const ComponentClass = this.componentRegistry.resolveClass(compConfig);
        if (!ComponentClass) {
          const requestedName =
            compConfig.type === 'custom' && typeof compConfig.props?.component === 'string'
              ? compConfig.props.component
              : compConfig.type;
          throw new ComponentConfigError(
            `Unknown component type '${requestedName}' in scene '${sceneConfig.id}'. Registered types: ${this.componentRegistry.listTypes().join(', ')}`,
            compConfig.id,
            requestedName
          );
        }
        if (typeof ComponentClass.validateProps === 'function') {
          ComponentClass.validateProps(compConfig.props || {}, compConfig);
        }
      }
      for (const animSpec of sceneConfig.animations || []) {
        if (!this.animationManager.has(animSpec.type)) {
          throw new Error(
            `Unknown animation type '${animSpec.type}' for target '${animSpec.target}' in scene '${sceneConfig.id}'.`
          );
        }
      }
    }
  }

  async loadConfig(configOrUrl, { assetBaseUrl = '', onBeforeFinalize = null } = {}) {
    if (!this.initialized) this.init();

    const loaded =
      typeof configOrUrl === 'string'
        ? await this.configurationManager.loadFromUrl(configOrUrl)
        : this.configurationManager.load(configOrUrl);

    // Pre-validate component types, component props, and animation types BEFORE
    // mutating or disposing the currently loaded lesson.
    this._validateRuntimeDefinitions(loaded);

    this.timelineManager.pause();
    this.sceneManager.dispose();

    this.config = loaded;
    this.themeManager.applyConfig(loaded.theme);
    this.assetManager.registerDeclarations(loaded.assets);

    if (loaded.assets.length > 0 && assetBaseUrl) {
      await this.assetManager.preloadAll(assetBaseUrl);
    }

    const timeline = this.timelineManager.configure({
      duration: loaded.video.duration,
      fps: loaded.video.fps
    });

    this.cameraManager.reset();
    try {
      this.sceneManager.buildScenes(loaded, timeline, {
        engine: this,
        duration: loaded.video.duration,
        fps: loaded.video.fps,
        width: this.width,
        height: this.height
      });
      if (typeof onBeforeFinalize === 'function') {
        onBeforeFinalize(timeline, this);
      }
    } catch (err) {
      this.sceneManager.dispose();
      this.timelineManager.configure({ duration: 10, fps: 30 });
      this.config = null;
      throw err;
    }

    this.timelineManager.finalize();
    return this;
  }

  syncAndRender(time) {
    if (!this.initialized || !this.sceneManager) return;
    this.cameraManager.applyState();
    const { transition } = this.sceneManager.syncAtTime(time, {
      engine: this,
      duration: this.timelineManager.duration,
      fps: this.timelineManager.fps,
      width: this.width,
      height: this.height
    });
    this._lastTransition = transition;
    this.render();
  }

  render() {
    if (!this.renderer || !this.scene) return;
    this.renderer.render(this.scene, this.cameraManager.getActiveCamera());
  }

  resize(width, height) {
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return;
    this.width = width;
    this.height = height;
    this.cameraManager.setAspect(width, height);
    if (this.renderer && typeof this.renderer.setSize === 'function') {
      this.renderer.setSize(width, height);
    }
    if (this.initialized) {
      this.syncAndRender(this.timelineManager.currentTime);
    }
  }

  seek(time) {
    if (!this.initialized) this.init();
    return this.timelineManager.seek(time);
  }

  seekFrame(frameIndex) {
    if (!this.initialized) this.init();
    return this.timelineManager.seekFrame(frameIndex);
  }

  play() {
    this.timelineManager.play();
  }

  pause() {
    this.timelineManager.pause();
  }

  togglePlay() {
    return this.timelineManager.togglePlay();
  }

  restart() {
    this.timelineManager.restart();
  }

  setTheme(name, overrides = {}) {
    return this.themeManager.setTheme(name, overrides);
  }

  getStateSnapshot() {
    return {
      time: Number(this.timelineManager.currentTime.toFixed(6)),
      frame: this.timelineManager.timeToFrameIndex(this.timelineManager.currentTime),
      activeSceneId: this.sceneManager ? this.sceneManager.activeSceneId : null,
      theme: this.themeManager.getCurrentTheme().name,
      camera: this.cameraManager.getState(),
      projectionMatrix: Array.from(this.cameraManager.getActiveCamera().projectionMatrix.elements).map((n) =>
        Number(n.toFixed(6))
      ),
      transition: { ...this._lastTransition },
      scenes: this.sceneManager ? this.sceneManager.getSnapshot() : []
    };
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;

    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    if (this._boundResize && this.windowRef && typeof this.windowRef.removeEventListener === 'function') {
      this.windowRef.removeEventListener('resize', this._boundResize);
      this._boundResize = null;
    }
    if (this._themeUnsub) {
      this._themeUnsub();
      this._themeUnsub = null;
    }
    if (this._seekUnsub) {
      this._seekUnsub();
      this._seekUnsub = null;
    }

    this.timelineManager.dispose();
    if (this.sceneManager) {
      this.sceneManager.dispose();
      this.sceneManager = null;
    }
    this.assetManager.dispose();

    if (this.renderer && typeof this.renderer.dispose === 'function') {
      this.renderer.dispose();
    }
    if (this.stageEl && this.stageEl.parentNode) {
      this.stageEl.parentNode.removeChild(this.stageEl);
    }
    this.stageEl = null;
    this.webglLayerEl = null;
    this.vignetteEl = null;
    this.overlayLayerEl = null;
    this.transitionCurtainEl = null;
    this.scene = null;
    this.lights = {};
    this.initialized = false;
  }
}
