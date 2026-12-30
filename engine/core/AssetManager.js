/**
 * AssetManager — Safe asset registry, loader dispatch, caching, and resource disposal.
 */

import * as THREE from 'three';
import { isSafeRelativePath } from './ConfigurationManager.js';

export class AssetManager {
  constructor() {
    this.declarations = new Map();
    this.cache = new Map();
    this.inFlight = new Map();
    this.loaders = new Map();
    this._generation = 0;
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
    this._generation += 1;
    const nextDecls = new Map();
    for (const asset of assets) {
      if (!asset?.id) throw new Error('Asset declaration must include an id.');
      if (!isSafeRelativePath(asset.path)) {
        throw new Error(`Unsafe asset path '${asset.path}' for asset '${asset.id}'.`);
      }
      nextDecls.set(asset.id, { ...asset });
    }

    // Evict and dispose cached resources that were removed or changed path/type
    for (const [id, resource] of Array.from(this.cache.entries())) {
      const prev = this.declarations.get(id);
      const next = nextDecls.get(id);
      const unchanged = next && prev && prev.path === next.path && prev.type === next.type;
      if (!unchanged) {
        if (resource && typeof resource.dispose === 'function') {
          resource.dispose();
        }
        this.cache.delete(id);
      }
    }

    this.inFlight.clear();
    this.declarations = nextDecls;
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
    if (this.inFlight.has(id)) {
      return this.inFlight.get(id);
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
    const gen = this._generation;

    const promise = (async () => {
      const resource = await loader(`${prefix}${decl.path}`, decl);
      if (gen !== this._generation) {
        if (resource && typeof resource.dispose === 'function') {
          resource.dispose();
        }
        throw new Error(`Asset load for '${id}' was cancelled due to reload or disposal.`);
      }
      if (resource && typeof resource === 'object' && 'userData' in resource) {
        resource.userData = { ...(resource.userData || {}), shared: true, managedBy: 'AssetManager' };
      }
      this.cache.set(id, resource);
      return resource;
    })().finally(() => {
      if (gen === this._generation) {
        this.inFlight.delete(id);
      }
    });

    this.inFlight.set(id, promise);
    return promise;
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
    this._generation += 1;
    this.inFlight.clear();
    for (const resource of this.cache.values()) {
      if (resource && typeof resource.dispose === 'function') {
        resource.dispose();
      }
    }
    this.cache.clear();
    this.declarations.clear();
  }
}
