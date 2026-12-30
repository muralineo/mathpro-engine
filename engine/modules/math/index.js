/**
 * Mathpro Mathematics Module — Reusable parametric geometric proof components.
 */

import { RightTriangle3D } from './RightTriangle3D.js';
import { GridSquare3D } from './GridSquare3D.js';
import { UnitBlockTransfer3D, computePythagoreanUnitSlots } from './UnitBlockTransfer3D.js';

export const MATH_COMPONENTS = [RightTriangle3D, GridSquare3D, UnitBlockTransfer3D];

export function registerMathComponents(registry, animationManager = null) {
  for (const ComponentClass of MATH_COMPONENTS) {
    registry.register(ComponentClass.componentType, ComponentClass, { override: true });
  }

  if (animationManager) {
    const num = (v, fb) => (Number.isFinite(v) ? v : fb);

    animationManager.register(
      'extrude_outward',
      (tl, comp, spec, at) => {
        tl.fromTo(
          comp.state,
          { extrudeProgress: num(spec.params?.from, 0), opacity: 1 },
          {
            extrudeProgress: num(spec.params?.to, 1),
            opacity: 1,
            duration: num(spec.duration, 1.8),
            ease: spec.ease || 'power3.inOut',
            immediateRender: false
          },
          at
        );
      },
      { override: true }
    );

    animationManager.register(
      'spawn_blocks',
      (tl, comp, spec, at) => {
        tl.fromTo(
          comp.state,
          { spawnProgress: num(spec.params?.from, 0) },
          {
            spawnProgress: num(spec.params?.to, 1),
            duration: num(spec.duration, 1.6),
            ease: spec.ease || 'none',
            immediateRender: false
          },
          at
        );
      },
      { override: true }
    );

    animationManager.register(
      'transfer_green',
      (tl, comp, spec, at) => {
        tl.fromTo(
          comp.state,
          { transferGreen: num(spec.params?.from, 0) },
          {
            transferGreen: num(spec.params?.to, 1),
            duration: num(spec.duration, 3.4),
            ease: spec.ease || 'none',
            immediateRender: false
          },
          at
        );
      },
      { override: true }
    );

    animationManager.register(
      'transfer_blue',
      (tl, comp, spec, at) => {
        tl.fromTo(
          comp.state,
          { transferBlue: num(spec.params?.from, 0) },
          {
            transferBlue: num(spec.params?.to, 1),
            duration: num(spec.duration, 3.1),
            ease: spec.ease || 'none',
            immediateRender: false
          },
          at
        );
      },
      { override: true }
    );

    animationManager.register(
      'dissolve_blocks',
      (tl, comp, spec, at) => {
        tl.to(
          comp.state,
          {
            dissolveProgress: num(spec.params?.to, 1),
            duration: num(spec.duration, 1.4),
            ease: spec.ease || 'power2.inOut',
            immediateRender: false
          },
          at
        );
      },
      { override: true }
    );
  }

  return registry;
}

export {
  RightTriangle3D,
  GridSquare3D,
  UnitBlockTransfer3D,
  computePythagoreanUnitSlots
};
