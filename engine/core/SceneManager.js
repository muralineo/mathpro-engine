/**
 * SceneManager — Manages declarative scenes, component instantiation,
 * per-scene 3D groups and 2D overlays, camera scheduling, and transitions.
 */

import * as THREE from 'three';

export class SceneManager {
  constructor({
    rootScene,
    overlayRoot,
    transitionCurtain = null,
    componentRegistry,
    animationManager,
    cameraManager,
    themeManager,
    assetManager,
    documentRef
  }) {
    this.rootScene = rootScene;
    this.overlayRoot = overlayRoot;
    this.transitionCurtain = transitionCurtain;
    this.componentRegistry = componentRegistry;
    this.animationManager = animationManager;
    this.cameraManager = cameraManager;
    this.themeManager = themeManager;
    this.assetManager = assetManager;
    this.documentRef = documentRef || (typeof document !== 'undefined' ? document : null);
    this.scenes = [];
    this.scenesById = new Map();
    this.activeSceneId = null;
    this.persistentGroup = null;
    this.persistentOverlay = null;
    this.persistentEntries = [];
  }

  buildScenes(config, timeline, engineContext = {}) {
    this.dispose();

    const ordered = [...(config.scenes || [])].sort((a, b) => a.start - b.start);
    const sceneEndsById = new Map(ordered.map((s) => [s.id, s.start + s.duration]));
    const hasPersistent = ordered.some((s) =>
      (s.components || []).some((c) => Boolean(c.props?.persist) || typeof c.props?.persistUntil === 'string')
    );

    if (hasPersistent) {
      this.persistentGroup = new THREE.Group();
      this.persistentGroup.name = 'scene:persistent';
      this.persistentGroup.visible = false;
      this.rootScene.add(this.persistentGroup);

      if (this.overlayRoot && this.documentRef && typeof this.documentRef.createElement === 'function') {
        const pOverlay = this.documentRef.createElement('div');
        pOverlay.className = 'mp-scene-overlay mp-persistent-overlay';
        if (typeof pOverlay.setAttribute === 'function') {
          pOverlay.setAttribute('data-scene-id', 'persistent');
        }
        pOverlay.style.display = 'none';
        pOverlay.style.opacity = '1';
        this.overlayRoot.appendChild(pOverlay);
        this.persistentOverlay = pOverlay;
      }
    }

    ordered.forEach((sceneConfig, index) => {
      const group = new THREE.Group();
      group.name = `scene:${sceneConfig.id}`;
      group.visible = false;
      this.rootScene.add(group);

      const overlay = this._createOverlayContainer(sceneConfig.id);
      if (this.overlayRoot && overlay) {
        this.overlayRoot.appendChild(overlay);
      }

      const components = [];
      const componentsById = new Map();
      const sceneRecord = {
        id: sceneConfig.id,
        index,
        config: sceneConfig,
        start: sceneConfig.start,
        duration: sceneConfig.duration,
        end: sceneConfig.start + sceneConfig.duration,
        transition: sceneConfig.transition || { type: 'none', duration: 0 },
        group,
        overlay,
        components,
        componentsById
      };

      // Schedule scene camera keyframes first
      this.cameraManager.scheduleSceneCamera(timeline, sceneConfig, index === 0);

      // Instantiate components using the extensible registry
      for (const compConfig of sceneConfig.components || []) {
        const compContext = {
          ...engineContext,
          scene: sceneRecord,
          sceneGroup: group,
          overlayContainer: overlay,
          themeManager: this.themeManager,
          cameraManager: this.cameraManager,
          assetManager: this.assetManager,
          documentRef: this.documentRef,
          video: config.video,
          sceneCount: ordered.length
        };
        const instance = this.componentRegistry.create(compConfig, compContext);
        instance.create(compContext);
        const persist = Boolean(compConfig.props?.persist) || typeof compConfig.props?.persistUntil === 'string';
        if (persist) {
          const untilId = compConfig.props?.persistUntil;
          const persistEnd =
            typeof untilId === 'string' && sceneEndsById.has(untilId)
              ? sceneEndsById.get(untilId)
              : Infinity;
          if (instance.object3D) {
            this.persistentGroup.add(instance.object3D);
          }
          if (instance.element && this.persistentOverlay) {
            this.persistentOverlay.appendChild(instance.element);
          }
          this.persistentEntries.push({
            comp: instance,
            ownerScene: sceneRecord,
            start: sceneRecord.start,
            end: persistEnd
          });
        } else {
          if (instance.object3D) {
            group.add(instance.object3D);
          }
          if (instance.element && overlay) {
            overlay.appendChild(instance.element);
          }
        }
        components.push(instance);
        componentsById.set(compConfig.id, instance);
      }

      // Schedule declarative animations for this scene
      for (const animSpec of sceneConfig.animations || []) {
        const target = componentsById.get(animSpec.target);
        if (!target) {
          throw new Error(`Unknown animation target '${animSpec.target}' in scene '${sceneConfig.id}'.`);
        }
        const absStart = sceneConfig.start + (animSpec.at || 0);
        target.animate(timeline, animSpec, absStart, this.animationManager);
      }

      this.scenes.push(sceneRecord);
      this.scenesById.set(sceneRecord.id, sceneRecord);
    });
  }

