/**
 * UnitBlockTransfer3D — Parametric integer unit-cube rearrangement proof component.
 *
 * Scope restriction (important):
 *   The discrete unit-cube tiling proof applies ONLY to positive integer
 *   Pythagorean triples (a, b, c ∈ Z⁺ with a² + b² = c²), such as (3, 4, 5),
 *   (5, 12, 13), or (6, 8, 10). Arbitrary non-integer right triangles are
 *   explicitly rejected with ComponentConfigError.
 *
 * Uses the exact coordinate lattice of the hypotenuse square:
 *   slot(i, j) = {
 *     x: (i + 0.5) * (b / c) + (j + 0.5) * (a / c),
 *     z: -a + (i + 0.5) * (a / c) - (j + 0.5) * (b / c)
 *   }
 * Green blocks (b²) fill the inner b×b sub-square (0..b-1, 0..b-1) and blue
 * blocks (a²) fill the remaining c² - b² = a² L-border slots with zero overlap.
 */

import * as THREE from 'three';
import { BaseComponent, ComponentConfigError } from '../../components/BaseComponent.js';

export function computePythagoreanUnitSlots(a, b, c) {
  if (
    !Number.isInteger(a) ||
    !Number.isInteger(b) ||
    !Number.isInteger(c) ||
    a <= 0 ||
    b <= 0 ||
    c <= 0 ||
    a * a + b * b !== c * c
  ) {
    throw new ComponentConfigError(
      `UnitBlockTransfer3D requires a positive integer Pythagorean triple (a² + b² = c²), got (${a}, ${b}, ${c}).`,
      null,
      'unit_block_transfer_3d'
    );
  }

  const hypAngle = -Math.atan2(a, b);
  const cosH = b / c;
  const sinH = a / c;

  const slotInHypSquare = (i, j) => ({
    i,
    j,
    x: (i + 0.5) * cosH + (j + 0.5) * sinH,
    z: -a + (i + 0.5) * sinH - (j + 0.5) * cosH
  });

  // Green blocks: b × b square attached to leg b -> fills (0..b-1, 0..b-1) in Square C
  const greenBlocks = [];
  for (let gz = 0; gz < b; gz += 1) {
    for (let gx = 0; gx < b; gx += 1) {
      const target = slotInHypSquare(gx, gz);
      greenBlocks.push({
        group: 'green',
        sx: gx + 0.5,
        sz: gz + 0.5,
        tx: target.x,
        tz: target.z,
        i: target.i,
        j: target.j,
        arcH: 1.8 + ((gx + gz) % 3) * 0.35
      });
    }
  }

  // Remaining c² - b² = a² L-border slots ordered cleanly around the outer rim
  const blueTargets = [];
  for (let col = c - 1; col >= b; col -= 1) {
    for (let row = 0; row < c; row += 1) {
      blueTargets.push([col, row]);
    }
  }
  for (let row = c - 1; row >= b; row -= 1) {
    for (let col = b - 1; col >= 0; col -= 1) {
      blueTargets.push([col, row]);
    }
  }

  const blueBlocks = [];
  let bIdx = 0;
  for (let bz = 0; bz < a; bz += 1) {
    for (let bx = 0; bx < a; bx += 1) {
      const [ti, tj] = blueTargets[bIdx];
      bIdx += 1;
      const target = slotInHypSquare(ti, tj);
      blueBlocks.push({
        group: 'blue',
        sx: -a + bx + 0.5,
        sz: -a + bz + 0.5,
        tx: target.x,
        tz: target.z,
        i: target.i,
        j: target.j,
        arcH: 2.3 + ((bx + bz) % 3) * 0.35
      });
    }
  }

  return { a, b, c, hypAngle, greenBlocks, blueBlocks };
}

function easeInOutQuad(t) {
  return t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;
}

function easeOutBack(t) {
  const c1 = 1.4;
  const c3 = c1 + 1;
  return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
}

export class UnitBlockTransfer3D extends BaseComponent {
  static componentType = 'unit_block_transfer_3d';

  static validateProps(props, config) {
    super.validateProps(props, config);
    const a = props.a ?? 3;
    const b = props.b ?? 4;
    const c = props.c ?? Math.round(Math.hypot(a, b));
    computePythagoreanUnitSlots(a, b, c);
  }

