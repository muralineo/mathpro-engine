/**
 * Minimal deterministic DOM and WebGLRenderer test doubles for running
 * MathproEngine, Three.js scenes, GSAP timelines, and all 10 components in Node.js.
 */

export class MockStyle {
  constructor() {
    this._props = new Map();
  }
  setProperty(name, value) {
    this._props.set(name, String(value));
  }
  getPropertyValue(name) {
    return this._props.get(name) || '';
  }
}

export class MockElement {
  constructor(tagName, namespaceURI = null) {
    this.tagName = String(tagName).toUpperCase();
    this.namespaceURI = namespaceURI;
    this.className = '';
    this.textContent = '';
    this.innerHTML = '';
    this.children = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.style = new MockStyle();
    this.clientWidth = 1280;
    this.clientHeight = 720;
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === 'class') this.className = String(value);
  }

  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }

  appendChild(child) {
    if (child.parentNode && child.parentNode !== this) {
      child.parentNode.removeChild(child);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  removeChild(child) {
    const idx = this.children.indexOf(child);
    if (idx >= 0) {
      this.children.splice(idx, 1);
      child.parentNode = null;
    }
    return child;
  }
}

export function createMockDocument() {
  return {
    createElement(tag) {
      return new MockElement(tag);
    },
    createElementNS(ns, tag) {
      return new MockElement(tag, ns);
    }
  };
}

export function createMockWindow() {
  const listeners = new Map();
  let nextRafId = 1;
  return {
    innerWidth: 1280,
    innerHeight: 720,
    devicePixelRatio: 1,
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener(type, fn) {
      listeners.get(type)?.delete(fn);
    },
    dispatchEvent(type) {
      for (const fn of listeners.get(type) || []) fn();
    },
    listenerCount(type) {
      return listeners.get(type)?.size || 0;
    },
    requestAnimationFrame() {
      return nextRafId++;
    },
    cancelAnimationFrame() {}
  };
}

export function createMockRenderer() {
  const calls = { setSize: [], render: 0, dispose: 0 };
  return {
    domElement: new MockElement('canvas'),
    shadowMap: { enabled: false, type: null },
    toneMapping: null,
    toneMappingExposure: 1,
    calls,
    setSize(w, h) {
      calls.setSize.push([w, h]);
    },
    setPixelRatio() {},
    render() {
      calls.render += 1;
    },
    dispose() {
      calls.dispose += 1;
    }
  };
}
