/**
 * Object3D — Generic 3D scene infrastructure & spatial primitives:
 * 'radial_shader_grid', 'coordinate_grid', 'axes', 'floor', 'point_cloud', 'group'.
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError } from './BaseComponent.js';

const VALID_PRIMITIVES = new Set([
  'radial_shader_grid',
  'coordinate_grid',
  'axes',
  'floor',
  'point_cloud',
  'group'
]);

function seededUnit(seed) {
  const x = Math.sin(seed * 127.1 + 311.7) * 43758.5453123;
  return x - Math.floor(x);
}

export class Object3D extends BaseComponent {
  static componentType = 'object_3d';

  static validateProps(props, config) {
    super.validateProps(props, config);
    const prim = props.primitive || 'group';
    if (!VALID_PRIMITIVES.has(prim)) {
      throw new ComponentConfigError(
        `Object3D '${config?.id}' has unsupported primitive '${prim}'. Supported: ${Array.from(VALID_PRIMITIVES).join(', ')}.`,
        config?.id,
        Object3D.componentType
      );
    }
    for (const key of ['size', 'divisions', 'count', 'length']) {
      if (props[key] !== undefined && (!Number.isFinite(props[key]) || props[key] <= 0)) {
        throw new ComponentConfigError(
          `Object3D '${config?.id}' props.${key} must be a positive number.`,
          config?.id,
          Object3D.componentType
        );
      }
    }
  }

  create(context = this.context) {
    super.create(context);
    const theme = context.themeManager;
    const prim = this.props.primitive || 'group';
    const size = this.props.size ?? 40;
    const group = new THREE.Group();
    group.name = `component:${this.id}`;

    this.primitive = prim;
    this.gridUniforms = null;
    this.floorMat = null;
    this.pointsMat = null;
    this.gridHelper = null;
    this.axesHelper = null;

    if (prim === 'radial_shader_grid') {
      const majorHex = theme ? theme.resolveColor(this.props.majorColor || 'gridMajor') : '#38BDF8';
      const minorHex = theme ? theme.resolveColor(this.props.minorColor || 'gridMinor') : '#1E64B4';
      const majorCol = new THREE.Color(majorHex);
      const minorCol = new THREE.Color(minorHex);

      this.gridUniforms = {
        uRevealRadius: { value: size * 0.5 },
        uOpacity: { value: this.state.opacity },
        uMajorColor: { value: majorCol },
        uMinorColor: { value: minorCol },
        uMaxRadius: { value: size * 0.48 }
      };

      const mat = new THREE.ShaderMaterial({
        transparent: true,
        depthWrite: false,
        uniforms: this.gridUniforms,
        vertexShader: `
          varying vec3 vWorldPos;
          void main() {
            vec4 wp = modelMatrix * vec4(position, 1.0);
            vWorldPos = wp.xyz;
            gl_Position = projectionMatrix * viewMatrix * wp;
          }
        `,
        fragmentShader: `
          uniform float uRevealRadius;
          uniform float uOpacity;
          uniform vec3 uMajorColor;
          uniform vec3 uMinorColor;
          uniform float uMaxRadius;
          varying vec3 vWorldPos;

          float gridLine(vec2 coord, float scale, float thickness) {
            vec2 g = abs(fract(coord * scale - 0.5) - 0.5) / (fwidth(coord * scale) + 0.0001);
            float line = min(g.x, g.y);
            return 1.0 - min(line / thickness, 1.0);
          }

          void main() {
            vec2 p = vWorldPos.xz;
            float dist = length(p);
            float radialFade = smoothstep(uMaxRadius, uMaxRadius * 0.14, dist);
            float reveal = smoothstep(uRevealRadius, uRevealRadius - 3.5, dist);

            float minor = gridLine(p, 2.0, 1.0) * 0.18;
            float major = gridLine(p, 1.0, 1.45) * 0.44;
            float axisX = 1.0 - smoothstep(0.0, 0.04, abs(p.y));
            float axisZ = 1.0 - smoothstep(0.0, 0.04, abs(p.x));
            float axes = max(axisX, axisZ) * 0.36;

            vec3 col = uMinorColor * (minor + major) + uMajorColor * axes;
            float alpha = clamp(minor + major + axes, 0.0, 1.0) * radialFade * reveal * uOpacity;
            gl_FragColor = vec4(col, alpha);
          }
        `
      });

      const plane = new THREE.Mesh(new THREE.PlaneGeometry(size, size), mat);
      plane.rotation.x = -Math.PI / 2;
      plane.position.y = this.props.yOffset ?? 0.004;
      group.add(plane);
    } else if (prim === 'coordinate_grid') {
      const divisions = this.props.divisions ?? 20;
      const majorHex = theme ? theme.resolveColor(this.props.majorColor || 'gridMajor') : '#38BDF8';
      const minorHex = theme ? theme.resolveColor(this.props.minorColor || 'gridMinor') : '#334155';
      this.gridHelper = new THREE.GridHelper(size, divisions, new THREE.Color(majorHex), new THREE.Color(minorHex));
      if (this.gridHelper.material) {
        const mats = Array.isArray(this.gridHelper.material)
          ? this.gridHelper.material
          : [this.gridHelper.material];
        mats.forEach((m) => {
          m.transparent = true;
          m.opacity = 0.6;
        });
      }
      group.add(this.gridHelper);
    } else if (prim === 'axes') {
      const len = this.props.length ?? 4;
      this.axesHelper = new THREE.AxesHelper(len);
      if (this.axesHelper.material) {
        const mats = Array.isArray(this.axesHelper.material)
          ? this.axesHelper.material
          : [this.axesHelper.material];
        mats.forEach((m) => {
          m.transparent = true;
          m.opacity = this.state.opacity;
        });
      }
      group.add(this.axesHelper);
    } else if (prim === 'floor') {
      const floorHex = theme ? theme.resolveColor(this.props.color || 'floor') : '#061022';
      this.floorMat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(floorHex),
        roughness: this.props.roughness ?? 0.36,
        metalness: this.props.metalness ?? 0.38,
        transparent: true,
        opacity: this.state.opacity
      });
      const mesh = new THREE.Mesh(new THREE.PlaneGeometry(size, size), this.floorMat);
      mesh.rotation.x = -Math.PI / 2;
      mesh.position.y = this.props.yOffset ?? -0.01;
      mesh.receiveShadow = true;
      group.add(mesh);
    } else if (prim === 'point_cloud') {
      const count = this.props.count ?? 120;
      const spread = this.props.spread ?? 6;
      const positions = new Float32Array(count * 3);
      for (let i = 0; i < count; i += 1) {
        // Deterministic spatial distribution (zero Math.random)
        const r = Math.pow(seededUnit(i * 3 + 1), 0.65) * spread * 0.5;
        const theta = seededUnit(i * 3 + 2) * Math.PI * 2;
        const y = (seededUnit(i * 3 + 3) - 0.15) * spread * 0.55;
        positions[i * 3] = Math.cos(theta) * r;
        positions[i * 3 + 1] = Math.max(0.15, y);
        positions[i * 3 + 2] = Math.sin(theta) * r;
      }
      const geo = new THREE.BufferGeometry();
      geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
      const pColor = theme ? theme.resolveColor(this.props.color || 'cyan') : '#38BDF8';
      this.pointsMat = new THREE.PointsMaterial({
        color: new THREE.Color(pColor),
        size: this.props.pointSize ?? 0.12,
        transparent: true,
        opacity: this.state.opacity,
        sizeAttenuation: true
      });
      group.add(new THREE.Points(geo, this.pointsMat));
    }

    this.object3D = group;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    if (this.gridUniforms) {
      this.gridUniforms.uMajorColor.value.set(themeManager.resolveColor(this.props.majorColor || 'gridMajor'));
      this.gridUniforms.uMinorColor.value.set(themeManager.resolveColor(this.props.minorColor || 'gridMinor'));
    }
    if (this.floorMat) {
      this.floorMat.color.set(themeManager.resolveColor(this.props.color || 'floor'));
    }
    if (this.pointsMat) {
      this.pointsMat.color.set(themeManager.resolveColor(this.props.color || 'cyan'));
    }
    if (this.gridHelper) {
      const majorCol = new THREE.Color(themeManager.resolveColor(this.props.majorColor || 'gridMajor'));
      const minorCol = new THREE.Color(themeManager.resolveColor(this.props.minorColor || 'gridMinor'));
      const colorAttr = this.gridHelper.geometry?.getAttribute?.('color');
      if (colorAttr) {
        const divisions = this.props.divisions ?? 20;
        const centerLineIdx = divisions / 2;
        let v = 0;
        for (let i = 0; i <= divisions; i += 1) {
          const c = i === centerLineIdx ? majorCol : minorCol;
          // 4 vertices per grid step (2 per X line + 2 per Z line)
          for (let k = 0; k < 4; k += 1) {
            if (v < colorAttr.count) {
              colorAttr.setXYZ(v, c.r, c.g, c.b);
              v += 1;
            }
          }
        }
        colorAttr.needsUpdate = true;
      }
    }
  }

  update() {
    this.applyTransformToObject3D();
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const reveal = Math.max(0, Math.min(1, this.state.revealProgress));

    if (this.gridUniforms) {
      this.gridUniforms.uOpacity.value = o;
      this.gridUniforms.uRevealRadius.value = (this.props.size ?? 40) * 0.52 * reveal;
    }
    if (this.gridHelper?.material) {
      const mats = Array.isArray(this.gridHelper.material)
        ? this.gridHelper.material
        : [this.gridHelper.material];
      mats.forEach((m) => {
        m.opacity = 0.6 * o * reveal;
      });
    }
    if (this.axesHelper?.material) {
      const mats = Array.isArray(this.axesHelper.material)
        ? this.axesHelper.material
        : [this.axesHelper.material];
      mats.forEach((m) => {
        m.opacity = o * reveal;
      });
    }
    if (this.floorMat) {
      this.floorMat.opacity = o;
    }
    if (this.pointsMat) {
      this.pointsMat.opacity = o * reveal;
    }
  }
}
