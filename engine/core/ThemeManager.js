/**
 * ThemeManager — Reusable visual identity system supporting dark and light themes,
 * Pythagorean palette preservation, custom theme registration, and DOM CSS variables.
 */

export const BUILT_IN_THEMES = {
  'mathpro-default': {
    name: 'mathpro-default',
    label: 'Mathpro Dark',
    mode: 'dark',
    palette: {
      background: '#040914',
      sceneBackground: '#040B18',
      navy: '#061022',
      surface: 'rgba(6, 14, 30, 0.9)',
      surfaceStrong: 'rgba(5, 12, 26, 0.94)',
      surfaceBorder: 'rgba(148, 163, 184, 0.28)',
      text: '#F8FAFC',
      textSecondary: '#CBD5E1',
      textMuted: '#94A3B8',
      primary: '#38BDF8',
      royalBlue: '#1D4ED8',
      blue: '#38BDF8',
      cyan: '#38BDF8',
      green: '#34D399',
      orange: '#FB923C',
      gold: '#FDE047',
      purple: '#A78BFA',
      white: '#F8FAFC',
      gridMinor: '#2A7AD8',
      gridMajor: '#38BDF8',
      floor: '#061022',
      ambientSky: '#60A5FA',
      ambientGround: '#060D1F',
      keyLight: '#FFF7ED',
      rimLight: '#38BDF8',
      warmFill: '#FB923C',
      coolFill: '#38BDF8'
    },
    fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', 'DejaVu Sans', sans-serif",
    displayFontFamily: "'Inter Display', 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    lighting: {
      hemiIntensity: 0.8,
      keyIntensity: 2.2,
      rimIntensity: 1.15,
      fillIntensity: 1.25,
      fogDensity: 0.018,
      exposure: 1.18
    }
  },
  'pythagorean-classic': {
    name: 'pythagorean-classic',
    label: 'Pythagorean Classic',
    mode: 'dark',
    palette: {
      background: '#040914',
      sceneBackground: '#040B18',
      navy: '#061022',
      surface: 'rgba(6, 14, 30, 0.9)',
      surfaceStrong: 'rgba(5, 12, 26, 0.94)',
      surfaceBorder: 'rgba(148, 163, 184, 0.26)',
      text: '#F8FAFC',
      textSecondary: '#CBD5E1',
      textMuted: '#94A3B8',
      primary: '#38BDF8',
      royalBlue: '#1D4ED8',
      blue: '#38BDF8',
      cyan: '#38BDF8',
      green: '#34D399',
      orange: '#FB923C',
      gold: '#FDE047',
      purple: '#818CF8',
      white: '#F8FAFC',
      gridMinor: '#2E8FEA',
      gridMajor: '#59C7FF',
      floor: '#061022',
      ambientSky: '#60A5FA',
      ambientGround: '#060D1F',
      keyLight: '#FFF7ED',
      rimLight: '#38BDF8',
      warmFill: '#FB923C',
      coolFill: '#38BDF8'
    },
    fontFamily: "'Inter', 'Inter Display', -apple-system, BlinkMacSystemFont, 'DejaVu Sans', sans-serif",
    displayFontFamily: "'Inter Display', 'Inter', sans-serif",
    lighting: {
      hemiIntensity: 0.78,
      keyIntensity: 2.25,
      rimIntensity: 1.15,
      fillIntensity: 1.3,
      fogDensity: 0.02,
      exposure: 1.18
    }
  },
  'mathpro-light': {
    name: 'mathpro-light',
    label: 'Mathpro Light',
    mode: 'light',
    palette: {
      background: '#F8FAFC',
      sceneBackground: '#EEF2F7',
      navy: '#E2E8F0',
      surface: 'rgba(255, 255, 255, 0.92)',
      surfaceStrong: 'rgba(255, 255, 255, 0.97)',
      surfaceBorder: 'rgba(15, 23, 42, 0.16)',
      text: '#0F172A',
      textSecondary: '#334155',
      textMuted: '#64748B',
      primary: '#0284C7',
      royalBlue: '#1D4ED8',
      blue: '#0284C7',
      cyan: '#0891B2',
      green: '#059669',
      orange: '#EA580C',
      gold: '#CA8A04',
      purple: '#7C3AED',
      white: '#FFFFFF',
      gridMinor: '#94A3B8',
      gridMajor: '#475569',
      floor: '#E2E8F0',
      ambientSky: '#FFFFFF',
      ambientGround: '#CBD5E1',
      keyLight: '#FFFFFF',
      rimLight: '#38BDF8',
      warmFill: '#FDBA74',
      coolFill: '#93C5FD'
    },
    fontFamily: "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', 'DejaVu Sans', sans-serif",
    displayFontFamily: "'Inter Display', 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    lighting: {
      hemiIntensity: 1.15,
      keyIntensity: 1.65,
      rimIntensity: 0.65,
      fillIntensity: 0.45,
      fogDensity: 0.012,
      exposure: 1.02
    }
  }
};

