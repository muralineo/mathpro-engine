/**
 * ConfigurationManager — Runtime normalization, validation, and loading
 * for declarative Mathpro lesson configurations (schemaVersion "1.0").
 */

export class ConfigurationError extends Error {
  constructor(message, errors = []) {
    super(message);
    this.name = 'ConfigurationError';
    this.errors = errors;
  }
}

const VALID_SUBJECTS = new Set(['mathematics', 'science', 'ai', 'general']);
const VALID_TRANSITIONS = new Set(['none', 'fade', 'wipe', 'camera_bridge']);
const SLUG_RE = /^[a-z0-9][a-z0-9_-]{1,63}$/;
const SCENE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;

export function isSafeRelativePath(value) {
  if (typeof value !== 'string' || value.trim().length === 0) return false;
  const trimmed = value.trim();
  if (trimmed.startsWith('/') || trimmed.startsWith('\\')) return false;
  if (/^[a-zA-Z]:[\\/]/.test(trimmed)) return false;
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed)) return false;
  const segments = trimmed.split(/[\\/]+/);
  let depth = 0;
  for (const seg of segments) {
    if (!seg || seg === '.') continue;
    if (seg === '..') {
      depth -= 1;
      if (depth < 0) return false;
    } else {
      depth += 1;
    }
  }
  return true;
}

export class ConfigurationManager {
  constructor() {
    this.config = null;
  }

  normalize(rawConfig) {
    if (!rawConfig || typeof rawConfig !== 'object' || Array.isArray(rawConfig)) {
      throw new ConfigurationError('Lesson configuration must be a JSON object.', [
        { code: 'INVALID_ROOT_TYPE', path: '', message: 'Expected object root.' }
      ]);
    }

    const cloned = JSON.parse(JSON.stringify(rawConfig));
    const video = cloned.video || {};

    return {
      schemaVersion: cloned.schemaVersion,
      id: cloned.id,
      title: cloned.title,
      description: cloned.description || '',
      subject: cloned.subject,
      sceneEntry: cloned.sceneEntry ?? null,
      theme: {
        preset: cloned.theme?.preset || 'mathpro-default',
        palette: cloned.theme?.palette ? { ...cloned.theme.palette } : {},
        fontFamily: cloned.theme?.fontFamily || null
      },
      video: {
        width: video.width ?? 1920,
        height: video.height ?? 1080,
        fps: video.fps ?? 30,
        duration: video.duration,
        codec: video.codec || 'libx264',
        pixelFormat: video.pixelFormat || 'yuv420p',
        crf: video.crf ?? 18,
        preset: video.preset || 'medium',
        audioCodec: video.audioCodec || 'aac',
        audioSampleRate: video.audioSampleRate ?? 48000,
        audioBitrate: video.audioBitrate || '192k'
      },
      assets: Array.isArray(cloned.assets) ? cloned.assets : [],
      scenes: Array.isArray(cloned.scenes)
        ? cloned.scenes.map((scene) => ({
            ...scene,
            camera: scene.camera ? { ...scene.camera } : null,
            components: Array.isArray(scene.components) ? scene.components : [],
            animations: Array.isArray(scene.animations) ? scene.animations : [],
            transition: scene.transition
              ? { type: scene.transition.type || 'none', duration: scene.transition.duration ?? 0 }
              : { type: 'none', duration: 0 }
          }))
        : [],
      audio: cloned.audio || { narration: [], bgm: null, sfx: [] },
      subtitles: cloned.subtitles || { mode: 'none' },
      preview: cloned.preview || { keyframes: [] }
    };
  }

