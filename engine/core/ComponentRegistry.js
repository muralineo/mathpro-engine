/**
 * ComponentRegistry — Extensible factory for visual components.
 * New components can be registered without modifying core engine code.
 */

import { ComponentConfigError } from '../components/BaseComponent.js';

export class ComponentRegistry {
  constructor() {
    this.registry = new Map();
  }

  register(type, ComponentClass, { override = false } = {}) {
    if (typeof type !== 'string' || !type.trim()) {
      throw new ComponentConfigError('Component type must be a non-empty string.');
    }
    if (typeof ComponentClass !== 'function') {
      throw new ComponentConfigError(`Component class for '${type}' must be a constructor/class.`);
    }
    if (this.registry.has(type) && !override) {
      throw new ComponentConfigError(`Component type '${type}' is already registered. Pass { override: true } to replace it.`);
    }
    this.registry.set(type, ComponentClass);
    return this;
  }

  unregister(type) {
    return this.registry.delete(type);
  }

  has(type) {
    return this.registry.has(type);
  }

  get(type) {
    return this.registry.get(type) || null;
  }

  listTypes() {
    return Array.from(this.registry.keys()).sort();
  }

  resolveClass(componentConfig) {
    if (!componentConfig || typeof componentConfig !== 'object') return null;
    if (componentConfig.type === 'custom' && typeof componentConfig.props?.component === 'string') {
      return this.registry.get(componentConfig.props.component) || null;
    }
    return this.registry.get(componentConfig.type) || null;
  }

  create(componentConfig, context = {}) {
    if (!componentConfig || typeof componentConfig !== 'object') {
      throw new ComponentConfigError('Component configuration must be an object.');
    }
    if (typeof componentConfig.id !== 'string' || !componentConfig.id.trim()) {
      throw new ComponentConfigError('Component configuration requires a non-empty id.');
    }
    const { type } = componentConfig;
    const requestedName =
      type === 'custom' && typeof componentConfig.props?.component === 'string'
        ? componentConfig.props.component
        : type;
    const ComponentClass = this.resolveClass(componentConfig);
    if (!ComponentClass) {
      throw new ComponentConfigError(
        `Unknown component type '${requestedName}'. Registered types: ${this.listTypes().join(', ')}`
      );
    }
    if (typeof ComponentClass.validateProps === 'function') {
      ComponentClass.validateProps(componentConfig.props || {}, componentConfig);
    }
    return new ComponentClass(componentConfig, context);
  }
}
