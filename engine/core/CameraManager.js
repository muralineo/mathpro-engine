/**
 * CameraManager — Dual Perspective/Orthographic camera controller with
 * deterministic matrix blending and world-to-screen projection.
 */

import * as THREE from 'three';

const DEFAULT_CAMERA_STATE = {
  px: 0,
  py: 7,
  pz: 14,
  tx: 0,
  ty: 0.5,
  tz: 0,
  fov: 38,
  orthoBlend: 0
};

export class CameraManager {
  constructor(width = 1920, height = 1080) {
    this.width = width;
    this.height = height;
    this.near = 0.1;
    this.far = 250;

    this.perspCam = new THREE.PerspectiveCamera(DEFAULT_CAMERA_STATE.fov, width / height, this.near, this.far);
    this.orthoCam = new THREE.OrthographicCamera(-10, 10, 10, -10, this.near, this.far);
    this.activeCam = new THREE.PerspectiveCamera(DEFAULT_CAMERA_STATE.fov, width / height, this.near, this.far);

    this.state = { ...DEFAULT_CAMERA_STATE };
    this._pos = new THREE.Vector3();
    this._tgt = new THREE.Vector3();
    this._proj = new THREE.Vector3();
    this.applyState();
  }

  setAspect(width, height) {
    if (width <= 0 || height <= 0) return;
    this.width = width;
    this.height = height;
    this.applyState();
  }

  setState(partial = {}) {
    if (Array.isArray(partial.position)) {
      this.state.px = partial.position[0];
      this.state.py = partial.position[1];
      this.state.pz = partial.position[2];
    }
    if (Array.isArray(partial.target)) {
      this.state.tx = partial.target[0];
      this.state.ty = partial.target[1];
      this.state.tz = partial.target[2];
    }
    if (Number.isFinite(partial.px)) this.state.px = partial.px;
    if (Number.isFinite(partial.py)) this.state.py = partial.py;
    if (Number.isFinite(partial.pz)) this.state.pz = partial.pz;
    if (Number.isFinite(partial.tx)) this.state.tx = partial.tx;
    if (Number.isFinite(partial.ty)) this.state.ty = partial.ty;
    if (Number.isFinite(partial.tz)) this.state.tz = partial.tz;
    if (Number.isFinite(partial.fov)) this.state.fov = partial.fov;
    if (Number.isFinite(partial.orthoBlend)) {
      this.state.orthoBlend = Math.max(0, Math.min(1, partial.orthoBlend));
    }
    if (partial.mode === 'orthographic' && !Number.isFinite(partial.orthoBlend)) {
      this.state.orthoBlend = 1;
    } else if (partial.mode === 'perspective' && !Number.isFinite(partial.orthoBlend)) {
      this.state.orthoBlend = 0;
    }
    this.applyState();
  }

  getState() {
    const { px, py, pz, tx, ty, tz, fov, orthoBlend } = this.state;
    return { px, py, pz, tx, ty, tz, fov, orthoBlend };
  }

  getMode() {
    const b = Math.max(0, Math.min(1, this.state.orthoBlend));
    if (b <= 0.0001) return 'perspective';
    if (b >= 0.9999) return 'orthographic';
    return 'blend';
  }

  getActiveCamera() {
    return this.activeCam;
  }

  reset(initialState = {}) {
    this.state = { ...DEFAULT_CAMERA_STATE };
    this.setState(initialState);
  }

