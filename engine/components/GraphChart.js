/**
 * GraphChart — Reusable 3D mathematical graph and chart component supporting
 * function curves (sin, cos, quadratic, linear, gaussian, exp, or custom points),
 * bar charts, and scatter plots with progressive reveal animation.
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError, setLineDrawProgress } from './BaseComponent.js';

const VALID_KINDS = new Set(['function', 'bar', 'scatter']);

function evaluateFunction(fnName, x, params = {}) {
  const amp = params.amplitude ?? 1;
  const freq = params.frequency ?? 1;
  const offset = params.offset ?? 0;
  switch (fnName) {
    case 'sin':
      return amp * Math.sin(freq * x) + offset;
    case 'cos':
      return amp * Math.cos(freq * x) + offset;
    case 'quadratic':
      return (params.a ?? 0.25) * x * x + (params.b ?? 0) * x + (params.c ?? 0);
    case 'linear':
      return (params.m ?? 0.6) * x + (params.b ?? 0);
    case 'gaussian':
      return amp * Math.exp(-Math.pow(x - offset, 2) / (2 * Math.pow(params.sigma ?? 1.2, 2)));
    case 'exp':
      return amp * Math.exp((params.rate ?? 0.35) * x) + offset;
    default:
      return amp * Math.sin(freq * x) + offset;
  }
}

export class GraphChart extends BaseComponent {
  static componentType = 'graph_chart';

  static validateProps(props, config) {
    super.validateProps(props, config);
    const kind = props.chartType || 'function';
    if (!VALID_KINDS.has(kind)) {
      throw new ComponentConfigError(
        `GraphChart '${config?.id}' has invalid chartType '${kind}'.`,
        config?.id,
        GraphChart.componentType
      );
    }
    if (props.width !== undefined && (!Number.isFinite(props.width) || props.width <= 0)) {
      throw new ComponentConfigError(
        `GraphChart '${config?.id}' props.width must be a positive number.`,
        config?.id,
        GraphChart.componentType
      );
    }
    if (props.height !== undefined && (!Number.isFinite(props.height) || props.height <= 0)) {
      throw new ComponentConfigError(
        `GraphChart '${config?.id}' props.height must be a positive number.`,
        config?.id,
        GraphChart.componentType
      );
    }
    if (
      props.xRange !== undefined &&
      (!Array.isArray(props.xRange) ||
        props.xRange.length !== 2 ||
        !Number.isFinite(props.xRange[0]) ||
        !Number.isFinite(props.xRange[1]) ||
        props.xRange[0] >= props.xRange[1])
    ) {
      throw new ComponentConfigError(
        `GraphChart '${config?.id}' props.xRange must be [min, max] with min < max.`,
        config?.id,
        GraphChart.componentType
      );
    }
    if (kind === 'bar' && (!Array.isArray(props.values) || props.values.length === 0)) {
      throw new ComponentConfigError(
        `GraphChart '${config?.id}' bar chart requires a non-empty props.values array.`,
        config?.id,
        GraphChart.componentType
      );
    }
    if (kind === 'scatter' && (!Array.isArray(props.points) || props.points.length === 0)) {
      throw new ComponentConfigError(
        `GraphChart '${config?.id}' scatter chart requires a non-empty props.points array.`,
        config?.id,
        GraphChart.componentType
      );
    }
  }

  create(context = this.context) {
    super.create(context);
    const theme = context.themeManager;
    const width = this.props.width ?? 8;
    const height = this.props.height ?? 4.5;
    const halfW = width * 0.5;
    const halfH = height * 0.5;
    const axisColor = theme ? theme.resolveColor(this.props.axisColor || 'textMuted') : '#94A3B8';
    const gridColor = theme ? theme.resolveColor(this.props.gridColor || 'gridMinor') : '#334155';

    const group = new THREE.Group();
    group.name = `component:${this.id}`;
    this.linesToReveal = [];
    this.bars = [];
    this.seriesMaterials = [];
    this._seriesColorKeys = [];

    // Subtle background grid
    const gridVerts = [];
    const cols = this.props.gridColumns ?? 8;
    const rows = this.props.gridRows ?? 6;
    for (let i = 0; i <= cols; i += 1) {
      const gx = -halfW + (width * i) / cols;
      gridVerts.push(new THREE.Vector3(gx, -halfH, 0), new THREE.Vector3(gx, halfH, 0));
    }
    for (let j = 0; j <= rows; j += 1) {
      const gy = -halfH + (height * j) / rows;
      gridVerts.push(new THREE.Vector3(-halfW, gy, 0), new THREE.Vector3(halfW, gy, 0));
    }
    const gridGeo = new THREE.BufferGeometry().setFromPoints(gridVerts);
    this.gridMat = new THREE.LineBasicMaterial({
      color: new THREE.Color(gridColor),
      transparent: true,
      opacity: 0.28
    });
    group.add(new THREE.LineSegments(gridGeo, this.gridMat));

    // X and Y axes
    const axisGeo = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(-halfW - 0.3, 0, 0.01),
      new THREE.Vector3(halfW + 0.3, 0, 0.01),
      new THREE.Vector3(0, -halfH - 0.25, 0.01),
      new THREE.Vector3(0, halfH + 0.3, 0.01)
    ]);
    this.axisMat = new THREE.LineBasicMaterial({
      color: new THREE.Color(axisColor),
      transparent: true,
      opacity: 0.9
    });
    group.add(new THREE.LineSegments(axisGeo, this.axisMat));

    const kind = this.props.chartType || 'function';
    if (kind === 'function') {
      const seriesList = Array.isArray(this.props.series)
        ? this.props.series
        : [{ fn: this.props.fn || 'sin', color: this.props.color || 'cyan', params: this.props.params || {} }];
      const xRange = this.props.xRange || [-Math.PI * 1.5, Math.PI * 1.5];
      const yScale = this.props.yScale ?? 1.25;
      const samples = this.props.samples ?? 140;

      for (const s of seriesList) {
        const pts = [];
        if (Array.isArray(s.points) && s.points.length >= 2) {
          for (const [px, py] of s.points) {
            pts.push(new THREE.Vector3(px, py, 0.05));
          }
        } else {
          for (let i = 0; i <= samples; i += 1) {
            const t = i / samples;
            const x = xRange[0] + (xRange[1] - xRange[0]) * t;
            const y = evaluateFunction(s.fn || 'sin', x, s.params || {});
            const sx = -halfW + width * t;
            const sy = Math.max(-halfH, Math.min(halfH, y * yScale));
            pts.push(new THREE.Vector3(sx, sy, 0.06));
          }
        }
        const curveGeo = new THREE.BufferGeometry().setFromPoints(pts);
        const sColor = theme ? theme.resolveColor(s.color || 'cyan') : s.color || '#38BDF8';
        const curveMat = new THREE.LineBasicMaterial({
          color: new THREE.Color(sColor),
          transparent: true,
          opacity: 1
        });
        const line = new THREE.Line(curveGeo, curveMat);
        group.add(line);
        this.linesToReveal.push(line);
        this.seriesMaterials.push(curveMat);
        this._seriesColorKeys.push(s.color || 'cyan');
      }
    } else if (kind === 'bar') {
      const values = this.props.values;
      const maxVal = Math.max(...values, 1);
      const slotW = width / values.length;
      const barW = slotW * 0.62;
      const barColor = theme ? theme.resolveColor(this.props.color || 'green') : '#34D399';
      values.forEach((v, idx) => {
        const barH = Math.max(0.05, (v / maxVal) * (height * 0.85));
        const geo = new THREE.BoxGeometry(barW, barH, 0.28);
        const mat = new THREE.MeshStandardMaterial({
          color: new THREE.Color(barColor),
          emissive: new THREE.Color(barColor),
          emissiveIntensity: 0.2,
          roughness: 0.35,
          transparent: true,
          opacity: 0.9
        });
        const mesh = new THREE.Mesh(geo, mat);
        mesh.position.set(-halfW + slotW * (idx + 0.5), -halfH + barH * 0.5, 0.14);
        group.add(mesh);
        this.bars.push({ mesh, targetH: barH, baseY: -halfH });
        this.seriesMaterials.push(mat);
        this._seriesColorKeys.push(this.props.color || 'green');
      });
    } else if (kind === 'scatter') {
      const scatterColor = theme ? theme.resolveColor(this.props.color || 'orange') : '#FB923C';
      const geo = new THREE.SphereGeometry(this.props.pointRadius ?? 0.12, 16, 12);
      const mat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(scatterColor),
        emissive: new THREE.Color(scatterColor),
        emissiveIntensity: 0.35,
        transparent: true,
        opacity: 1
      });
      this.seriesMaterials.push(mat);
      this._seriesColorKeys.push(this.props.color || 'orange');
      for (const [px, py] of this.props.points) {
        const dot = new THREE.Mesh(geo, mat);
        dot.position.set(px, py, 0.08);
        group.add(dot);
      }
    }

    this.object3D = group;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    if (this.gridMat) {
      this.gridMat.color.set(themeManager.resolveColor(this.props.gridColor || 'gridMinor'));
    }
    if (this.axisMat) {
      this.axisMat.color.set(themeManager.resolveColor(this.props.axisColor || 'textMuted'));
    }
    this.seriesMaterials.forEach((mat, idx) => {
      const hex = themeManager.resolveColor(this._seriesColorKeys[idx] || 'cyan');
      mat.color.set(hex);
      if (mat.emissive) mat.emissive.set(hex);
    });
  }

  update() {
    this.applyTransformToObject3D();
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const draw = Math.max(0, Math.min(1, this.state.drawProgress));
    const reveal = Math.max(0, Math.min(1, this.state.revealProgress));
    const effective = draw * reveal;

    if (this.gridMat) this.gridMat.opacity = 0.28 * o;
    if (this.axisMat) this.axisMat.opacity = 0.9 * o;

    for (const mat of this.seriesMaterials) {
      mat.opacity = o;
    }
    for (const line of this.linesToReveal) {
      setLineDrawProgress(line, effective);
    }
    for (const bar of this.bars) {
      const s = Math.max(0.001, effective);
      bar.mesh.scale.y = s;
      bar.mesh.position.y = bar.baseY + (bar.targetH * s) * 0.5;
    }
  }
}