  constructor(config, context = {}) {
    super(config, context);
    this.a = this.props.a ?? 3;
    this.b = this.props.b ?? 4;
    this.c = this.props.c ?? Math.round(Math.hypot(this.a, this.b));
    this.layout = computePythagoreanUnitSlots(this.a, this.b, this.c);
    this.cubeSize = this.props.cubeSize ?? 0.88;
    this.cubeHeight = this.props.cubeHeight ?? 0.34;

    this.state.spawnProgress = Number.isFinite(this.props.initialSpawnProgress)
      ? this.props.initialSpawnProgress
      : 0;
    this.state.transferGreen = Number.isFinite(this.props.initialTransferGreen)
      ? this.props.initialTransferGreen
      : 0;
    this.state.transferBlue = Number.isFinite(this.props.initialTransferBlue)
      ? this.props.initialTransferBlue
      : 0;
    this.state.dissolveProgress = Number.isFinite(this.props.initialDissolveProgress)
      ? this.props.initialDissolveProgress
      : 0;
  }

  _buildRoundedBlockGeometry() {
    const cs = this.cubeSize / 2 - 0.05;
    const r = 0.05;
    const shape = new THREE.Shape();
    shape.moveTo(-cs, -cs - r);
    shape.lineTo(cs, -cs - r);
    shape.quadraticCurveTo(cs + r, -cs - r, cs + r, -cs);
    shape.lineTo(cs + r, cs);
    shape.quadraticCurveTo(cs + r, cs + r, cs, cs + r);
    shape.lineTo(-cs, cs + r);
    shape.quadraticCurveTo(-cs - r, cs + r, -cs - r, cs);
    shape.lineTo(-cs - r, -cs);
    shape.quadraticCurveTo(-cs - r, -cs - r, -cs, -cs - r);

    const geo = new THREE.ExtrudeGeometry(shape, {
      depth: Math.max(0.05, this.cubeHeight - 0.06),
      bevelEnabled: true,
      bevelThickness: 0.03,
      bevelSize: 0.03,
      bevelSegments: 2
    });
    geo.rotateX(-Math.PI / 2);
    geo.translate(0, 0.03, 0);
    return geo;
  }

