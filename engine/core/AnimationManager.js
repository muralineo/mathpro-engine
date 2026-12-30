/**
 * AnimationManager — Unified GSAP animation orchestration layer.
 * Every handler tweens plain-JS `component.state` properties on the master
 * paused timeline so seeking forward, backward, or repeatedly is deterministic.
 */

const DEG_TO_RAD = Math.PI / 180;

export class AnimationManager {
  constructor() {
    this.handlers = new Map();
    this._registerBuiltIns();
  }

  _registerBuiltIns() {
    const num = (v, fallback) => (Number.isFinite(v) ? v : fallback);

    // Fade in / out
    this.register('fade_in', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.7);
      const from = num(spec.params?.from, 0);
      const to = num(spec.params?.to, 1);
      tl.fromTo(
        comp.state,
        { opacity: from },
        { opacity: to, duration: dur, ease: spec.ease || 'power2.out', immediateRender: false },
        at
      );
    });

    this.register('fade_out', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.6);
      const to = num(spec.params?.to, 0);
      tl.to(
        comp.state,
        { opacity: to, duration: dur, ease: spec.ease || 'power2.in', immediateRender: false },
        at
      );
    });

    // Directional fade up / down
    this.register('fade_up_in', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.8);
      const dist = num(spec.params?.distance, 24);
      tl.fromTo(
        comp.state,
        { opacity: 0, offsetY: dist },
        { opacity: 1, offsetY: 0, duration: dur, ease: spec.ease || 'power3.out', immediateRender: false },
        at
      );
    });

    this.register('fade_up_out', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.65);
      const dist = num(spec.params?.distance, 20);
      tl.to(
        comp.state,
        { opacity: 0, offsetY: -dist, duration: dur, ease: spec.ease || 'power2.in', immediateRender: false },
        at
      );
    });

    this.register('fade_down_in', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.8);
      const dist = num(spec.params?.distance, 24);
      tl.fromTo(
        comp.state,
        { opacity: 0, offsetY: -dist },
        { opacity: 1, offsetY: 0, duration: dur, ease: spec.ease || 'power3.out', immediateRender: false },
        at
      );
    });

    this.register('fade_down_out', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.65);
      const dist = num(spec.params?.distance, 20);
      tl.to(
        comp.state,
        { opacity: 0, offsetY: dist, duration: dur, ease: spec.ease || 'power2.in', immediateRender: false },
        at
      );
    });

    // Scale in / out
    this.register('scale_in', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.75);
      const from = num(spec.params?.from, 0.001);
      const to = num(spec.params?.to, 1);
      const fade = spec.params?.fade !== false;
      const fromVars = fade ? { scale: from, opacity: 0 } : { scale: from };
      const toVars = fade
        ? { scale: to, opacity: 1, duration: dur, ease: spec.ease || 'back.out(1.4)', immediateRender: false }
        : { scale: to, duration: dur, ease: spec.ease || 'back.out(1.4)', immediateRender: false };
      tl.fromTo(comp.state, fromVars, toVars, at);
    });

    this.register('scale_out', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 0.6);
      const to = num(spec.params?.to, 0.001);
      const fade = spec.params?.fade !== false;
      const vars = {
        scale: to,
        ...(fade ? { opacity: 0 } : {}),
        duration: dur,
        ease: spec.ease || 'power2.in',
        immediateRender: false
      };
      tl.to(comp.state, vars, at);
    });

    // Draw edges / curves / vectors
    this.register('draw_edges', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 1.5);
      const from = num(spec.params?.from, 0);
      const to = num(spec.params?.to, 1);
      tl.fromTo(
        comp.state,
        { drawProgress: from, opacity: Math.max(comp.state.opacity, spec.params?.minOpacity ?? 1) },
        {
          drawProgress: to,
          opacity: 1,
          duration: dur,
          ease: spec.ease || 'power2.inOut',
          immediateRender: false
        },
        at
      );
    });

    // Object movement (absolute `to` or relative `delta` [x,y,z])
    this.register('move', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 1.0);
      const params = spec.params || {};
      const toVars = { duration: dur, ease: spec.ease || 'power2.inOut', immediateRender: false };
      if (Array.isArray(params.to)) {
        toVars.x = num(params.to[0], comp.state.x);
        toVars.y = num(params.to[1], comp.state.y);
        toVars.z = num(params.to[2], comp.state.z);
      } else if (Array.isArray(params.delta)) {
        const rel = (v) => (v >= 0 ? `+=${v}` : `-=${Math.abs(v)}`);
        toVars.x = rel(num(params.delta[0], 0));
        toVars.y = rel(num(params.delta[1], 0));
        toVars.z = rel(num(params.delta[2], 0));
      } else {
        if (Number.isFinite(params.x)) toVars.x = params.x;
        if (Number.isFinite(params.y)) toVars.y = params.y;
        if (Number.isFinite(params.z)) toVars.z = params.z;
      }
      if (Array.isArray(params.from)) {
        const fromVars = {
          x: num(params.from[0], comp.state.x),
          y: num(params.from[1], comp.state.y),
          z: num(params.from[2], comp.state.z)
        };
        tl.fromTo(comp.state, fromVars, toVars, at);
      } else {
        tl.to(comp.state, toVars, at);
      }
    });

    // Rotation (absolute `to` or relative `delta` [rx,ry,rz], radians by default or degrees: true)
    this.register('rotate', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 1.2);
      const params = spec.params || {};
      const factor = params.degrees ? DEG_TO_RAD : 1;
      const toVars = { duration: dur, ease: spec.ease || 'sine.inOut', immediateRender: false };
      if (Array.isArray(params.to)) {
        toVars.rx = num(params.to[0], 0) * factor;
        toVars.ry = num(params.to[1], 0) * factor;
        toVars.rz = num(params.to[2], 0) * factor;
      } else if (Array.isArray(params.delta)) {
        const rel = (v) => (v >= 0 ? `+=${v}` : `-=${Math.abs(v)}`);
        toVars.rx = rel(num(params.delta[0], 0) * factor);
        toVars.ry = rel(num(params.delta[1], 0) * factor);
        toVars.rz = rel(num(params.delta[2], 0) * factor);
      } else {
        if (Number.isFinite(params.rx)) toVars.rx = params.rx * factor;
        if (Number.isFinite(params.ry)) toVars.ry = params.ry * factor;
        if (Number.isFinite(params.rz)) toVars.rz = params.rz * factor;
      }
      if (Array.isArray(params.from)) {
        const fromVars = {
          rx: num(params.from[0], 0) * factor,
          ry: num(params.from[1], 0) * factor,
          rz: num(params.from[2], 0) * factor
        };
        tl.fromTo(comp.state, fromVars, toVars, at);
      } else {
        tl.to(comp.state, toVars, at);
      }
    });

    // Generic reveal / radial_reveal
    const revealHandler = (tl, comp, spec, at) => {
      const dur = num(spec.duration, 1.4);
      const from = num(spec.params?.from, 0);
      const to = num(spec.params?.to, 1);
      tl.fromTo(
        comp.state,
        { revealProgress: from, opacity: from > 0 ? comp.state.opacity : 0 },
        {
          revealProgress: to,
          opacity: 1,
          duration: dur,
          ease: spec.ease || 'power2.out',
          immediateRender: false
        },
        at
      );
    };
    this.register('reveal', revealHandler);
    this.register('radial_reveal', revealHandler);

    // Progressive step reveal (e.g., equations, diagrams, bullet lists)
    // Only touches `stepProgress` by default so it composes cleanly with overlapping fades.
    this.register('reveal_steps', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 2.0);
      const from = num(spec.params?.from, 0);
      const to = num(spec.params?.to, 1);
      const fade = spec.params?.fade === true;
      const fromVars = fade ? { stepProgress: from, opacity: num(spec.params?.fromOpacity, 0) } : { stepProgress: from };
      const toVars = {
        stepProgress: to,
        ...(fade ? { opacity: num(spec.params?.toOpacity, 1) } : {}),
        duration: dur,
        ease: spec.ease || 'none',
        immediateRender: false
      };
      tl.fromTo(comp.state, fromVars, toVars, at);
    });

    // Subtle emissive/highlight pulse
    this.register('pulse', (tl, comp, spec, at) => {
      const total = num(spec.duration, 1.0);
      const peak = num(spec.params?.intensity, 1.0);
      const half = total * 0.5;
      tl.to(comp.state, { emissiveBoost: peak, duration: half, ease: 'sine.inOut', immediateRender: false }, at);
      tl.to(comp.state, { emissiveBoost: 0, duration: half, ease: 'sine.inOut', immediateRender: false }, at + half);
    });

    // Deterministic numeric counter (e.g., progressive totals, step counts, telemetry)
    this.register('animate_counter', (tl, comp, spec, at) => {
      const dur = num(spec.duration, 1.5);
      const params = spec.params || {};
      const toVal = num(params.to, 100);
      if (Number.isFinite(params.from)) {
        tl.fromTo(
          comp.state,
          { counterValue: params.from },
          {
            counterValue: toVal,
            duration: dur,
            ease: spec.ease || 'power1.inOut',
            immediateRender: false
          },
          at
        );
      } else {
        tl.to(
          comp.state,
          {
            counterValue: toVal,
            duration: dur,
            ease: spec.ease || 'power1.inOut',
            immediateRender: false
          },
          at
        );
      }
    });
  }

  register(type, handler, { override = false } = {}) {
    if (typeof type !== 'string' || !type.trim()) {
      throw new Error('Animation type must be a non-empty string.');
    }
    if (typeof handler !== 'function') {
      throw new Error(`Animation handler for '${type}' must be a function.`);
    }
    if (this.handlers.has(type) && !override) {
      throw new Error(`Animation type '${type}' is already registered.`);
    }
    this.handlers.set(type, handler);
    return this;
  }

  has(type) {
    return this.handlers.has(type);
  }

  listTypes() {
    return Array.from(this.handlers.keys()).sort();
  }

  schedule(timeline, component, animSpec, absoluteStartTime) {
    const type = animSpec?.type;
    const handler = this.handlers.get(type);
    if (!handler) {
      throw new Error(`Unknown animation type '${type}' for target '${animSpec?.target}'.`);
    }
    if (!Number.isFinite(absoluteStartTime) || absoluteStartTime < 0) {
      throw new RangeError(`Invalid animation start time '${absoluteStartTime}' for '${animSpec?.target}'.`);
    }
    if (animSpec?.duration !== undefined && (!Number.isFinite(animSpec.duration) || animSpec.duration < 0)) {
      throw new RangeError(`Invalid animation duration '${animSpec.duration}' for '${animSpec?.target}'.`);
    }
    handler(timeline, component, animSpec, absoluteStartTime);
  }
}