  _createOverlayContainer(sceneId) {
    if (!this.documentRef || typeof this.documentRef.createElement !== 'function') return null;
    const el = this.documentRef.createElement('div');
    el.className = 'mp-scene-overlay';
    if (typeof el.setAttribute === 'function') {
      el.setAttribute('data-scene-id', sceneId);
    }
    el.style.display = 'none';
    el.style.opacity = '0';
    return el;
  }

  getActiveSceneAt(time) {
    if (this.scenes.length === 0) return null;
    for (const s of this.scenes) {
      if (time >= s.start - 1e-6 && time < s.end - 1e-6) {
        return s;
      }
    }
    const last = this.scenes[this.scenes.length - 1];
    if (Math.abs(time - last.end) <= 1e-6) {
      return last;
    }
    return null;
  }

  getScene(id) {
    return this.scenesById.get(id) || null;
  }

  getComponent(sceneId, componentId) {
    const scene = this.scenesById.get(sceneId);
    return scene ? scene.componentsById.get(componentId) || null : null;
  }

  computeTransitionState(scene, time) {
    const trans = scene.transition || { type: 'none', duration: 0 };
    const localTime = time - scene.start;
    const dur = Math.max(0, trans.duration || 0);

    if (trans.type === 'none' || trans.type === 'camera_bridge' || dur <= 0 || localTime >= dur) {
      return { type: trans.type, progress: 1, overlayOpacity: 1, clipPath: '' };
    }

    const p = Math.max(0, Math.min(1, localTime / dur));
    if (trans.type === 'fade') {
      return { type: 'fade', progress: p, overlayOpacity: p, clipPath: '' };
    }
    if (trans.type === 'wipe') {
      const rightInset = ((1 - p) * 100).toFixed(2);
      return { type: 'wipe', progress: p, overlayOpacity: 1, clipPath: `inset(0 ${rightInset}% 0 0)` };
    }
    return { type: trans.type, progress: 1, overlayOpacity: 1, clipPath: '' };
  }

  _applyCurtain(transitionState) {
    if (!this.transitionCurtain) return;
    if (transitionState.type === 'fade' && transitionState.progress < 1) {
      this.transitionCurtain.style.opacity = String(1 - transitionState.progress);
      this.transitionCurtain.style.clipPath = '';
    } else if (transitionState.type === 'wipe' && transitionState.progress < 1) {
      const leftInset = (transitionState.progress * 100).toFixed(2);
      this.transitionCurtain.style.opacity = '1';
      this.transitionCurtain.style.clipPath = `inset(0 0 0 ${leftInset}%)`;
    } else {
      this.transitionCurtain.style.opacity = '0';
      this.transitionCurtain.style.clipPath = '';
    }
  }