  create(context = this.context) {
    super.create(context);
    const theme = context.themeManager;
    const greenColor = theme ? theme.resolveColor(this.props.greenColor || 'green') : '#10B981';
    const blueColor = theme ? theme.resolveColor(this.props.blueColor || 'blue') : '#0EA5E9';

    const group = new THREE.Group();
    group.name = `component:${this.id}`;

    const unitGeo = this._buildRoundedBlockGeometry();
    this.greenMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color(greenColor),
      emissive: new THREE.Color(greenColor),
      emissiveIntensity: 0.35,
      roughness: 0.18,
      metalness: 0.28,
      clearcoat: 0.8,
      clearcoatRoughness: 0.12,
      transparent: true,
      opacity: 1.0
    });
    this.blueMat = new THREE.MeshPhysicalMaterial({
      color: new THREE.Color(blueColor),
      emissive: new THREE.Color(blueColor),
      emissiveIntensity: 0.4,
      roughness: 0.18,
      metalness: 0.28,
      clearcoat: 0.8,
      clearcoatRoughness: 0.12,
      transparent: true,
      opacity: 1.0
    });

    this.greenBlocks = this.layout.greenBlocks.map((spec) => {
      const mesh = new THREE.Mesh(unitGeo, this.greenMat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      group.add(mesh);
      return { ...spec, mesh };
    });

    this.blueBlocks = this.layout.blueBlocks.map((spec) => {
      const mesh = new THREE.Mesh(unitGeo, this.blueMat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      group.add(mesh);
      return { ...spec, mesh };
    });

    this.object3D = group;
    this.update(context);
    return this;
  }

  applyTheme(_theme, themeManager) {
    if (this.greenMat) {
      const g = themeManager.resolveColor(this.props.greenColor || 'green');
      this.greenMat.color.set(g);
      this.greenMat.emissive.set(g);
    }
    if (this.blueMat) {
      const b = themeManager.resolveColor(this.props.blueColor || 'blue');
      this.blueMat.color.set(b);
      this.blueMat.emissive.set(b);
    }
  }

  _blockLandingRatio(idx, count, transferProgress) {
    const flightSpan = count > 1 ? 0.44 : 1;
    const flightStagger = count > 1 ? (1 - flightSpan) / (count - 1) : 0;
    const flStart = idx * flightStagger;
    return Math.max(0, Math.min(1, (transferProgress - flStart) / flightSpan));
  }

  /**
   * Returns transfer-completion counts for green, blue, and total blocks.
   *
   * API Contract:
   *   Counts reflect whether each block has completed its transfer from source
   *   to target slot based on `(spawnProgress, transferGreen, transferBlue)`.
   *   Counts intentionally remain at their completed totals even after
   *   `dissolveProgress` fades or hides the meshes in a later recap scene, so
   *   subsequent visual dissolution does not retroactively erase proof progress.
   */
  getLandedCounts() {
    const spawn = Math.max(0, Math.min(1, this.state.spawnProgress));
    const tGreen = Math.max(0, Math.min(1, this.state.transferGreen));
    const tBlue = Math.max(0, Math.min(1, this.state.transferBlue));

    let green = 0;
    let blue = 0;
    if (spawn > 0.001) {
      const gCount = this.layout.greenBlocks.length;
      for (let i = 0; i < gCount; i += 1) {
        if (this._blockLandingRatio(i, gCount, tGreen) >= 1 - 1e-6) green += 1;
      }
      const bCount = this.layout.blueBlocks.length;
      for (let i = 0; i < bCount; i += 1) {
        if (this._blockLandingRatio(i, bCount, tBlue) >= 1 - 1e-6) blue += 1;
      }
    }
    return {
      green,
      blue,
      total: green + blue,
      greenTotal: this.b * this.b,
      blueTotal: this.a * this.a,
      totalExpected: this.c * this.c
    };
  }

  _updateGroup(blocks, spawnProgress, transferProgress, spawnOffset, alpha) {
    const baseY = 0.06;
    const count = blocks.length;
    const spawnSpan = 0.38;
    const spawnStagger = count > 1 ? (1 - spawnOffset - spawnSpan) / (count - 1) : 0;

    for (let idx = 0; idx < count; idx += 1) {
      const b = blocks[idx];
      const spStart = spawnOffset + idx * spawnStagger;
      const spRaw = Math.max(0, Math.min(1, (spawnProgress - spStart) / spawnSpan));
      const scaleVal = spRaw <= 0.001 ? 0.001 : Math.max(0.001, easeOutBack(spRaw));

      const flRaw = this._blockLandingRatio(idx, count, transferProgress);
      const p = easeInOutQuad(flRaw);

      b.mesh.visible = this.state.visible && spRaw > 0.001 && alpha > 0.001;
      b.mesh.scale.set(scaleVal, scaleVal, scaleVal);
      b.mesh.position.x = b.sx + (b.tx - b.sx) * p;
      b.mesh.position.z = b.sz + (b.tz - b.sz) * p;
      b.mesh.position.y = baseY + Math.sin(p * Math.PI) * b.arcH;
      b.mesh.rotation.y = this.layout.hypAngle * p;
    }
  }

  update() {
    this.applyTransformToObject3D();
    const o = Math.max(0, Math.min(1, this.state.opacity));
    const dissolve = Math.max(0, Math.min(1, this.state.dissolveProgress));
    const alpha = o * (1 - dissolve);

    if (this.greenMat) this.greenMat.opacity = alpha;
    if (this.blueMat) this.blueMat.opacity = alpha;

    const spawn = Math.max(0, Math.min(1, this.state.spawnProgress));
    const tGreen = Math.max(0, Math.min(1, this.state.transferGreen));
    const tBlue = Math.max(0, Math.min(1, this.state.transferBlue));

    if (this.blueBlocks) {
      this._updateGroup(this.blueBlocks, spawn, tBlue, 0.0, alpha);
    }
    if (this.greenBlocks) {
      this._updateGroup(this.greenBlocks, spawn, tGreen, 0.16, alpha);
    }
  }
}
