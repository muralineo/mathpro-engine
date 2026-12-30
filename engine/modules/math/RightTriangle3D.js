/**
 * RightTriangle3D — Parametric 3D right-angled triangle component for Mathpro.
 *
 * Supports arbitrary positive legs (a, b) and computes exact hypotenuse c = hypot(a, b)
 * and inclination angle hypAngle = -atan2(a, b).
 *
 * Coordinate convention (local space):
 *   - Right angle (90°) vertex at (0, 0, 0)
 *   - Leg `a` runs along (0, 0, 0) -> (0, 0, -a)
 *   - Leg `b` runs along (0, 0, 0) -> (b, 0, 0)
 *   - Hypotenuse `c` connects (0, 0, -a) -> (b, 0, 0)
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError } from '../../components/BaseComponent.js';

export class RightTriangle3D extends BaseComponent {
  static componentType = 'right_triangle_3d';

  static validateProps(props, config) {
    super.validateProps(props, config);
    const a = props.a ?? 3;
    const b = props.b ?? 4;
    if (!Number.isFinite(a) || a <= 0) {
      throw new ComponentConfigError(
        `RightTriangle3D '${config?.id}' requires positive finite props.a (got ${a}).`,
        config?.id,
        RightTriangle3D.componentType
      );
    }
    if (!Number.isFinite(b) || b <= 0) {
      throw new ComponentConfigError(
        `RightTriangle3D '${config?.id}' requires positive finite props.b (got ${b}).`,
        config?.id,
        RightTriangle3D.componentType
      );
    }
  }

  constructor(config, context = {}) {
    super(config, context);
    this.a = this.props.a ?? 3;
    this.b = this.props.b ?? 4;
    this.c = Math.hypot(this.a, this.b);
    this.hypAngle = -Math.atan2(this.a, this.b);

    this.state.rightAngleOpacity = Number.isFinite(this.props.initialRightAngleOpacity)
      ? this.props.initialRightAngleOpacity
      : 0;
    this.state.hypotenuseGlow = 0;
  }

  getGeometryMetrics() {
    return {
      a: this.a,
      b: this.b,
      c: this.c,
      hypAngle: this.hypAngle,
      vertices: [
        [0, 0, 0],
        [0, 0, -this.a],
        [this.b, 0, 0]
      ]
    };
  }

  _edgeColorKeys() {
    const colors = this.props.edgeColors || {};
    return {
      a: colors.a || 'blue',
      b: colors.b || 'green',
      c: colors.c || 'orange',
      rightAngle: colors.rightAngle || 'gold'
    };
  }

  _createEdgeBar(length, colorHex) {
    const edgeH = this.props.edgeHeight ?? 0.26;
    const edgeW = this.props.edgeWidth ?? 0.11;
    const geo = new THREE.BoxGeometry(length, edgeH, edgeW);
    const mat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(colorHex),
      emissive: new THREE.Color(colorHex),
      emissiveIntensity: 0.55,
      roughness: 0.22,
      metalness: 0.45,
      transparent: true,
      opacity: 1.0
    });
    const mesh = new THREE.Mesh(geo, mat);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    return { mesh, mat };
  }

  create(context = this.context) {
    super.create(context);
    const theme = context.themeManager;
    const keys = this._edgeColorKeys();
    const resolve = (k, fb) => (theme ? theme.resolveColor(k, fb) : fb);

    const edgeH = this.props.edgeHeight ?? 0.26;
    const group = new THREE.Group();
    group.name = `component:${this.id}`;

    // 1. Extruded beveled interior triangle slab
    const triShape = new THREE.Shape();
    triShape.moveTo(0, 0);
    triShape.lineTo(this.b, 0);
    triShape.lineTo(0, this.a);
    triShape.closePath();

    const triGeo = new THREE.ExtrudeGeometry(triShape, {
      depth: this.props.slabDepth ?? 0.14,
      bevelEnabled: true,
      bevelThickness: 0.02,
      bevelSize: 0.02,
      bevelSegments: 3
    });
    triGeo.rotateX(-Math.PI / 2);

    this.triFillMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color(this.props.fillColor || '#0F1F3D'),
      emissive: new THREE.Color(this.props.fillEmissive || '#0B1A36'),
      emissiveIntensity: 0.5,
      roughness: 0.22,
      metalness: 0.35,
      transparent: true,
      opacity: 0.0
    });
    this.triFillMesh = new THREE.Mesh(triGeo, this.triFillMat);
    this.triFillMesh.position.y = 0.02;
    this.triFillMesh.castShadow = true;
    this.triFillMesh.receiveShadow = true;
    group.add(this.triFillMesh);

    // 2. Three color-coded edge bars pivoted at vertices
    this.edgeAPivot = new THREE.Group();
    this.edgeAPivot.position.set(0, edgeH / 2 + 0.01, 0);
    this.edgeA = this._createEdgeBar(this.a, resolve(keys.a, '#38BDF8'));
    this.edgeA.mesh.rotation.y = Math.PI / 2;
    this.edgeA.mesh.position.set(0, 0, -this.a / 2);
    this.edgeAPivot.add(this.edgeA.mesh);
    group.add(this.edgeAPivot);

    this.edgeBPivot = new THREE.Group();
    this.edgeBPivot.position.set(0, edgeH / 2 + 0.01, 0);
    this.edgeB = this._createEdgeBar(this.b, resolve(keys.b, '#34D399'));
    this.edgeB.mesh.position.set(this.b / 2, 0, 0);
    this.edgeBPivot.add(this.edgeB.mesh);
    group.add(this.edgeBPivot);

    this.edgeCPivot = new THREE.Group();
    this.edgeCPivot.position.set(0, edgeH / 2 + 0.01, -this.a);
    this.edgeCPivot.rotation.y = this.hypAngle;
    this.edgeC = this._createEdgeBar(this.c, resolve(keys.c, '#FB923C'));
    this.edgeC.mesh.position.set(this.c / 2, 0, 0);
    this.edgeCPivot.add(this.edgeC.mesh);
    group.add(this.edgeCPivot);

    // 3. Metallic vertex pins (shared geometry owned by this component)
    this.vertexMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color('#E2E8F0'),
      emissive: new THREE.Color('#94A3B8'),
      emissiveIntensity: 0.4,
      roughness: 0.2,
      metalness: 0.7,
      transparent: true,
      opacity: 0.0
    });
    const vertexGeo = new THREE.CylinderGeometry(0.09, 0.09, edgeH + 0.03, 24);
    this.vertexMeshes = [
      [0, 0],
      [0, -this.a],
      [this.b, 0]
    ].map(([vx, vz]) => {
      const m = new THREE.Mesh(vertexGeo, this.vertexMat);
      m.position.set(vx, edgeH / 2 + 0.01, vz);
      m.castShadow = true;
      group.add(m);
      return m;
    });

    // 4. Right-angle (90°) corner marker
    const raSize = Math.min(0.52, Math.min(this.a, this.b) * 0.22);
    const goldHex = resolve(keys.rightAngle, '#FDE047');
    this.rightAngleGroup = new THREE.Group();
    this.rightAngleGroup.position.set(0, 0.18, 0);
    this.raMat = new THREE.MeshStandardMaterial({
      color: new THREE.Color(goldHex),
      emissive: new THREE.Color(goldHex),
      emissiveIntensity: 0.85,
      roughness: 0.2,
      metalness: 0.3,
      transparent: true,
      opacity: 0.0
    });
    const raBar1 = new THREE.Mesh(new THREE.BoxGeometry(raSize, 0.05, 0.055), this.raMat);
    raBar1.position.set(raSize / 2, 0, -raSize);
    const raBar2 = new THREE.Mesh(new THREE.BoxGeometry(0.055, 0.05, raSize), this.raMat);
    raBar2.position.set(raSize, 0, -raSize / 2);

    this.raFillMat = new THREE.MeshBasicMaterial({
      color: new THREE.Color(goldHex),
      transparent: true,
      opacity: 0.0,
      side: THREE.DoubleSide
    });
    const raFill = new THREE.Mesh(new THREE.PlaneGeometry(raSize, raSize), this.raFillMat);
    raFill.rotation.x = -Math.PI / 2;
    raFill.position.set(raSize / 2, -0.01, -raSize / 2);
    this.rightAngleGroup.add(raBar1, raBar2, raFill);
    group.add(this.rightAngleGroup);

    this.object3D = group;
    this.update(context);
    return this;
  }

  applyTheme(theme, themeManager) {
    const keys = this._edgeColorKeys();
    const isLight = theme?.mode === 'light';
    if (this.edgeA) {
      const col = themeManager.resolveColor(keys.a);
      this.edgeA.mat.color.set(col);
      this.edgeA.mat.emissive.set(col);
    }
    if (this.edgeB) {
      const col = themeManager.resolveColor(keys.b);
      this.edgeB.mat.color.set(col);
      this.edgeB.mat.emissive.set(col);
    }
    if (this.edgeC) {
      const col = themeManager.resolveColor(keys.c);
      this.edgeC.mat.color.set(col);
      this.edgeC.mat.emissive.set(col);
    }
    if (this.raMat && this.raFillMat) {
      const gold = themeManager.resolveColor(keys.rightAngle);
      this.raMat.color.set(gold);
      this.raMat.emissive.set(gold);
      this.raFillMat.color.set(gold);
    }
    if (this.triFillMat) {
      this.triFillMat.color.set(this.props.fillColor || (isLight ? '#CBD5E1' : '#0F1F3D'));
      this.triFillMat.emissive.set(this.props.fillEmissive || (isLight ? '#94A3B8' : '#0B1A36'));
    }
  }

  update() {
    this.applyTransformToObject3D();
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const draw = Math.max(0, Math.min(1, this.state.drawProgress));
    const clamp01 = (v) => Math.max(0, Math.min(1, v));

    // Sequential staggered edge reveal over drawProgress [0..1]
    const pA = clamp01(draw / 0.375);
    const pB = clamp01((draw - 0.1875) / 0.375);
    const pC = clamp01((draw - 0.375) / 0.40625);
    const pVert = clamp01((draw - 0.4375) / 0.25);
    const pFill = clamp01((draw - 0.5625) / 0.4375);

    if (this.edgeAPivot) {
      const s = Math.max(0.001, pA);
      this.edgeAPivot.scale.set(1, s, s);
      this.edgeAPivot.visible = pA > 0.001 && o > 0.001;
      this.edgeA.mat.opacity = o * pA;
    }
    if (this.edgeBPivot) {
      const s = Math.max(0.001, pB);
      this.edgeBPivot.scale.set(s, s, 1);
      this.edgeBPivot.visible = pB > 0.001 && o > 0.001;
      this.edgeB.mat.opacity = o * pB;
    }
    if (this.edgeCPivot) {
      const s = Math.max(0.001, pC);
      this.edgeCPivot.scale.set(s, s, 1);
      this.edgeCPivot.visible = pC > 0.001 && o > 0.001;
      this.edgeC.mat.opacity = o * pC;
      this.edgeC.mat.emissiveIntensity = 0.55 + this.state.hypotenuseGlow * 0.95 + this.state.emissiveBoost * 0.6;
    }
    if (this.vertexMat) {
      this.vertexMat.opacity = o * pVert;
      this.vertexMeshes.forEach((m) => {
        m.visible = o * pVert > 0.001;
      });
    }
    if (this.triFillMat && this.triFillMesh) {
      const fillO = 0.88 * o * pFill;
      this.triFillMat.opacity = fillO;
      this.triFillMesh.visible = fillO > 0.001;
    }
    if (this.rightAngleGroup && this.raMat && this.raFillMat) {
      const raO = clamp01(this.state.rightAngleOpacity) * o;
      this.raMat.opacity = raO;
      this.raFillMat.opacity = 0.25 * raO;
      this.rightAngleGroup.visible = raO > 0.001;
    }
  }
}