function cloneTheme(theme) {
  return {
    ...theme,
    palette: { ...theme.palette },
    lighting: { ...theme.lighting }
  };
}

export class ThemeManager {
  constructor(initialTheme = 'mathpro-default') {
    this.themes = new Map();
    Object.values(BUILT_IN_THEMES).forEach((t) => this.themes.set(t.name, cloneTheme(t)));
    this.listeners = new Set();
    this.currentTheme = null;
    this.setTheme(initialTheme);
  }

  registerTheme(name, definition) {
    if (typeof name !== 'string' || !name.trim()) {
      throw new Error('Theme name must be a non-empty string.');
    }
    const base = cloneTheme(this.themes.get(definition.extends || 'mathpro-default') || BUILT_IN_THEMES['mathpro-default']);
    const merged = {
      name,
      label: definition.label || name,
      mode: definition.mode || base.mode,
      palette: { ...base.palette, ...(definition.palette || {}) },
      fontFamily: definition.fontFamily || base.fontFamily,
      displayFontFamily: definition.displayFontFamily || base.displayFontFamily,
      lighting: { ...base.lighting, ...(definition.lighting || {}) }
    };
    this.themes.set(name, merged);
    return cloneTheme(merged);
  }

  getThemeNames() {
    return Array.from(this.themes.keys());
  }

  hasTheme(name) {
    return this.themes.has(name);
  }

  setTheme(name, overrides = {}) {
    const presetName = name === 'custom' ? 'mathpro-default' : name;
    const base = this.themes.get(presetName);
    if (!base) {
      throw new Error(`Unknown theme '${name}'. Available themes: ${this.getThemeNames().join(', ')}`);
    }

    const next = cloneTheme(base);
    if (name === 'custom') next.name = 'custom';
    if (overrides.mode) next.mode = overrides.mode;
    if (overrides.palette) {
      next.palette = { ...next.palette, ...overrides.palette };
    }
    if (overrides.fontFamily) {
      next.fontFamily = overrides.fontFamily;
    }
    if (overrides.lighting) {
      next.lighting = { ...next.lighting, ...overrides.lighting };
    }

    this.currentTheme = next;
    for (const listener of this.listeners) {
      listener(this.getCurrentTheme());
    }
    return this.getCurrentTheme();
  }

  applyConfig(themeConfig) {
    if (!themeConfig) {
      return this.setTheme('mathpro-default');
    }
    const preset = themeConfig.preset || 'mathpro-default';
    return this.setTheme(preset, {
      palette: themeConfig.palette || {},
      fontFamily: themeConfig.fontFamily || undefined,
      mode: themeConfig.mode || undefined
    });
  }

  getCurrentTheme() {
    return cloneTheme(this.currentTheme);
  }

  resolveColor(colorKeyOrHex, fallback = '#38BDF8') {
    if (colorKeyOrHex == null) return fallback;
    if (typeof colorKeyOrHex === 'number') {
      return `#${colorKeyOrHex.toString(16).padStart(6, '0')}`;
    }
    if (typeof colorKeyOrHex !== 'string') return fallback;
    const palette = this.currentTheme.palette;
    if (Object.prototype.hasOwnProperty.call(palette, colorKeyOrHex)) {
      return palette[colorKeyOrHex];
    }
    return colorKeyOrHex;
  }

  applyToDOM(rootElement) {
    if (!rootElement || !this.currentTheme) return;
    const theme = this.currentTheme;
    const p = theme.palette;

    if (typeof rootElement.setAttribute === 'function') {
      rootElement.setAttribute('data-mp-theme', theme.name);
      rootElement.setAttribute('data-mp-theme-mode', theme.mode);
    }

    const style = rootElement.style;
    if (!style || typeof style.setProperty !== 'function') return;

    style.setProperty('--mp-bg', p.background);
    style.setProperty('--mp-scene-bg', p.sceneBackground);
    style.setProperty('--mp-navy', p.navy);
    style.setProperty('--mp-surface', p.surface);
    style.setProperty('--mp-surface-strong', p.surfaceStrong);
    style.setProperty('--mp-surface-border', p.surfaceBorder);
    style.setProperty('--mp-text', p.text);
    style.setProperty('--mp-text-secondary', p.textSecondary);
    style.setProperty('--mp-text-muted', p.textMuted);
    style.setProperty('--mp-primary', p.primary);
    style.setProperty('--mp-accent-royal', p.royalBlue);
    style.setProperty('--mp-accent-blue', p.blue || p.cyan);
    style.setProperty('--mp-accent-green', p.green);
    style.setProperty('--mp-accent-orange', p.orange);
    style.setProperty('--mp-accent-gold', p.gold);
    style.setProperty('--mp-accent-purple', p.purple);
    style.setProperty('--mp-font-sans', theme.fontFamily);
    style.setProperty('--mp-font-display', theme.displayFontFamily);
  }

  onChange(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }
}