  syncAtTime(time, engineContext = {}) {
    const active = this.getActiveSceneAt(time);
    this.activeSceneId = active ? active.id : null;

    let transitionState = { type: 'none', progress: 1, overlayOpacity: 1, clipPath: '' };

    for (const scene of this.scenes) {
      const isActive = active && scene.id === active.id;
      scene.group.visible = Boolean(isActive);

      if (scene.overlay) {
        scene.overlay.style.display = isActive ? 'block' : 'none';
      }

      if (isActive) {
        transitionState = this.computeTransitionState(scene, time);
        if (scene.overlay) {
          // When transitionCurtain is mounted, it fades both 3D WebGL and 2D overlays uniformly;
          // keep overlay opacity at 1 during 'fade' to avoid double-fading (p * p).
          const overlayOpacity =
            this.transitionCurtain && transitionState.type === 'fade' ? 1 : transitionState.overlayOpacity;
          scene.overlay.style.opacity = String(overlayOpacity);
          scene.overlay.style.clipPath = transitionState.clipPath;
        }
        const localTime = Math.max(0, Math.min(scene.duration, time - scene.start));
        const seekCtx = {
          ...engineContext,
          scene,
          time,
          localTime,
          sceneIndex: scene.index,
          sceneCount: this.scenes.length,
          duration: engineContext.duration ?? scene.end,
          cameraManager: this.cameraManager,
          themeManager: this.themeManager,
          transition: transitionState
        };
        for (const comp of scene.components) {
          if (comp.props?.persist || typeof comp.props?.persistUntil === 'string') continue;
          comp.seek(localTime, seekCtx);
          comp.update(seekCtx);
        }
      } else if (scene.overlay) {
        scene.overlay.style.opacity = '0';
        scene.overlay.style.clipPath = '';
      }
    }

    // Deterministically synchronize cross-scene persistent components
    if (this.persistentGroup) {
      this.persistentGroup.visible = Boolean(active);
    }
    if (this.persistentOverlay) {
      this.persistentOverlay.style.display = active ? 'block' : 'none';
    }
    for (const entry of this.persistentEntries) {
      const { comp, ownerScene, start, end } = entry;
      const inWindow = Boolean(active) && time >= start - 1e-6 && time <= end + 1e-6;
      if (inWindow) {
        const persistCtx = {
          ...engineContext,
          scene: active || ownerScene,
          ownerScene,
          time,
          localTime: Math.max(0, time - start),
          sceneIndex: active ? active.index : ownerScene.index,
          sceneCount: this.scenes.length,
          duration: engineContext.duration ?? ownerScene.end,
          cameraManager: this.cameraManager,
          themeManager: this.themeManager,
          transition: transitionState
        };
        comp.seek(persistCtx.localTime, persistCtx);
        comp.update(persistCtx);
      } else {
        if (comp.object3D) comp.object3D.visible = false;
        if (comp.element) comp.element.style.visibility = 'hidden';
      }
    }

    this._applyCurtain(transitionState);
    return { activeScene: active, transition: transitionState };
  }

  applyTheme(theme) {
    for (const scene of this.scenes) {
      for (const comp of scene.components) {
        if (typeof comp.applyTheme === 'function') {
          comp.applyTheme(theme, this.themeManager);
        }
      }
    }
  }

  getSnapshot() {
    return this.scenes.map((scene) => ({
      id: scene.id,
      visible: scene.group.visible,
      components: scene.components.map((c) => ({
        id: c.id,
        type: c.type,
        state: typeof c.getStateSnapshot === 'function' ? c.getStateSnapshot() : { ...c.state }
      }))
    }));
  }

  dispose() {
    for (const scene of this.scenes) {
      for (const comp of scene.components) {
        comp.dispose();
      }
      if (scene.group.parent) {
        scene.group.parent.remove(scene.group);
      }
      if (scene.overlay && scene.overlay.parentNode) {
        scene.overlay.parentNode.removeChild(scene.overlay);
      }
    }
    if (this.persistentGroup && this.persistentGroup.parent) {
      this.persistentGroup.parent.remove(this.persistentGroup);
    }
    this.persistentGroup = null;
    if (this.persistentOverlay && this.persistentOverlay.parentNode) {
      this.persistentOverlay.parentNode.removeChild(this.persistentOverlay);
    }
    this.persistentOverlay = null;
    this.persistentEntries = [];
    this.scenes = [];
    this.scenesById.clear();
    this.activeSceneId = null;
  }
}
