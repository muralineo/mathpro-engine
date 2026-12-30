/**
 * TypographyOverlay — Reusable 2D overlay text block supporting
 * 'caption-bar', 'bottom-banner', 'callout', and 'floating' variants.
 */

import { BaseComponent, ComponentConfigError } from './BaseComponent.js';

const VALID_VARIANTS = new Set(['caption-bar', 'bottom-banner', 'callout', 'floating']);

export class TypographyOverlay extends BaseComponent {
  static componentType = 'typography_overlay';

  static validateProps(props, config) {
    super.validateProps(props, config);
    if (typeof props.text !== 'string' || !props.text.trim()) {
      throw new ComponentConfigError(
        `TypographyOverlay '${config?.id}' requires a non-empty props.text string.`,
        config?.id,
        TypographyOverlay.componentType
      );
    }
    if (props.variant && !VALID_VARIANTS.has(props.variant)) {
      throw new ComponentConfigError(
        `TypographyOverlay '${config?.id}' has invalid variant '${props.variant}'.`,
        config?.id,
        TypographyOverlay.componentType
      );
    }
  }

  create(context = this.context) {
    super.create(context);
    const doc = context.documentRef;
    const variant = this.props.variant || 'caption-bar';
    const root = this.createElement(doc, 'div', `mp-typography mp-typography--${variant}`);
    if (!root) return this;

    if (this.props.title && variant === 'callout') {
      const title = doc.createElement('div');
      title.className = 'mp-typography-title';
      title.textContent = this.props.title;
      root.appendChild(title);
    }

    const text = doc.createElement('div');
    text.className = 'mp-typography-text';
    text.textContent = this.props.text;
    root.appendChild(text);

    if (this.props.accentColor && context.themeManager) {
      root.style.borderColor = context.themeManager.resolveColor(this.props.accentColor);
    }
    if (this.props.style && typeof this.props.style === 'object') {
      for (const [k, v] of Object.entries(this.props.style)) {
        root.style[k] = v;
      }
    }

    this._baseTransform =
      variant === 'caption-bar' || variant === 'bottom-banner' ? 'translateX(-50%)' : '';
    this.element = root;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    if (this.element && this.props.accentColor) {
      this.element.style.borderColor = themeManager.resolveColor(this.props.accentColor);
    }
  }

  update() {
    this.applyTransformToElement(this._baseTransform);
  }
}
