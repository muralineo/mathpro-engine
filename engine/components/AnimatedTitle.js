/**
 * AnimatedTitle — 2D hero title overlay with eyebrow, main title, subtitle, and accent rule.
 */

import { BaseComponent, ComponentConfigError } from './BaseComponent.js';

export class AnimatedTitle extends BaseComponent {
  static componentType = 'animated_title';

  static validateProps(props, config) {
    super.validateProps(props, config);
    if (typeof props.title !== 'string' || !props.title.trim()) {
      throw new ComponentConfigError(
        `AnimatedTitle '${config?.id}' requires a non-empty props.title string.`,
        config?.id,
        AnimatedTitle.componentType
      );
    }
  }

  create(context = this.context) {
    super.create(context);
    const doc = context.documentRef;
    const root = this.createElement(doc, 'div', 'mp-animated-title');
    if (!root) return this;

    const align = this.props.align || 'center';
    root.setAttribute('data-align', align);
    if (this.props.top) root.style.top = this.props.top;

    if (this.props.eyebrow) {
      const eyebrow = doc.createElement('div');
      eyebrow.className = 'mp-title-eyebrow';
      eyebrow.textContent = this.props.eyebrow;
      root.appendChild(eyebrow);
    }

    const title = doc.createElement('div');
    title.className = 'mp-title-main';
    title.textContent = this.props.title;
    root.appendChild(title);

    if (this.props.subtitle) {
      const sub = doc.createElement('div');
      sub.className = 'mp-title-subtitle';
      sub.textContent = this.props.subtitle;
      root.appendChild(sub);
    }

    if (this.props.showRule !== false) {
      const rule = doc.createElement('div');
      rule.className = 'mp-title-rule';
      root.appendChild(rule);
    }

    this.element = root;
    this.update(context);
    return this;
  }

  update() {
    this.applyTransformToElement();
  }
}
