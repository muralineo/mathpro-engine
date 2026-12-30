/**
 * Foundational Mathpro Animation Engine visual components registry export.
 */

import { BaseComponent, ComponentConfigError, disposeObject3D } from './BaseComponent.js';
import { AnimatedTitle } from './AnimatedTitle.js';
import { TypographyOverlay } from './TypographyOverlay.js';
import { EquationRenderer } from './EquationRenderer.js';
import { GeometricShape } from './GeometricShape.js';
import { GraphChart } from './GraphChart.js';
import { Diagram } from './Diagram.js';
import { Object3D } from './Object3D.js';
import { ArrowAnnotation } from './ArrowAnnotation.js';
import { Label3D } from './Label3D.js';
import { ProgressIndicator } from './ProgressIndicator.js';

export const BUILT_IN_COMPONENTS = [
  AnimatedTitle,
  TypographyOverlay,
  EquationRenderer,
  GeometricShape,
  GraphChart,
  Diagram,
  Object3D,
  ArrowAnnotation,
  Label3D,
  ProgressIndicator
];

export function registerBuiltInComponents(registry) {
  for (const ComponentClass of BUILT_IN_COMPONENTS) {
    registry.register(ComponentClass.componentType, ComponentClass, { override: true });
  }
  return registry;
}

export {
  BaseComponent,
  ComponentConfigError,
  disposeObject3D,
  AnimatedTitle,
  TypographyOverlay,
  EquationRenderer,
  GeometricShape,
  GraphChart,
  Diagram,
  Object3D,
  ArrowAnnotation,
  Label3D,
  ProgressIndicator
};
