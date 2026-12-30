/**
 * GridSquare3D — Parametric 3D mathematical square with translucent slab,
 * glowing 4-bar border frame, internal unit gridlines, and hinged outward extrusion.
 *
 * Works for any positive side length `side` (and configurable integer `divisions`
 * for internal unit sub-grid lines) along '-x', '+x', '-z', or '+z'.
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError } from '../../components/BaseComponent.js';

const VALID_AXES = new Set(['-x', '+x', '-z', '+z']);

export class GridSquare3D extends BaseComponent {
  static componentType = 'grid_square_3d';

  static validateProps(props, config) {
    super.validateProps(props, config);
    const side = props.side;
    if (!Number.isFinite(side) || side <= 0) {
      throw new ComponentConfigError(
        `GridSquare3D '${config?.id}' requires positive finite props.side (got ${side}).`,
        config?.id,
        GridSquare3D.componentType
      );
    }
    if (props.extrudeAxis !== undefined && !VALID_AXES.has(props.extrudeAxis)) {
      throw new ComponentConfigError(
        `GridSquare3D '${config?.id}' has invalid extrudeAxis '${props.extrudeAxis}'. Expected one of: -x, +x, -z, +z.`,
        config?.id,
        GridSquare3D.componentType
      );
    }
    if (props.divisions !== undefined && (!Number.isInteger(props.divisions) || props.divisions < 1)) {
      throw new ComponentConfigError(
        `GridSquare3D '${config?.id}' props.divisions must be a positive integer.`,
        config?.id,
        GridSquare3D.componentType
      );
    }
  }

  constructor(config, context = {}) {
    super(config, context);
    this.side = this.props.side;
    this.divisions = this.props.divisions ?? Math.max(1, Math.round(this.side));
    this.extrudeAxis = this.props.extrudeAxis || '+z';
    this.slabHeight = this.props.slabHeight ?? 0.22;

    this.state.extrudeProgress = Number.isFinite(this.props.initialExtrudeProgress)
      ? this.props.initialExtrudeProgress
      : 0;
    this.state.slabOpacity = Number.isFinite(this.props.initialSlabOpacity)
      ? this.props.initialSlabOpacity
      : 0.86;
    this.state.gridOpacity = Number.isFinite(this.props.initialGridOpacity)
      ? this.props.initialGridOpacity
      : 0.45;
    this.state.frameGlow = 0;
    if (Number.isFinite(this.props.rotationY)) {
      this.state.ry = this.props.rotationY;
    }
  }

  create(context = this.context) {
    super.create(context);
    const theme = context.themeManager;
    const colorHex = theme ? theme.resolveColor(this.props.color || 'blue') : '#38BDF8';
    const darkHex = this.props.darkColor
      ? theme
        ? theme.resolveColor(this.props.darkColor, this.props.darkColor)
        : this.props.darkColor
      : colorHex;

    const pivotGroup = new THREE.Group();
    pivotGroup.name = `component:${this.id}`;

    const sqGroup = new THREE.Group();
    const half = this.side / 2;
    if (this.extrudeAxis === '-x') sqGroup.position.set(-half, 0, 0);
    else if (this.extrudeAxis === '+x') sqGroup.position.set(half, 0, 0);
    else if (this.extrudeAxis === '-z') sqGroup.position.set(0, 0, -half);
    else sqGroup.position.set(0, 0, half);

    // 1. Translucent clearcoat slab
    const slabGeo = new THREE.BoxGeometry(Math.max(0.05, this.side - 0.04), this.slabHeight, Math.max(0.05, this.side - 0.04));
    this.slabMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color(darkHex),
      emissive: new THREE.Color(colorHex),
      emissiveIntensity: 0.22,
      roughness: 0.24,
      metalness: 0.32,
      clearcoat: 0.6,
      clearcoatRoughness: 0.18,
      transparent: true,
      opacity: this.state.slabOpacity
    });
    const slab = new THREE.Mesh(slabGeo, this.slabMat);
    slab.position.y = this.slabHeight / 2;
    slab.castShadow = true;
    slab.receiveShadow = true;
    sqGroup.add(slab);

    // 2. Glowing 4-bar frame border
    this.frameMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(colorHex),
      emissive: new THREE.Color(colorHex),
      emissiveIntensity: 0.65,
      roughness: 0.2,
      metalness: 0.55,
      transparent: true,
      opacity: 1.0
    });
    const ft = 0.065;
    const fh = this.slabHeight + 0.045;
    const topBar = new THREE.Mesh(new THREE.BoxGeometry(this.side, fh, ft), this.frameMat);
    topBar.position.set(0, fh / 2, -half + ft / 2);
    const botBar = new THREE.Mesh(new THREE.BoxGeometry(this.side, fh, ft), this.frameMat);
    botBar.position.set(0, fh / 2, half - ft / 2);
    const leftBar = new THREE.Mesh(new THREE.BoxGeometry(ft, fh, this.side), this.frameMat);
    leftBar.position.set(-half + ft / 2, fh / 2, 0);
    const rightBar = new THREE.Mesh(new THREE.BoxGeometry(ft, fh, this.side), this.frameMat);
    rightBar.position.set(half - ft / 2, fh / 2, 0);
    [topBar, botBar, leftBar, rightBar].forEach((b) => {
      b.castShadow = true;
      sqGroup.add(b);
    });

    // 3. Internal n × n unit gridlines
    const linePts = [];
    const ly = this.slabHeight + 0.008;
    const step = this.side / this.divisions;
    for (let i = 1; i < this.divisions; i += 1) {
      const offset = -half + i * step;
      linePts.push(new THREE.Vector3(offset, ly, -half + 0.04));
      linePts.push(new THREE.Vector3(offset, ly, half - 0.04));
      linePts.push(new THREE.Vector3(-half + 0.04, ly, offset));
      linePts.push(new THREE.Vector3(half - 0.04, ly, offset));
    }
    if (linePts.length > 0) {
      const gridGeo = new THREE.BufferGeometry().setFromPoints(linePts);
      this.gridLineMat = new THREE.LineBasicMaterial({
        color: new THREE.Color(theme?.getCurrentTheme?.().mode === 'light' ? '#0F172A' : '#FFFFFF'),
        transparent: true,
        opacity: this.state.gridOpacity
      });
      sqGroup.add(new THREE.LineSegments(gridGeo, this.gridLineMat));
    } else {
      this.gridLineMat = null;
    }

    pivotGroup.add(sqGroup);
    this.squareGroup = sqGroup;
    this.object3D = pivotGroup;
    this.update(context);
    return this;
  }

  applyTheme(theme, themeManager) {
    const colorHex = themeManager.resolveColor(this.props.color || 'blue');
    const darkHex = this.props.darkColor
      ? themeManager.resolveColor(this.props.darkColor, this.props.darkColor)
      : colorHex;
    if (this.slabMat) {
      this.slabMat.color.set(darkHex);
      this.slabMat.emissive.set(colorHex);
    }
    if (this.frameMat) {
      this.frameMat.color.set(colorHex);
      this.frameMat.emissive.set(colorHex);
    }
    if (this.gridLineMat) {
      this.gridLineMat.color.set(theme?.mode === 'light' ? '#0F172A' : '#FFFFFF');
    }
  }

  update() {
    if (!this.object3D) return;
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const extrude = Math.max(0, Math.min(1, this.state.extrudeProgress));
    const s = Math.max(0.0001, extrude);

    this.object3D.position.set(this.state.x, this.state.y, this.state.z);
    this.object3D.rotation.set(this.state.rx, this.state.ry, this.state.rz);

    if (this.extrudeAxis === '-x' || this.extrudeAxis === '+x') {
      this.object3D.scale.set(s, 1, 1);
    } else {
      this.object3D.scale.set(1, 1, s);
    }

    this.object3D.visible = this.state.visible && extrude > 0.001 && o > 0.001;

    if (this.slabMat) {
      this.slabMat.opacity = Math.max(0, Math.min(1, this.state.slabOpacity)) * o;
      this.slabMat.emissiveIntensity = 0.22 + this.state.emissiveBoost * 0.2;
    }
    if (this.frameMat) {
      this.frameMat.opacity = o;
      this.frameMat.emissiveIntensity = 0.65 + this.state.frameGlow * 1.0 + this.state.emissiveBoost * 0.6;
    }
    if (this.gridLineMat) {
      this.gridLineMat.opacity = Math.max(0, Math.min(1, this.state.gridOpacity)) * o;
    }
  }
}
