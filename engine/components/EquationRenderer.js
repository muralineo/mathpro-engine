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

export function formatMathExpression(raw, counterTextOrVars = null) {
  let substituted = String(raw);
  if (typeof counterTextOrVars === 'string') {
    substituted = substituted.replace(/\{\{counter\}\}/g, counterTextOrVars);
  } else if (counterTextOrVars && typeof counterTextOrVars === 'object') {
    substituted = substituted.replace(/\{\{([a-zA-Z0-9_-]+)\}\}/g, (match, key) =>
      Object.prototype.hasOwnProperty.call(counterTextOrVars, key)
        ? String(counterTextOrVars[key])
        : match
    );
  }
  const safe = escapeHtml(substituted);
  // Replace \frac{num}{den}
  let html = safe.replace(/\\frac\{([^}]+)\}\{([^}]+)\}/g, (_m, num, den) => {
    return `<span class="mp-frac"><span class="mp-frac-num">${num}</span><span class="mp-frac-den">${den}</span></span>`;
  });
  // Replace generic color tokens: {blue:a}, {green:b}, {orange:c}, etc.
  html = html.replace(/\{([a-zA-Z0-9_-]+):([^{}]+)\}/g, '<span class="mp-hl-$1">$2</span>');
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
      (typeof props.formula === 'string' && props.formula.trim().length > 0) ||
      (Array.isArray(props.counterExpressions) && props.counterExpressions.length > 0);
    if (!hasExpr) {
      throw new ComponentConfigError(
        `EquationRenderer '${config?.id}' requires props.expression, props.formula, or props.counterExpressions.`,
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

    const expr = this.props.expression || this.props.formula || '';
    this._exprTemplate = expr;
    this._counterExpressions = Array.isArray(this.props.counterExpressions)
      ? this.props.counterExpressions
      : null;
    this.counterVars = { ...(this.props.initialCounterValues || {}) };
    this._hasCounterPlaceholder =
      String(expr).includes('{{') || Boolean(this._counterExpressions && this._counterExpressions.length > 0);
    this._lastRenderKey = null;

    const main = doc.createElement('div');
    main.className = 'mp-equation-main';
    main.innerHTML = formatMathExpression(this._resolveExpressionTemplate(), this._getTemplateVars());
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

    this._subtitleEl = null;
    this._counterSubtitles = Array.isArray(this.props.counterSubtitles) ? this.props.counterSubtitles : null;
    if (this.props.subtitle || (this._counterSubtitles && this._counterSubtitles.length > 0)) {
      const sub = doc.createElement('div');
      sub.className = 'mp-equation-subtitle';
      this._applySubtitle(sub);
      root.appendChild(sub);
      this._subtitleEl = sub;
    }

    this._lastRenderKey = this._computeRenderKey();
    this._baseTransform = layoutPos === 'center' ? 'translate(-50%, -50%)' : '';
    this.element = root;
    this.update(context);
    return this;
  }

  setCounterValues(values = {}) {
    if (!values || typeof values !== 'object') return;
    this.counterVars = { ...this.counterVars, ...values };
    if (Number.isFinite(values.counter)) {
      this.state.counterValue = values.counter;
    }
  }

  _getCounterDisplay() {
    const val = Math.round(this.state.counterValue || 0);
    if (val === 0 && this.props.counterZeroText !== undefined) {
      return String(this.props.counterZeroText);
    }
    return String(val);
  }

  _getTemplateVars() {
    return { ...this.counterVars, counter: this._getCounterDisplay() };
  }

  _resolveExpressionTemplate() {
    const val = Math.round(this.state.counterValue || 0);
    if (this._counterExpressions && this._counterExpressions.length > 0) {
      for (const rule of this._counterExpressions) {
        if (val <= rule.max) return rule.expression;
      }
      return this._counterExpressions[this._counterExpressions.length - 1].expression;
    }
    return this._exprTemplate;
  }

  _resolveSubtitleText() {
    const val = Math.round(this.state.counterValue || 0);
    const vars = this._getTemplateVars();
    if (this._counterSubtitles && this._counterSubtitles.length > 0) {
      let tpl = this._counterSubtitles[this._counterSubtitles.length - 1].text;
      for (const rule of this._counterSubtitles) {
        if (val <= rule.max) {
          tpl = rule.text;
          break;
        }
      }
      return String(tpl).replace(/\{\{([a-zA-Z0-9_-]+)\}\}/g, (match, key) =>
        Object.prototype.hasOwnProperty.call(vars, key) ? String(vars[key]) : match
      );
    }
    return this.props.subtitle || '';
  }

  _applySubtitle(el) {
    const raw = this._resolveSubtitleText();
    // Format whenever math markup (\frac, ^, _) or color tokens ({key:text}) appear
    const hasMarkup = /\\frac\{|\^[a-zA-Z0-9{]|_[a-zA-Z0-9{]|\{[a-zA-Z0-9_-]+:[^{}]+\}/.test(raw);
    if (hasMarkup) {
      el.innerHTML = formatMathExpression(raw);
    } else {
      el.textContent = raw;
    }
  }

  _computeRenderKey() {
    return JSON.stringify([this._resolveExpressionTemplate(), this._getTemplateVars()]);
  }

  applyTheme(_theme, themeManager) {
    if (this._mainEl && this.props.color) {
      this._mainEl.style.color = themeManager.resolveColor(this.props.color);
    }
  }

  update() {
    this.applyTransformToElement(this._baseTransform);
    if (this._hasCounterPlaceholder || this._counterSubtitles) {
      const key = this._computeRenderKey();
      if (key !== this._lastRenderKey) {
        this._lastRenderKey = key;
        if (this._mainEl && this._hasCounterPlaceholder) {
          this._mainEl.innerHTML = formatMathExpression(
            this._resolveExpressionTemplate(),
            this._getTemplateVars()
          );
        }
        if (this._subtitleEl && this._counterSubtitles) {
          this._applySubtitle(this._subtitleEl);
        }
      }
    }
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
