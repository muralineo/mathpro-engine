/**
 * Label3D — 3D world-space anchor projected deterministically into the 2D overlay layer.
 * Variants: 'pill', 'angle-badge', 'card', 'plain'.
 */

import { BaseComponent, ComponentConfigError } from './BaseComponent.js';

const VALID_VARIANTS = new Set(['pill', 'angle-badge', 'card', 'plain']);

export class Label3D extends BaseComponent {
  static componentType = 'label_3d';

  static validateProps(props, config) {
    super.validateProps(props, config);
    if (!Array.isArray(props.anchor) || props.anchor.length !== 3 || !props.anchor.every(Number.isFinite)) {
      throw new ComponentConfigError(
        `Label3D '${config?.id}' requires props.anchor as a [x, y, z] numeric array.`,
        config?.id,
        Label3D.componentType
      );
    }
    const hasContent =
      (typeof props.text === 'string' && props.text.trim().length > 0) ||
      (typeof props.title === 'string' && props.title.trim().length > 0);
    if (!hasContent) {
      throw new ComponentConfigError(
        `Label3D '${config?.id}' requires props.text or props.title.`,
        config?.id,
        Label3D.componentType
      );
    }
    if (props.variant && !VALID_VARIANTS.has(props.variant)) {
      throw new ComponentConfigError(
        `Label3D '${config?.id}' has invalid variant '${props.variant}'.`,
        config?.id,
        Label3D.componentType
      );
    }
  }

  create(context = this.context) {
    super.create(context);
    const doc = context.documentRef;
    const theme = context.themeManager;
    const root = this.createElement(doc, 'div', 'mp-label-3d');
    if (!root) return this;

    const variant = this.props.variant || 'pill';
    const accent = theme ? theme.resolveColor(this.props.color || 'cyan') : '#38BDF8';
    root.style.setProperty('--mp-accent-color', accent);

    if (variant === 'angle-badge') {
      const badge = doc.createElement('div');
      badge.className = 'mp-label-badge';
      badge.textContent = this.props.text || this.props.title;
      root.appendChild(badge);
    } else if (variant === 'card') {
      const card = doc.createElement('div');
      card.className = 'mp-label-card';
      if (this.props.title) {
        const title = doc.createElement('div');
        title.className = 'mp-label-card-title';
        title.textContent = this.props.title;
        card.appendChild(title);
      }
      const math = doc.createElement('div');
      math.className = 'mp-label-card-math';
      math.textContent = this.props.math || this.props.text || '';
      card.appendChild(math);
      root.appendChild(card);
    } else if (variant === 'plain') {
      const plain = doc.createElement('div');
      plain.className = 'mp-label-plain';
      plain.textContent = this.props.text || this.props.title;
      root.appendChild(plain);
    } else {
      const pill = doc.createElement('div');
      pill.className = 'mp-label-pill';
      const dot = doc.createElement('span');
      dot.className = 'mp-label-dot';
      const span = doc.createElement('span');
      span.textContent = this.props.text || this.props.title;
      pill.appendChild(dot);
      pill.appendChild(span);
      root.appendChild(pill);
    }

    this.lastScreenPos = { x: 0, y: 0, visible: true };
    this.element = root;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    if (!this.element) return;
    this.element.style.setProperty('--mp-accent-color', themeManager.resolveColor(this.props.color || 'cyan'));
  }

  update(context = this.context) {
    if (!this.element) return;
    const cam = context.cameraManager;
    const w = context.width || 1920;
    const h = context.height || 1080;
    const anchor = this.props.anchor;
    const worldPos = [anchor[0] + this.state.x, anchor[1] + this.state.y, anchor[2] + this.state.z];

    if (cam && typeof cam.projectToScreen === 'function') {
      this.lastScreenPos = cam.projectToScreen(worldPos, w, h);
    }

    const { x, y, visible } = this.lastScreenPos;
    const opacity = visible ? Math.max(0, Math.min(1, this.state.opacity)) : 0;
    this.element.style.opacity = String(opacity);
    this.element.style.visibility = this.state.visible && visible && opacity > 0.001 ? 'visible' : 'hidden';
    this.element.style.left = `${x.toFixed(1)}px`;
    this.element.style.top = `${y.toFixed(1)}px`;
    this.applyTransformToElement('translate(-50%, -50%)');
    // Preserve computed left/top & projected visibility
    this.element.style.opacity = String(opacity);
    this.element.style.visibility = this.state.visible && visible && opacity > 0.001 ? 'visible' : 'hidden';
  }
}
