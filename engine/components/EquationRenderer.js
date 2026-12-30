/**
 * EquationRenderer — 2D mathematical expression & step-by-step derivation card.
 * Safely formats superscripts (^), subscripts (_), fractions (\frac{a}{b}),
 * and progressive reveal steps via `state.stepProgress` without unsafe HTML injection.
 */

import { BaseComponent, ComponentConfigError } from './BaseComponent.js';

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function formatMathExpression(raw) {
  const safe = escapeHtml(raw);
  // Replace \frac{num}{den}
  let html = safe.replace(/\\frac\{([^}]+)\}\{([^}]+)\}/g, (_m, num, den) => {
    return `<span class="mp-frac"><span class="mp-frac-num">${num}</span><span class="mp-frac-den">${den}</span></span>`;
  });
  // Replace superscripts ^{...} and ^x (do not consume trailing + / - operators like x^2+1)
  html = html.replace(/\^\{([^}]+)\}/g, '<sup>$1</sup>');
  html = html.replace(/\^([a-zA-Z0-9]+)/g, '<sup>$1</sup>');
  // Replace subscripts _{...} and _x
  html = html.replace(/_\{([^}]+)\}/g, '<sub>$1</sub>');
  html = html.replace(/_([a-zA-Z0-9]+)/g, '<sub>$1</sub>');
  return html;
}

export class EquationRenderer extends BaseComponent {
  static componentType = 'equation_renderer';

  static validateProps(props, config) {
    super.validateProps(props, config);
    const hasExpr =
      (typeof props.expression === 'string' && props.expression.trim().length > 0) ||
      (typeof props.formula === 'string' && props.formula.trim().length > 0);
    if (!hasExpr) {
      throw new ComponentConfigError(
        `EquationRenderer '${config?.id}' requires props.expression or props.formula.`,
        config?.id,
        EquationRenderer.componentType
      );
    }
    if (props.steps !== undefined && !Array.isArray(props.steps)) {
      throw new ComponentConfigError(
        `EquationRenderer '${config?.id}' props.steps must be an array.`,
        config?.id,
        EquationRenderer.componentType
      );
    }
  }

  create(context = this.context) {
    super.create(context);
    const doc = context.documentRef;
    const root = this.createElement(doc, 'div', 'mp-equation-card');
    if (!root) return this;

    const layoutPos = this.props.layout || 'top-left';
    root.setAttribute('data-position', layoutPos);

    const eyebrowText = this.props.eyebrow || this.props.tag;
    if (eyebrowText) {
      const eyebrow = doc.createElement('div');
      eyebrow.className = 'mp-equation-eyebrow';
      eyebrow.textContent = eyebrowText;
      root.appendChild(eyebrow);
    }

    const expr = this.props.expression || this.props.formula;
    const main = doc.createElement('div');
    main.className = 'mp-equation-main';
    main.innerHTML = formatMathExpression(expr);
    this._mainEl = main;
    if (this.props.color && context.themeManager) {
      main.style.color = context.themeManager.resolveColor(this.props.color);
    }
    root.appendChild(main);

    this.stepElements = [];
    const steps = Array.isArray(this.props.steps) ? this.props.steps : [];
    if (steps.length > 0) {
      const list = doc.createElement('div');
      list.className = 'mp-equation-steps';
      for (const stepText of steps) {
        const line = doc.createElement('div');
        line.className = 'mp-equation-step';
        line.innerHTML = formatMathExpression(stepText);
        list.appendChild(line);
        this.stepElements.push(line);
      }
      root.appendChild(list);
    }

    if (this.props.subtitle) {
      const sub = doc.createElement('div');
      sub.className = 'mp-equation-subtitle';
      sub.textContent = this.props.subtitle;
      root.appendChild(sub);
    }

    this._baseTransform = layoutPos === 'center' ? 'translate(-50%, -50%)' : '';
    this.element = root;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    if (this._mainEl && this.props.color) {
      this._mainEl.style.color = themeManager.resolveColor(this.props.color);
    }
  }

  update() {
    this.applyTransformToElement(this._baseTransform);
    const total = this.stepElements ? this.stepElements.length : 0;
    if (total === 0) return;

    const p = Math.max(0, Math.min(1, this.state.stepProgress));
    for (let i = 0; i < total; i += 1) {
      const segStart = i / total;
      const segEnd = (i + 1) / total;
      const local = Math.max(0, Math.min(1, (p - segStart) / (segEnd - segStart)));
      const el = this.stepElements[i];
      el.style.opacity = local.toFixed(3);
      el.style.transform = `translateX(${((1 - local) * -14).toFixed(2)}px)`;
    }
  }
}
