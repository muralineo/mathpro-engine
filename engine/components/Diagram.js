/**
 * Diagram — Config-driven node-and-edge schematic component.
 * Supports both '2d' (SVG overlay) and '3d' (Three.js node cards/edges) modes.
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError, setLineDrawProgress } from './BaseComponent.js';

const SVG_NS = 'http://www.w3.org/2000/svg';

function createSvgEl(doc, tag, attrs = {}) {
  const el =
    typeof doc.createElementNS === 'function'
      ? doc.createElementNS(SVG_NS, tag)
      : doc.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

export class Diagram extends BaseComponent {
  static componentType = 'diagram';

  static validateProps(props, config) {
    super.validateProps(props, config);
    if (!Array.isArray(props.nodes) || props.nodes.length === 0) {
      throw new ComponentConfigError(
        `Diagram '${config?.id}' requires a non-empty props.nodes array.`,
        config?.id,
        Diagram.componentType
      );
    }
    const ids = new Set();
    for (const node of props.nodes) {
      if (!node || typeof node.id !== 'string' || !node.id) {
        throw new ComponentConfigError(
          `Diagram '${config?.id}' contains a node missing a valid id.`,
          config?.id,
          Diagram.componentType
        );
      }
      if (ids.has(node.id)) {
        throw new ComponentConfigError(
          `Diagram '${config?.id}' has duplicate node id '${node.id}'.`,
          config?.id,
          Diagram.componentType
        );
      }
      ids.add(node.id);
    }
    if (props.edges !== undefined) {
      if (!Array.isArray(props.edges)) {
        throw new ComponentConfigError(
          `Diagram '${config?.id}' props.edges must be an array.`,
          config?.id,
          Diagram.componentType
        );
      }
      for (const edge of props.edges) {
        if (!ids.has(edge?.from) || !ids.has(edge?.to)) {
          throw new ComponentConfigError(
            `Diagram '${config?.id}' edge '${edge?.from}' -> '${edge?.to}' references unknown node id.`,
            config?.id,
            Diagram.componentType
          );
        }
      }
    }
  }

  create(context = this.context) {
    super.create(context);
    this.mode = this.props.mode || '2d';
    if (this.mode === '3d') {
      this._create3D(context);
    } else {
      this._create2D(context);
    }
    this.update(context);
    return this;
  }

  _create2D(context) {
    const doc = context.documentRef;
    const theme = context.themeManager;
    const wrap = this.createElement(doc, 'div', 'mp-diagram-overlay');
    if (!wrap) return;

    const vbW = this.props.viewBoxWidth ?? 1000;
    const vbH = this.props.viewBoxHeight ?? 420;
    const svg = createSvgEl(doc, 'svg', {
      viewBox: `0 0 ${vbW} ${vbH}`,
      class: 'mp-diagram-svg'
    });

    const defs = createSvgEl(doc, 'defs');
    const scenePrefix = context.scene?.id ? `${context.scene.id}-` : '';
    const markerId = `mp-arrow-${scenePrefix}${this.id}`;
    const marker = createSvgEl(doc, 'marker', {
      id: markerId,
      markerWidth: 10,
      markerHeight: 10,
      refX: 8,
      refY: 3.5,
      orient: 'auto'
    });
    const arrowColor = theme ? theme.resolveColor(this.props.edgeColor || 'cyan') : '#38BDF8';
    const polygon = createSvgEl(doc, 'polygon', {
      points: '0 0, 10 3.5, 0 7',
      fill: arrowColor
    });
    this._arrowPolygon = polygon;
    marker.appendChild(polygon);
    defs.appendChild(marker);
    svg.appendChild(defs);

    const nodesById = new Map();
    const nodeW = this.props.nodeWidth ?? 210;
    const nodeH = this.props.nodeHeight ?? 84;
    this.edgeElements = [];
    this.nodeElements = [];
    this._svgEdgeLines = [];
    this._svgEdgeLabels = [];
    this._svgNodes = [];

    for (const node of this.props.nodes) {
      nodesById.set(node.id, node);
    }

    // Draw edges behind nodes
    for (const edge of this.props.edges || []) {
      const from = nodesById.get(edge.from);
      const to = nodesById.get(edge.to);
      const fx = from.x ?? 0;
      const fy = from.y ?? 0;
      const tx = to.x ?? 0;
      const ty = to.y ?? 0;
      const dx = tx - fx;
      const dy = ty - fy;
      const len = Math.max(1, Math.hypot(dx, dy));
      const padStart = nodeW * 0.52;
      const padEnd = nodeW * 0.56;
      const x1 = fx + (dx / len) * (len > padStart + padEnd ? padStart : 0);
      const y1 = fy + (dy / len) * (len > padStart + padEnd ? padStart * 0.25 : 0);
      const x2 = tx - (dx / len) * (len > padStart + padEnd ? padEnd : 0);
      const y2 = ty - (dy / len) * (len > padStart + padEnd ? padEnd * 0.25 : 0);
      const eColor = theme ? theme.resolveColor(edge.color || this.props.edgeColor || 'cyan') : '#38BDF8';

      const line = createSvgEl(doc, 'line', {
        x1: x1.toFixed(1),
        y1: y1.toFixed(1),
        x2: x2.toFixed(1),
        y2: y2.toFixed(1),
        stroke: eColor,
        'stroke-width': edge.width ?? 3,
        'marker-end': `url(#${markerId})`
      });
      svg.appendChild(line);
      this.edgeElements.push(line);
      this._svgEdgeLines.push({ el: line, colorKey: edge.color || this.props.edgeColor || 'cyan' });

      if (edge.label) {
        const lbl = createSvgEl(doc, 'text', {
          x: ((x1 + x2) * 0.5).toFixed(1),
          y: ((y1 + y2) * 0.5 - 12).toFixed(1),
          'text-anchor': 'middle',
          fill: theme ? theme.resolveColor('textMuted') : '#94A3B8',
          'font-size': 15,
          'font-weight': 600
        });
        lbl.textContent = edge.label;
        svg.appendChild(lbl);
        this.edgeElements.push(lbl);
        this._svgEdgeLabels.push(lbl);
      }
    }

    // Draw nodes
    for (const node of this.props.nodes) {
      const g = createSvgEl(doc, 'g', {
        transform: `translate(${(node.x ?? 0) - nodeW * 0.5}, ${(node.y ?? 0) - nodeH * 0.5})`
      });
      const nColor = theme ? theme.resolveColor(node.color || 'primary') : '#38BDF8';
      const fill = theme ? theme.resolveColor('surface') : 'rgba(6,14,30,0.9)';
      const textCol = theme ? theme.resolveColor('text') : '#F8FAFC';
      const mutedCol = theme ? theme.resolveColor('textMuted') : '#94A3B8';

      const rect = createSvgEl(doc, 'rect', {
        width: nodeW,
        height: nodeH,
        rx: 14,
        fill,
        stroke: nColor,
        'stroke-width': 2.2
      });
      g.appendChild(rect);

      const title = createSvgEl(doc, 'text', {
        x: nodeW * 0.5,
        y: node.subtitle ? nodeH * 0.42 : nodeH * 0.56,
        'text-anchor': 'middle',
        fill: textCol,
        'font-size': 21,
        'font-weight': 700
      });
      title.textContent = node.label || node.id;
      g.appendChild(title);

      let subEl = null;
      if (node.subtitle) {
        subEl = createSvgEl(doc, 'text', {
          x: nodeW * 0.5,
          y: nodeH * 0.72,
          'text-anchor': 'middle',
          fill: mutedCol,
          'font-size': 14,
          'font-weight': 500
        });
        subEl.textContent = node.subtitle;
        g.appendChild(subEl);
      }

      svg.appendChild(g);
      this.nodeElements.push(g);
      this._svgNodes.push({ rect, title, sub: subEl, colorKey: node.color || 'primary' });
    }

    wrap.appendChild(svg);
    this.svgEl = svg;
    this.element = wrap;
  }

  _create3D(context) {
    const theme = context.themeManager;
    const group = new THREE.Group();
    group.name = `component:${this.id}`;
    this.nodeMeshes = [];
    this.edgeLines3D = [];
    this._node3DColorKeys = [];
    this._edge3DColorKeys = [];

    const nodesById = new Map();
    for (const node of this.props.nodes) {
      nodesById.set(node.id, node);
      const colorKey = node.color || 'cyan';
      const colorHex = theme ? theme.resolveColor(colorKey) : '#38BDF8';
      const geo = new THREE.BoxGeometry(node.width ?? 1.4, node.height ?? 0.9, node.depth ?? 0.3);
      const mat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(colorHex),
        emissive: new THREE.Color(colorHex),
        emissiveIntensity: 0.25,
        roughness: 0.35,
        transparent: true,
        opacity: 0.9
      });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.position.set(node.x ?? 0, node.y ?? 0, node.z ?? 0);
      group.add(mesh);
      this.nodeMeshes.push(mesh);
      this._node3DColorKeys.push(colorKey);
    }

    for (const edge of this.props.edges || []) {
      const a = nodesById.get(edge.from);
      const b = nodesById.get(edge.to);
      const geo = new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(a.x ?? 0, a.y ?? 0, a.z ?? 0),
        new THREE.Vector3(b.x ?? 0, b.y ?? 0, b.z ?? 0)
      ]);
      const eColorKey = edge.color || 'textMuted';
      const eColor = theme ? theme.resolveColor(eColorKey) : '#94A3B8';
      const mat = new THREE.LineBasicMaterial({ color: new THREE.Color(eColor), transparent: true, opacity: 0.9 });
      const line = new THREE.Line(geo, mat);
      group.add(line);
      this.edgeLines3D.push(line);
      this._edge3DColorKeys.push(eColorKey);
    }

    this.object3D = group;
  }

  applyTheme(_theme, themeManager) {
    if (this.mode === '3d') {
      this.nodeMeshes?.forEach((m, idx) => {
        const hex = themeManager.resolveColor(this._node3DColorKeys[idx] || 'cyan');
        m.material.color.set(hex);
        m.material.emissive.set(hex);
      });
      this.edgeLines3D?.forEach((l, idx) => {
        l.material.color.set(themeManager.resolveColor(this._edge3DColorKeys[idx] || 'textMuted'));
      });
      return;
    }
    if (this._arrowPolygon) {
      this._arrowPolygon.setAttribute('fill', themeManager.resolveColor(this.props.edgeColor || 'cyan'));
    }
    for (const item of this._svgEdgeLines || []) {
      item.el.setAttribute('stroke', themeManager.resolveColor(item.colorKey));
    }
    for (const lbl of this._svgEdgeLabels || []) {
      lbl.setAttribute('fill', themeManager.resolveColor('textMuted'));
    }
    const surface = themeManager.resolveColor('surface');
    const textCol = themeManager.resolveColor('text');
    const mutedCol = themeManager.resolveColor('textMuted');
    for (const node of this._svgNodes || []) {
      node.rect.setAttribute('fill', surface);
      node.rect.setAttribute('stroke', themeManager.resolveColor(node.colorKey));
      node.title.setAttribute('fill', textCol);
      if (node.sub) node.sub.setAttribute('fill', mutedCol);
    }
  }

  update() {
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const stepP = Math.max(0, Math.min(1, this.state.stepProgress));
    const revealP = Math.max(0, Math.min(1, this.state.revealProgress));
    const progress = Math.min(stepP, revealP);

    if (this.mode === '3d') {
      this.applyTransformToObject3D();
      this.nodeMeshes?.forEach((m, idx) => {
        const local = Math.max(0, Math.min(1, progress * this.nodeMeshes.length - idx));
        m.material.opacity = 0.9 * o * local;
      });
      this.edgeLines3D?.forEach((l) => {
        l.material.opacity = 0.9 * o;
        setLineDrawProgress(l, this.state.drawProgress * progress);
      });
      return;
    }

    this.applyTransformToElement();
    if (this.nodeElements) {
      const count = this.nodeElements.length;
      this.nodeElements.forEach((el, idx) => {
        const local = Math.max(0, Math.min(1, progress * count - idx * 0.65));
        el.style.opacity = local.toFixed(3);
      });
    }
    if (this.edgeElements) {
      const count = Math.max(1, this.edgeElements.length);
      this.edgeElements.forEach((el, idx) => {
        const local = Math.max(0, Math.min(1, progress * count - idx * 0.55));
        el.style.opacity = local.toFixed(3);
      });
    }
  }
}
