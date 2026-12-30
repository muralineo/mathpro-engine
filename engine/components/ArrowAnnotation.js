/**
 * ArrowAnnotation — Configurable 3D vector/annotation arrow (straight or curved)
 * with shaft, cone arrowhead, and deterministic `drawProgress` animation.
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError, setLineDrawProgress } from './BaseComponent.js';

function isVec3(value) {
  return Array.isArray(value) && value.length === 3 && value.every(Number.isFinite);
}

export class ArrowAnnotation extends BaseComponent {
  static componentType = 'arrow_annotation';

  static validateProps(props, config) {
    super.validateProps(props, config);
    if (!isVec3(props.from) || !isVec3(props.to)) {
      throw new ComponentConfigError(
        `ArrowAnnotation '${config?.id}' requires props.from and props.to as [x, y, z] numeric arrays.`,
        config?.id,
        ArrowAnnotation.componentType
      );
    }
    if (props.headLength !== undefined && (!Number.isFinite(props.headLength) || props.headLength <= 0)) {
      throw new ComponentConfigError(
        `ArrowAnnotation '${config?.id}' props.headLength must be a positive number.`,
        config?.id,
        ArrowAnnotation.componentType
      );
    }
    if (props.headRadius !== undefined && (!Number.isFinite(props.headRadius) || props.headRadius <= 0)) {
      throw new ComponentConfigError(
        `ArrowAnnotation '${config?.id}' props.headRadius must be a positive number.`,
        config?.id,
        ArrowAnnotation.componentType
      );
    }
  }

  create(context = this.context) {
    super.create(context);
    const theme = context.themeManager;
    const colorHex = theme ? theme.resolveColor(this.props.color || 'gold') : '#FDE047';

    const from = new THREE.Vector3(...this.props.from);
    const to = new THREE.Vector3(...this.props.to);
    const arcHeight = this.props.arcHeight ?? 0;

    let points;
    let tangent;
    if (arcHeight !== 0) {
      const mid = new THREE.Vector3().addVectors(from, to).multiplyScalar(0.5);
      mid.y += arcHeight;
      const curve = new THREE.QuadraticBezierCurve3(from, mid, to);
      points = curve.getPoints(48);
      tangent = curve.getTangent(1).normalize();
    } else {
      // Subdivide straight arrows so draw_edges animates smoothly instead of snapping
      const segments = 32;
      points = [];
      for (let i = 0; i <= segments; i += 1) {
        points.push(from.clone().lerp(to, i / segments));
      }
      tangent = new THREE.Vector3().subVectors(to, from);
      if (tangent.lengthSq() > 1e-8) tangent.normalize();
      else tangent.set(0, 1, 0);
    }

    const group = new THREE.Group();
    group.name = `component:${this.id}`;

    const lineGeo = new THREE.BufferGeometry().setFromPoints(points);
    this.lineMat = new THREE.LineBasicMaterial({
      color: new THREE.Color(colorHex),
      transparent: true,
      opacity: this.state.opacity
    });
    this.shaft = new THREE.Line(lineGeo, this.lineMat);
    group.add(this.shaft);

    const headLen = this.props.headLength ?? 0.34;
    const headRadius = this.props.headRadius ?? 0.13;
    const coneGeo = new THREE.ConeGeometry(headRadius, headLen, 16);
    this.headMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(colorHex),
      emissive: new THREE.Color(colorHex),
      emissiveIntensity: 0.45,
      roughness: 0.3,
      transparent: true,
      opacity: this.state.opacity
    });
    this.head = new THREE.Mesh(coneGeo, this.headMat);
    this.head.position.copy(to);
    this.head.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), tangent);
    group.add(this.head);

    this.object3D = group;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    const colorHex = themeManager.resolveColor(this.props.color || 'gold');
    if (this.lineMat) this.lineMat.color.set(colorHex);
    if (this.headMat) {
      this.headMat.color.set(colorHex);
      this.headMat.emissive.set(colorHex);
    }
  }

  update() {
    this.applyTransformToObject3D();
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const draw = Math.max(0, Math.min(1, this.state.drawProgress));
    const reveal = Math.max(0, Math.min(1, this.state.revealProgress));
    const progress = draw * reveal;

    if (this.lineMat) this.lineMat.opacity = o;
    if (this.shaft) setLineDrawProgress(this.shaft, progress);
    if (this.head && this.headMat) {
      const headVis = progress > 0.78 ? (progress - 0.78) / 0.22 : 0;
      this.head.visible = this.state.visible && headVis > 0.01 && o > 0.01;
      this.headMat.opacity = o * headVis;
    }
  }
}
