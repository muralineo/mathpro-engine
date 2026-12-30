/**
 * BaseComponent — Abstract lifecycle base class for all Mathpro visual components.
 *
 * Every component implements:
 *   - create(context)
 *   - update(context)
 *   - animate(timeline, spec, absStart, animationManager)
 *   - seek(localTime, context)
 *   - dispose()
 */

export class ComponentConfigError extends Error {
  constructor(message, componentId = null, componentType = null) {
    super(message);
    this.name = 'ComponentConfigError';
    this.componentId = componentId;
    this.componentType = componentType;
  }
}

function isSharedResource(resource) {
  return Boolean(resource && typeof resource === 'object' && resource.userData?.shared === true);
}

export function disposeObject3D(root) {
  if (!root || typeof root.traverse !== 'function') return;
  const geometries = new Set();
  const materials = new Set();
  const textures = new Set();

  root.traverse((node) => {
    if (node.geometry && typeof node.geometry.dispose === 'function' && !isSharedResource(node.geometry)) {
      geometries.add(node.geometry);
    }
    if (node.material) {
      const matList = Array.isArray(node.material) ? node.material : [node.material];
      for (const mat of matList) {
        if (!mat) continue;
        if (!isSharedResource(mat)) {
          materials.add(mat);
        }
        for (const key of ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'emissiveMap', 'alphaMap']) {
          if (mat[key] && typeof mat[key].dispose === 'function' && !isSharedResource(mat[key])) {
            textures.add(mat[key]);
          }
        }
      }
    }
  });

  for (const tex of textures) tex.dispose();
  for (const mat of materials) mat.dispose();
  for (const geo of geometries) geo.dispose();
}

export function setLineDrawProgress(lineObj, progress) {
  if (!lineObj?.geometry) return;
  const posAttr = lineObj.geometry.getAttribute?.('position');
  if (!posAttr) return;
  const clamped = Math.max(0, Math.min(1, progress));
  const count = Math.round(posAttr.count * clamped);
  lineObj.geometry.setDrawRange(0, count);
}

export class BaseComponent {
  static componentType = 'base';

  static validateProps(props, config) {
    if (props !== undefined && (props === null || typeof props !== 'object' || Array.isArray(props))) {
      throw new ComponentConfigError(
        `Component '${config?.id}' props must be an object.`,
        config?.id,
        config?.type
      );
    }
  }

  constructor(config, context = {}) {
    if (!config || typeof config.id !== 'string' || !config.id.trim()) {
      throw new ComponentConfigError('Component requires a non-empty string id.');
    }
    this.id = config.id;
    this.type = config.type || this.constructor.componentType;
    this.config = config;
    this.props = { ...(config.props || {}) };
    this.assetRef = config.assetRef || null;
    this.context = context;

    this.object3D = null;
    this.element = null;
    this.created = false;
    this.disposed = false;

    const initialPos = Array.isArray(this.props.position) ? this.props.position : [0, 0, 0];
    const initialRot = Array.isArray(this.props.rotation) ? this.props.rotation : [0, 0, 0];
    const initialOpacity = Number.isFinite(this.props.initialOpacity) ? this.props.initialOpacity : 1;
    const initialScale = Number.isFinite(this.props.initialScale) ? this.props.initialScale : 1;

    this.state = {
      visible: this.props.initialVisible !== false,
      opacity: initialOpacity,
      x: Number.isFinite(initialPos[0]) ? initialPos[0] : 0,
      y: Number.isFinite(initialPos[1]) ? initialPos[1] : 0,
      z: Number.isFinite(initialPos[2]) ? initialPos[2] : 0,
      rx: Number.isFinite(initialRot[0]) ? initialRot[0] : 0,
      ry: Number.isFinite(initialRot[1]) ? initialRot[1] : 0,
      rz: Number.isFinite(initialRot[2]) ? initialRot[2] : 0,
      scale: initialScale,
      offsetX: 0,
      offsetY: 0,
      drawProgress: Number.isFinite(this.props.initialDrawProgress) ? this.props.initialDrawProgress : 1,
      revealProgress: Number.isFinite(this.props.initialRevealProgress) ? this.props.initialRevealProgress : 1,
      stepProgress: Number.isFinite(this.props.initialStepProgress) ? this.props.initialStepProgress : 1,
      counterValue: Number.isFinite(this.props.initialCounterValue) ? this.props.initialCounterValue : 0,
      emissiveBoost: 0
    };
  }

  createElement(doc, tag, className = '') {
    if (!doc || typeof doc.createElement !== 'function') return null;
    const el = doc.createElement(tag);
    if (className) el.className = className;
    if (typeof el.setAttribute === 'function') {
      el.setAttribute('data-component-id', this.id);
      el.setAttribute('data-component-type', this.type);
    }
    return el;
  }

  applyTransformToObject3D() {
    if (!this.object3D) return;
    this.object3D.position.set(this.state.x, this.state.y, this.state.z);
    this.object3D.rotation.set(this.state.rx, this.state.ry, this.state.rz);
    const s = Math.max(0.0001, this.state.scale);
    this.object3D.scale.set(s, s, s);
    this.object3D.visible = this.state.visible && this.state.opacity > 0.001;
  }

  applyTransformToElement(baseTransform = '') {
    if (!this.element) return;
    const clampedOpacity = Math.max(0, Math.min(1, this.state.opacity));
    this.element.style.opacity = String(clampedOpacity);
    this.element.style.visibility = this.state.visible && clampedOpacity > 0.001 ? 'visible' : 'hidden';

    const transforms = [];
    if (baseTransform) transforms.push(baseTransform);
    if (this.state.offsetX !== 0 || this.state.offsetY !== 0) {
      transforms.push(`translate(${this.state.offsetX.toFixed(2)}px, ${this.state.offsetY.toFixed(2)}px)`);
    }
    if (this.state.scale !== 1) {
      transforms.push(`scale(${this.state.scale.toFixed(4)})`);
    }
    this.element.style.transform = transforms.join(' ');
  }

  create(/* context */) {
    this.created = true;
    this.disposed = false;
    return this;
  }

  update(/* context */) {
    // Subclasses override to apply `this.state` to DOM / Three.js objects
  }

  animate(timeline, spec, absStart, animationManager) {
    if (!animationManager) {
      throw new Error(`AnimationManager is required to animate component '${this.id}'.`);
    }
    animationManager.schedule(timeline, this, spec, absStart);
  }

  seek(/* localTime, context */) {
    // Deterministic per-timestamp hook; subclasses may update derived state here
  }

  applyTheme(/* theme, themeManager */) {
    // Optional hook for live theme switching
  }

  getStateSnapshot() {
    const clean = {};
    for (const [k, v] of Object.entries(this.state)) {
      if (!k.startsWith('_')) clean[k] = v;
    }
    return clean;
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    if (this.object3D) {
      disposeObject3D(this.object3D);
      if (this.object3D.parent) {
        this.object3D.parent.remove(this.object3D);
      }
      this.object3D = null;
    }
    if (this.element && this.element.parentNode) {
      this.element.parentNode.removeChild(this.element);
    }
    this.element = null;
  }
}
