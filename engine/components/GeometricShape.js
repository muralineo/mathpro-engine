/**
 * GeometricShape — Reusable 3D geometric primitives with shaded mesh,
 * wireframe edge overlay, and deterministic `drawProgress` edge animation.
 *
 * Supported shapes: box, sphere, cylinder, cone, torus, plane, polygon, prism, line_segment.
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError, setLineDrawProgress } from './BaseComponent.js';

const SUPPORTED_SHAPES = new Set([
  'box',
  'sphere',
  'cylinder',
  'cone',
  'torus',
  'plane',
  'polygon',
  'prism',
  'line_segment'
]);

export class GeometricShape extends BaseComponent {
  static componentType = 'geometric_shape';

  static validateProps(props, config) {
    super.validateProps(props, config);
    const shape = props.shape || 'box';
    if (!SUPPORTED_SHAPES.has(shape)) {
      throw new ComponentConfigError(
        `GeometricShape '${config?.id}' has unsupported shape '${shape}'. Supported: ${Array.from(SUPPORTED_SHAPES).join(', ')}.`,
        config?.id,
        GeometricShape.componentType
      );
    }
    if (shape === 'polygon' || shape === 'prism') {
      if (props.vertices !== undefined) {
        const validVerts =
          Array.isArray(props.vertices) &&
          props.vertices.length >= 3 &&
          props.vertices.every((v) => Array.isArray(v) && v.length >= 2 && Number.isFinite(v[0]) && Number.isFinite(v[1]));
        if (!validVerts) {
          throw new ComponentConfigError(
            `GeometricShape '${config?.id}' requires at least 3 valid [x, y] vertices for '${shape}'.`,
            config?.id,
            GeometricShape.componentType
          );
        }
      }
    }
    if (shape === 'line_segment') {
      const isVec3 = (v) => Array.isArray(v) && v.length === 3 && v.every(Number.isFinite);
      if ((props.from !== undefined && !isVec3(props.from)) || (props.to !== undefined && !isVec3(props.to))) {
        throw new ComponentConfigError(
          `GeometricShape '${config?.id}' line_segment requires numeric [x, y, z] from/to arrays.`,
          config?.id,
          GeometricShape.componentType
        );
      }
    }
    for (const key of ['size', 'width', 'height', 'depth', 'radius', 'radiusTop', 'radiusBottom', 'tube', 'segments']) {
      if (props[key] !== undefined && (!Number.isFinite(props[key]) || props[key] <= 0)) {
        throw new ComponentConfigError(
          `GeometricShape '${config?.id}' props.${key} must be a positive number.`,
          config?.id,
          GeometricShape.componentType
        );
      }
    }
  }

  _buildGeometry() {
    const p = this.props;
    const shape = p.shape || 'box';
    const size = p.size ?? 1.5;

    switch (shape) {
      case 'box':
        return new THREE.BoxGeometry(p.width ?? size, p.height ?? size, p.depth ?? size);
      case 'sphere':
        return new THREE.SphereGeometry(p.radius ?? size * 0.6, p.segments ?? 32, p.segments ?? 24);
      case 'cylinder':
        return new THREE.CylinderGeometry(
          p.radiusTop ?? p.radius ?? size * 0.45,
          p.radiusBottom ?? p.radius ?? size * 0.45,
          p.height ?? size,
          p.segments ?? 32
        );
      case 'cone':
        return new THREE.ConeGeometry(p.radius ?? size * 0.55, p.height ?? size * 1.15, p.segments ?? 32);
      case 'torus':
        return new THREE.TorusGeometry(p.radius ?? size * 0.6, p.tube ?? size * 0.18, 24, p.segments ?? 48);
      case 'plane':
        return new THREE.PlaneGeometry(p.width ?? size, p.height ?? size);
      case 'polygon': {
        const verts = p.vertices || [[0, 0], [size, 0], [size * 0.5, size * 0.866]];
        const threeShape = new THREE.Shape();
        threeShape.moveTo(verts[0][0], verts[0][1]);
        for (let i = 1; i < verts.length; i += 1) {
          threeShape.lineTo(verts[i][0], verts[i][1]);
        }
        threeShape.closePath();
        return new THREE.ShapeGeometry(threeShape);
      }
      case 'prism': {
        const verts = p.vertices || [[0, 0], [size, 0], [size * 0.5, size * 0.866]];
        const threeShape = new THREE.Shape();
        threeShape.moveTo(verts[0][0], verts[0][1]);
        for (let i = 1; i < verts.length; i += 1) {
          threeShape.lineTo(verts[i][0], verts[i][1]);
        }
        threeShape.closePath();
        const geo = new THREE.ExtrudeGeometry(threeShape, {
          depth: p.depth ?? p.height ?? size * 0.35,
          bevelEnabled: p.bevel !== false,
          bevelThickness: 0.04,
          bevelSize: 0.04,
          bevelSegments: 2
        });
        geo.center();
        return geo;
      }
      case 'line_segment': {
        const from = new THREE.Vector3(...(p.from || [0, 0, 0]));
        const to = new THREE.Vector3(...(p.to || [size, 0, 0]));
        const pts = [];
        for (let i = 0; i <= 32; i += 1) {
          pts.push(from.clone().lerp(to, i / 32));
        }
        return new THREE.BufferGeometry().setFromPoints(pts);
      }
      default:
        return new THREE.BoxGeometry(size, size, size);
    }
  }

  create(context = this.context) {
    super.create(context);
    const theme = context.themeManager;
    const colorHex = theme ? theme.resolveColor(this.props.color || 'cyan') : this.props.color || '#38BDF8';
    const edgeColorHex = theme
      ? theme.resolveColor(this.props.edgeColor || colorHex)
      : this.props.edgeColor || colorHex;

    const group = new THREE.Group();
    group.name = `component:${this.id}`;

    const shape = this.props.shape || 'box';
    const geo = this._buildGeometry();

    if (shape === 'line_segment') {
      this.edgeMaterial = new THREE.LineBasicMaterial({
        color: new THREE.Color(colorHex),
        transparent: true,
        opacity: this.state.opacity
      });
      this.edgeLines = new THREE.Line(geo, this.edgeMaterial);
      group.add(this.edgeLines);
      this.mesh = null;
      this.material = null;
    } else {
      this.baseFillOpacity = this.props.fillOpacity ?? 0.86;
      this.baseEmissiveIntensity = this.props.emissiveIntensity ?? 0.22;
      this.material = new THREE.MeshStandardMaterial({
        color: new THREE.Color(colorHex),
        emissive: new THREE.Color(colorHex),
        emissiveIntensity: this.baseEmissiveIntensity,
        roughness: this.props.roughness ?? 0.32,
        metalness: this.props.metalness ?? 0.28,
        transparent: true,
        opacity: this.baseFillOpacity * this.state.opacity,
        side: shape === 'plane' || shape === 'polygon' ? THREE.DoubleSide : THREE.FrontSide
      });

      this.mesh = new THREE.Mesh(geo, this.material);
      this.mesh.castShadow = this.props.castShadow !== false;
      this.mesh.receiveShadow = this.props.receiveShadow !== false;
      group.add(this.mesh);

      if (this.props.showEdges !== false) {
        const edgeGeo = new THREE.EdgesGeometry(geo, this.props.edgeThresholdAngle ?? 20);
        this.edgeMaterial = new THREE.LineBasicMaterial({
          color: new THREE.Color(edgeColorHex),
          transparent: true,
          opacity: this.state.opacity
        });
        this.edgeLines = new THREE.LineSegments(edgeGeo, this.edgeMaterial);
        this.edgeLines.scale.setScalar(1.003);
        group.add(this.edgeLines);
      }
    }

    this.object3D = group;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    const colorHex = themeManager.resolveColor(this.props.color || 'cyan');
    const edgeColorHex = themeManager.resolveColor(this.props.edgeColor || colorHex);
    if (this.material) {
      this.material.color.set(colorHex);
      this.material.emissive.set(colorHex);
    }
    if (this.edgeMaterial) {
      this.edgeMaterial.color.set(edgeColorHex);
    }
  }

  update() {
    this.applyTransformToObject3D();
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const draw = Math.max(0, Math.min(1, this.state.drawProgress));
    const reveal = Math.max(0, Math.min(1, this.state.revealProgress));

    if (this.material && this.mesh) {
      // Fade fill in gently as edges draw if drawProgress is animating
      const fillFactor = draw < 0.99 ? Math.max(0, (draw - 0.15) / 0.85) : 1;
      const fillOpacity = this.baseFillOpacity * o * fillFactor * reveal;
      this.material.opacity = fillOpacity;
      this.material.emissiveIntensity = this.baseEmissiveIntensity + this.state.emissiveBoost * 0.9;
      this.mesh.visible = this.state.visible && fillOpacity > 0.001;
    }
    if (this.edgeLines && this.edgeMaterial) {
      this.edgeMaterial.opacity = o * reveal;
      setLineDrawProgress(this.edgeLines, draw);
    }
  }
}