  validate(config) {
    const errors = [];
    const addError = (code, path, message) => errors.push({ code, path, message });

    if (!config || typeof config !== 'object' || Array.isArray(config)) {
      addError('INVALID_ROOT_TYPE', '', 'Lesson configuration root must be an object.');
      return { valid: false, errors };
    }

    if (config.schemaVersion !== '1.0') {
      addError('INVALID_SCHEMA_VERSION', 'schemaVersion', `Unsupported schemaVersion '${config.schemaVersion}'. Expected '1.0'.`);
    }

    if (typeof config.id !== 'string' || !SLUG_RE.test(config.id)) {
      addError('INVALID_LESSON_ID', 'id', `Invalid lesson id '${config.id}'. Must match ${SLUG_RE}.`);
    }

    if (typeof config.title !== 'string' || config.title.trim().length === 0) {
      addError('INVALID_TITLE', 'title', 'Lesson title must be a non-empty string.');
    }

    if (!VALID_SUBJECTS.has(config.subject)) {
      addError('INVALID_SUBJECT', 'subject', `Invalid subject '${config.subject}'.`);
    }

    if (config.sceneEntry != null && !isSafeRelativePath(config.sceneEntry)) {
      addError('PATH_TRAVERSAL', 'sceneEntry', `sceneEntry '${config.sceneEntry}' must be a safe relative path.`);
    }

    const video = config.video;
    if (!video || typeof video !== 'object') {
      addError('MISSING_VIDEO', 'video', 'Missing required video configuration.');
    } else {
      if (!Number.isFinite(video.width) || video.width < 320 || video.width > 7680) {
        addError('INVALID_VIDEO_WIDTH', 'video.width', `Invalid video.width '${video.width}'.`);
      }
      if (!Number.isFinite(video.height) || video.height < 180 || video.height > 4320) {
        addError('INVALID_VIDEO_HEIGHT', 'video.height', `Invalid video.height '${video.height}'.`);
      }
      if (!Number.isFinite(video.fps) || video.fps < 1 || video.fps > 120) {
        addError('INVALID_VIDEO_FPS', 'video.fps', `Invalid video.fps '${video.fps}'.`);
      }
      if (!Number.isFinite(video.duration) || video.duration <= 0) {
        addError('INVALID_VIDEO_DURATION', 'video.duration', `video.duration must be > 0 (got '${video.duration}').`);
      }
    }

    const assetIds = new Set();
    if (Array.isArray(config.assets)) {
      config.assets.forEach((asset, idx) => {
        if (!asset || typeof asset.id !== 'string' || !asset.id) {
          addError('INVALID_ASSET_ID', `assets[${idx}].id`, 'Asset id must be a non-empty string.');
        } else if (assetIds.has(asset.id)) {
          addError('DUPLICATE_ASSET_ID', `assets[${idx}].id`, `Duplicate asset id '${asset.id}'.`);
        } else {
          assetIds.add(asset.id);
        }
        if (!isSafeRelativePath(asset?.path)) {
          addError('PATH_TRAVERSAL', `assets[${idx}].path`, `Asset path '${asset?.path}' must stay within the lesson directory.`);
        }
      });
    }

    if (!Array.isArray(config.scenes) || config.scenes.length === 0) {
      addError('MISSING_SCENES', 'scenes', 'Configuration must include at least one scene.');
      return { valid: false, errors };
    }

    const seenSceneIds = new Set();
    const ranges = [];

    config.scenes.forEach((scene, sIdx) => {
      const base = `scenes[${sIdx}]`;
      if (!scene || typeof scene.id !== 'string' || !SCENE_ID_RE.test(scene.id)) {
        addError('INVALID_SCENE_ID', `${base}.id`, `Invalid scene id '${scene?.id}'.`);
      } else if (seenSceneIds.has(scene.id)) {
        addError('DUPLICATE_SCENE_ID', `${base}.id`, `Duplicate scene id '${scene.id}'.`);
      } else {
        seenSceneIds.add(scene.id);
      }

      if (!Number.isFinite(scene?.start) || scene.start < 0) {
        addError('INVALID_SCENE_START', `${base}.start`, `Scene start must be >= 0 (got '${scene?.start}').`);
      }
      if (!Number.isFinite(scene?.duration) || scene.duration <= 0) {
        addError('INVALID_SCENE_DURATION', `${base}.duration`, `Scene duration must be > 0 (got '${scene?.duration}').`);
      }

      if (Number.isFinite(scene?.start) && Number.isFinite(scene?.duration)) {
        const end = scene.start + scene.duration;
        if (Number.isFinite(video?.duration) && end > video.duration + 1e-6) {
          addError('SCENE_EXCEEDS_VIDEO_DURATION', base, `Scene '${scene.id}' ends at ${end}s, exceeding video.duration (${video.duration}s).`);
        }
        ranges.push({ id: scene.id, sIdx, start: scene.start, end });
      }

      if (scene?.transition && !VALID_TRANSITIONS.has(scene.transition.type || 'none')) {
        addError('INVALID_TRANSITION_TYPE', `${base}.transition.type`, `Invalid transition type '${scene.transition.type}'.`);
      }

      if (Array.isArray(scene?.camera?.keyframes)) {
        scene.camera.keyframes.forEach((kf, kIdx) => {
          const kPath = `${base}.camera.keyframes[${kIdx}]`;
          if (!Number.isFinite(kf?.at) || kf.at < 0) {
            addError('INVALID_CAMERA_KEYFRAME_TIME', `${kPath}.at`, `Camera keyframe 'at' must be >= 0.`);
          } else if (Number.isFinite(scene?.duration) && kf.at > scene.duration + 1e-6) {
            addError('CAMERA_KEYFRAME_OUT_OF_BOUNDS', kPath, `Camera keyframe ${kIdx} starts at ${kf.at}s, past scene duration (${scene.duration}s).`);
          }
          if (kf?.duration !== undefined && (!Number.isFinite(kf.duration) || kf.duration < 0)) {
            addError('INVALID_CAMERA_KEYFRAME_DURATION', `${kPath}.duration`, `Camera keyframe duration must be >= 0.`);
          }
        });
      }

      const componentIds = new Set();
      (scene?.components || []).forEach((comp, cIdx) => {
        const cPath = `${base}.components[${cIdx}]`;
        if (!comp || typeof comp.id !== 'string' || !comp.id) {
          addError('INVALID_COMPONENT_ID', `${cPath}.id`, 'Component id must be a non-empty string.');
        } else if (componentIds.has(comp.id)) {
          addError('DUPLICATE_COMPONENT_ID', `${cPath}.id`, `Duplicate component id '${comp.id}' in scene '${scene.id}'.`);
        } else {
          componentIds.add(comp.id);
        }
        if (!comp || typeof comp.type !== 'string' || !comp.type) {
          addError('INVALID_COMPONENT_TYPE', `${cPath}.type`, 'Component type must be a non-empty string.');
        }
        if (comp?.assetRef && !assetIds.has(comp.assetRef)) {
          addError('UNKNOWN_ASSET_REF', `${cPath}.assetRef`, `Component '${comp.id}' references unknown assetRef '${comp.assetRef}'.`);
        }
      });

      (scene?.animations || []).forEach((anim, aIdx) => {
        const aPath = `${base}.animations[${aIdx}]`;
        if (!anim || typeof anim.target !== 'string' || !componentIds.has(anim.target)) {
          addError('UNKNOWN_ANIMATION_TARGET', `${aPath}.target`, `Animation target '${anim?.target}' does not match any component in scene '${scene.id}'.`);
        }
        if (!anim || typeof anim.type !== 'string' || !anim.type) {
          addError('INVALID_ANIMATION_TYPE', `${aPath}.type`, 'Animation type must be a non-empty string.');
        }
        if (!Number.isFinite(anim?.at) || anim.at < 0) {
          addError('INVALID_ANIMATION_TIME', `${aPath}.at`, `Animation 'at' must be >= 0.`);
        } else if (Number.isFinite(scene?.duration) && anim.at > scene.duration + 1e-6) {
          addError('ANIMATION_OUT_OF_BOUNDS', aPath, `Animation '${anim.target}' starts at ${anim.at}s, past scene duration (${scene.duration}s).`);
        }
        if (anim?.duration !== undefined && (!Number.isFinite(anim.duration) || anim.duration < 0)) {
          addError('INVALID_ANIMATION_DURATION', `${aPath}.duration`, `Animation 'duration' must be >= 0.`);
        }
      });
    });

    // Stage 1.1 parity: audio & subtitle path-traversal checks
    if (config.audio && typeof config.audio === 'object') {
      (config.audio.narration || []).forEach((clip, idx) => {
        if (clip?.file != null && !isSafeRelativePath(clip.file)) {
          addError('PATH_TRAVERSAL', `audio.narration[${idx}].file`, `Narration file '${clip.file}' must stay within the lesson directory.`);
        }
      });
      if (config.audio.bgm?.file != null && !isSafeRelativePath(config.audio.bgm.file)) {
        addError('PATH_TRAVERSAL', 'audio.bgm.file', `BGM file '${config.audio.bgm.file}' must stay within the lesson directory.`);
      }
      (config.audio.sfx || []).forEach((sfx, idx) => {
        if (sfx?.file != null && !isSafeRelativePath(sfx.file)) {
          addError('PATH_TRAVERSAL', `audio.sfx[${idx}].file`, `SFX file '${sfx.file}' must stay within the lesson directory.`);
        }
      });
    }
    if (config.subtitles?.file != null && !isSafeRelativePath(config.subtitles.file)) {
      addError('PATH_TRAVERSAL', 'subtitles.file', `Subtitle file '${config.subtitles.file}' must stay within the lesson directory.`);
    }

    ranges.sort((a, b) => a.start - b.start || a.sIdx - b.sIdx);
    for (let i = 1; i < ranges.length; i += 1) {
      if (ranges[i].start < ranges[i - 1].end - 1e-6) {
        addError(
          'SCENE_OVERLAP',
          `scenes[${ranges[i].sIdx}].start`,
          `Scene '${ranges[i].id}' (${ranges[i].start}s) overlaps scene '${ranges[i - 1].id}' (ends ${ranges[i - 1].end}s).`
        );
      }
    }

    return { valid: errors.length === 0, errors };
  }

  load(rawConfig) {
    const normalized = this.normalize(rawConfig);
    const result = this.validate(normalized);
    if (!result.valid) {
      const summary = result.errors.map((e) => `[${e.code}] ${e.path}: ${e.message}`).join('; ');
      throw new ConfigurationError(`Invalid lesson configuration: ${summary}`, result.errors);
    }
    this.config = normalized;
    return normalized;
  }

  async loadFromUrl(url) {
    const response = await fetch(url);
    if (!response.ok) {
      throw new ConfigurationError(`Failed to fetch lesson config from '${url}' (HTTP ${response.status}).`);
    }
    const raw = await response.json();
    return this.load(raw);
  }

  getConfig() {
    return this.config;
  }
}
