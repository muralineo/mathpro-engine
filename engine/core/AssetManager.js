/**
 * AssetManager — Safe asset registry, loader dispatch, caching, and resource disposal.
 */

import * as THREE from 'three';
import { isSafeRelativePath } from './ConfigurationManager.js';

export class AssetManager {
  constructor() {
    this.declarations = new Map();
    this.cache = new Map();
    this.loaders = new Map();
    this._registerDefaultLoaders();
  }

  _registerDefaultLoaders() {
    this.registerLoader('data', async (url) => {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status} loading data asset '${url}'`);
      return res.json();
    });

    this.registerLoader('svg', async (url) => {
      const res = await fetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status} loading svg asset '${url}'`);
      return res.text();
    });

    this.registerLoader('texture', (url) => {
      const loader = new THREE.TextureLoader();
      return new Promise((resolve, reject) => {
        loader.load(url, resolve, undefined, reject);
      });
    });

    this.registerLoader('image', (url) => {
      if (typeof Image === 'undefined') {
        return Promise.resolve({ url });
      }
      return new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = (err) => reject(err);
        img.src = url;
      });
    });
  }

  registerLoader(type, loaderFn) {
    if (typeof loaderFn !== 'function') {
      throw new Error(`Loader for asset type '${type}' must be a function.`);
    }
    this.loaders.set(type, loaderFn);
  }

  registerDeclarations(assets = []) {
    this.declarations.clear();
    for (const asset of assets) {
      if (!asset?.id) throw new Error('Asset declaration must include an id.');
      if (!isSafeRelativePath(asset.path)) {
        throw new Error(`Unsafe asset path '${asset.path}' for asset '${asset.id}'.`);
      }
      this.declarations.set(asset.id, { ...asset });
    }
  }

  has(id) {
    return this.cache.has(id);
  }

  get(id) {
    return this.cache.get(id) ?? null;
  }

  set(id, resource) {
    this.cache.set(id, resource);
  }

  async load(id, baseUrl = '') {
    if (this.cache.has(id)) {
      return this.cache.get(id);
    }
    const decl = this.declarations.get(id);
    if (!decl) {
      throw new Error(`Unknown asset id '${id}'.`);
    }
    const loader = this.loaders.get(decl.type);
    if (!loader) {
      throw new Error(`No loader registered for asset type '${decl.type}'.`);
    }
    const prefix = baseUrl ? baseUrl.replace(/\/+$/, '') + '/' : '';
    const resource = await loader(`${prefix}${decl.path}`, decl);
    this.cache.set(id, resource);
    return resource;
  }

  async preloadAll(baseUrl = '') {
    const entries = Array.from(this.declarations.keys());
    await Promise.all(
      entries.map(async (id) => {
        const decl = this.declarations.get(id);
        try {
          await this.load(id, baseUrl);
        } catch (err) {
          if (decl.required !== false) throw err;
        }
      })
    );
  }

  dispose() {
    for (const resource of this.cache.values()) {
      if (resource && typeof resource.dispose === 'function') {
        resource.dispose();
      }
    }
    this.cache.clear();
    this.declarations.clear();
  }
}
