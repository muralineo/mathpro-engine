/**
 * Mathpro Animation Engine V1 — Public ES Module Entry Point.
 */

export { MathproEngine } from './core/MathproEngine.js';
export { ConfigurationManager, ConfigurationError, isSafeRelativePath } from './core/ConfigurationManager.js';
export { ThemeManager, BUILT_IN_THEMES } from './core/ThemeManager.js';
export { CameraManager } from './core/CameraManager.js';
export { AssetManager } from './core/AssetManager.js';
export { ComponentRegistry } from './core/ComponentRegistry.js';
export { AnimationManager } from './core/AnimationManager.js';
export { TimelineManager } from './core/TimelineManager.js';
export { SceneManager } from './core/SceneManager.js';

export {
  BaseComponent,
  ComponentConfigError,
  disposeObject3D,
  BUILT_IN_COMPONENTS,
  registerBuiltInComponents,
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
} from './components/index.js';
