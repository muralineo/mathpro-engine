/**
 * ProgressIndicator — Reusable scene chip, timeline progress bar, or step dots overlay.
 * Variants: 'chip', 'bar', 'steps'.
 */

import { BaseComponent, ComponentConfigError } from './BaseComponent.js';

const VALID_VARIANTS = new Set(['chip', 'bar', 'steps']);

export class ProgressIndicator extends BaseComponent {
  static componentType = 'progress_indicator';

  static validateProps(props, config) {
    super.validateProps(props, config);
    if (props.variant && !VALID_VARIANTS.has(props.variant)) {
      throw new ComponentConfigError(
        `ProgressIndicator '${config?.id}' has invalid variant '${props.variant}'.`,
        config?.id,
        ProgressIndicator.componentType
      );
    }
  }

  create(context = this.context) {
    super.create(context);
    const doc = context.documentRef;
    this.variant = this.props.variant || 'chip';
    this.fillEl = null;
    this.stepDots = [];

    if (this.variant === 'bar') {
      const wrap = this.createElement(doc, 'div', 'mp-progress-bar-wrap');
      if (!wrap) return this;
      const fill = doc.createElement('div');
      fill.className = 'mp-progress-bar-fill';
      wrap.appendChild(fill);
      this.fillEl = fill;
      this.element = wrap;
    } else if (this.variant === 'steps') {
      const wrap = this.createElement(doc, 'div', 'mp-progress-steps');
      if (!wrap) return this;
      const totalSteps = Math.max(1, this.props.totalSteps ?? context.sceneCount ?? 1);
      for (let i = 0; i < totalSteps; i += 1) {
        const dot = doc.createElement('span');
        dot.className = 'mp-progress-step-dot';
        wrap.appendChild(dot);
        this.stepDots.push(dot);
      }
      if (this.props.label) {
        const lbl = doc.createElement('span');
        lbl.className = 'mp-progress-step-label';
        lbl.textContent = this.props.label;
        wrap.appendChild(lbl);
      }
      this.element = wrap;
    } else {
      const chip = this.createElement(doc, 'div', 'mp-progress-chip');
      if (!chip) return this;
      chip.textContent = this.props.label || context.scene?.config?.title || '';
      this.element = chip;
    }

    this.update(context);
    return this;
  }

  update(context = this.context) {
    this.applyTransformToElement();
    if (!this.element) return;

    if (this.variant === 'bar' && this.fillEl) {
      const dur = context.duration || 1;
      const t = context.time ?? 0;
      const pct = Math.max(0, Math.min(100, (t / dur) * 100));
      this.fillEl.style.width = `${pct.toFixed(2)}%`;
    } else if (this.variant === 'steps' && this.stepDots.length > 0) {
      const activeIdx = this.props.activeStep ?? context.sceneIndex ?? 0;
      this.stepDots.forEach((dot, idx) => {
        const cls = ['mp-progress-step-dot'];
        if (idx < activeIdx) cls.push('is-complete');
        else if (idx === activeIdx) cls.push('is-active');
        dot.className = cls.join(' ');
      });
    }
  }
}