  applyState() {
    const aspect = this.width / Math.max(1, this.height);
    const { px, py, pz, tx, ty, tz, fov } = this.state;
    const blend = Math.max(0, Math.min(1, this.state.orthoBlend));

    this._pos.set(px, py, pz);
    this._tgt.set(tx, ty, tz);
    const dist = Math.max(0.5, this._pos.distanceTo(this._tgt));

    this.perspCam.fov = fov;
    this.perspCam.aspect = aspect;
    this.perspCam.position.copy(this._pos);
    this.perspCam.lookAt(this._tgt);
    this.perspCam.updateProjectionMatrix();
    this.perspCam.updateMatrixWorld();

    const frustumH = 2.0 * dist * Math.tan(THREE.MathUtils.degToRad(fov * 0.5));
    const frustumW = frustumH * aspect;
    this.orthoCam.left = -frustumW / 2;
    this.orthoCam.right = frustumW / 2;
    this.orthoCam.top = frustumH / 2;
    this.orthoCam.bottom = -frustumH / 2;
    this.orthoCam.position.copy(this._pos);
    this.orthoCam.lookAt(this._tgt);
    this.orthoCam.updateProjectionMatrix();
    this.orthoCam.updateMatrixWorld();

    this.activeCam.position.copy(this._pos);
    this.activeCam.lookAt(this._tgt);
    this.activeCam.updateMatrixWorld();

    if (blend <= 0.0001) {
      this.activeCam.projectionMatrix.copy(this.perspCam.projectionMatrix);
    } else if (blend >= 0.9999) {
      this.activeCam.projectionMatrix.copy(this.orthoCam.projectionMatrix);
    } else {
      // Distance-normalized homogeneous matrix interpolation:
      // Multiplying the orthographic matrix O by positive scalar `dist` represents
      // the exact same projection while matching P's target-plane scale (so M[0], M[5]
      // stay constant, determinant remains well-conditioned, and depth stays monotonic).
      const pe = this.perspCam.projectionMatrix.elements;
      const oe = this.orthoCam.projectionMatrix.elements;
      const ae = this.activeCam.projectionMatrix.elements;
      for (let i = 0; i < 16; i += 1) {
        ae[i] = pe[i] * (1 - blend) + (oe[i] * dist) * blend;
      }
    }
    this.activeCam.projectionMatrixInverse.copy(this.activeCam.projectionMatrix).invert();
  }

  _extractVars(spec) {
    const vars = {};
    if (Array.isArray(spec.position)) {
      vars.px = spec.position[0];
      vars.py = spec.position[1];
      vars.pz = spec.position[2];
    }
    if (Array.isArray(spec.target)) {
      vars.tx = spec.target[0];
      vars.ty = spec.target[1];
      vars.tz = spec.target[2];
    }
    if (Number.isFinite(spec.fov)) vars.fov = spec.fov;
    if (Number.isFinite(spec.orthoBlend)) {
      vars.orthoBlend = Math.max(0, Math.min(1, spec.orthoBlend));
    } else if (spec.mode === 'orthographic') {
      vars.orthoBlend = 1;
    } else if (spec.mode === 'perspective') {
      vars.orthoBlend = 0;
    }
    return vars;
  }

  scheduleSceneCamera(timeline, sceneConfig, isFirstScene = false) {
    const cam = sceneConfig.camera;
    if (!cam) return;

    const sceneStart = sceneConfig.start || 0;
    const baseVars = this._extractVars(cam);

    if (Object.keys(baseVars).length > 0) {
      if (isFirstScene && sceneStart === 0) {
        this.setState(baseVars);
      } else {
        timeline.set(this.state, baseVars, sceneStart);
      }
    }

    const keyframes = Array.isArray(cam.keyframes) ? cam.keyframes : [];
    for (const kf of keyframes) {
      const kfVars = this._extractVars(kf);
      if (Object.keys(kfVars).length === 0) continue;
      const at = sceneStart + (kf.at || 0);
      const duration = kf.duration ?? 0;
      if (duration <= 0) {
        timeline.set(this.state, kfVars, at);
      } else {
        timeline.to(
          this.state,
          {
            ...kfVars,
            duration,
            ease: kf.ease || 'power2.inOut',
            immediateRender: false
          },
          at
        );
      }
    }
  }

  projectToScreen(worldPos, width = this.width, height = this.height) {
    if (Array.isArray(worldPos)) {
      this._proj.set(worldPos[0] ?? 0, worldPos[1] ?? 0, worldPos[2] ?? 0);
    } else {
      this._proj.set(worldPos.x ?? 0, worldPos.y ?? 0, worldPos.z ?? 0);
    }
    this._proj.project(this.activeCam);
    const x = (this._proj.x * 0.5 + 0.5) * width;
    const y = (-this._proj.y * 0.5 + 0.5) * height;
    const visible = this._proj.z >= -1 && this._proj.z <= 1;
    return { x, y, visible, ndcZ: this._proj.z };
  }
}
