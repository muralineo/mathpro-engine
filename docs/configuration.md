# Declarative Lesson Configuration Guide — Mathpro Animation Engine V1

Every Mathpro video is driven by a `lesson.config.json` file validated against `schemas/lesson.schema.json` before any rendering or audio mixing starts.

---

## 1. Quick Start: Running the Validator

From the `mathpro-engine/` directory:

```bash
python3 -m pipeline.validate lessons/pythagorean_theorem/lesson.config.json
```

Useful flags:
- `--json` — Outputs a machine-readable JSON validation report.
- `--require-audio` — Treats unassigned (`"file": null`) narration clips as hard errors instead of warnings (recommended before final narrated renders).
- `--strict-warnings` — Exits with code `2` if any warnings (such as scene gaps or silence warnings) are present.

---

## 2. Top-Level Structure

| Field | Required | Description |
| :--- | :---: | :--- |
| `schemaVersion` | Yes | Must be `"1.0"`. |
| `id` | Yes | Lowercase slug (`^[a-z0-9][a-z0-9_-]{1,63}$`). |
| `title` | Yes | Lesson title (1–200 chars). |
| `description` | No | Summary of the educational topic. |
| `subject` | Yes | `"mathematics"`, `"science"`, `"ai"`, or `"general"`. |
| `sceneEntry` | No | Relative path to an optional JS scene module (e.g. `"scene.js"`). |
| `theme` | No | Visual preset (`"mathpro-default"`, `"pythagorean-classic"`, `"custom"`), `palette`, `fontFamily`. |
| `video` | Yes | Resolution (`width`, `height`), `fps` (default `30`), `duration` (seconds), codec/CRF/audio specs. |
| `assets` | No | Static assets (`image`, `svg`, `font`, `texture`, `model`, `data`) checked before render. |
| `scenes` | Yes | Ordered list of scene blocks (`id`, `start`, `duration`, `role`, `camera`, `components`, `animations`, `transition`). |
| `audio` | No | `narration[]`, `bgm`, `sfx[]`, `normalization`, and `silenceDetection`. |
| `subtitles` | No | Subtitle source (`"none"`, `"external_srt"`, `"external_vtt"`, or `"explicit_cues"`). |
| `preview` | No | List of `{ time, label }` keyframes for contact-sheet previews. |

---

## 3. Scenes & Deterministic Timing Rules

Every scene has an explicit `start` (seconds) and `duration` (seconds). Storytelling roles (`hook`, `introduction`, `concept_explanation`, `visual_demonstration`, `practical_example`, `knowledge_check`, `recap`, `outro`, `custom`) are optional and never force fixed scene lengths.

The validator enforces:
- **Unique scene IDs** (`DUPLICATE_SCENE_ID`).
- **Unique component IDs per scene** (`DUPLICATE_COMPONENT_ID`). Component IDs may be reused across different scenes, but duplicates within the same scene fail with the offending JSON path.
- **Valid animation targets** (`UNKNOWN_ANIMATION_TARGET`). Every animation `target` must match a component `id` declared in the same scene.
- **Path security** (`PATH_TRAVERSAL`). All file references (`sceneEntry`, `assets[].path`, `audio.narration[].file`, `audio.bgm.file`, `audio.sfx[].file`, and `subtitles.file`) must be relative paths resolving inside the lesson directory. Absolute paths, `..` traversal outside the lesson directory, and sibling-prefix escapes are rejected as hard errors.
- **No overlapping scenes** (`SCENE_OVERLAP`).
- **Bounds checking** (`SCENE_EXCEEDS_VIDEO_DURATION`, `CAMERA_KEYFRAME_OUT_OF_BOUNDS`, `ANIMATION_OUT_OF_BOUNDS`, `PREVIEW_KEYFRAME_OUT_OF_BOUNDS`).
- **Gaps** between scenes or trailing time at the end of the video are surfaced as warnings (`SCENE_GAP`, `TIMELINE_LEADING_GAP`, `VIDEO_TRAILING_GAP`).
- **Deterministic frame schedule:** `total_frames = round(duration * fps)` and `timestamp(frame) = frame / fps`.

---

## 4. Narration Timing & Silence Detection

Mathpro **never automatically speeds up narration** to fit a scene.

Each entry in `audio.narration` specifies:
```json
{
  "id": "narr_scene1",
  "sceneId": "scene1_intro",
  "file": "audio/scene1_intro.wav",
  "start": 0.5,
  "maxDuration": 6.2,
  "text": "Spoken script for reference"
}
```

- When `file` is provided, the validator checks that it exists and is non-empty (`MISSING_AUDIO_ASSET`), then measures its real duration (`wave` / `ffprobe`).
- When `file` is `null` (pre-production / silent render), `declaredDuration` is validated against scene bounds and overlaps, and a `NARRATION_FILE_UNASSIGNED` warning is emitted (or error with `--require-audio`).
- **Overflow & insufficient scene duration:** If a clip exceeds its scene window (`NARRATION_OVERFLOW`), exceeds the scene's total duration (`INSUFFICIENT_SCENE_DURATION`), or exceeds `maxDuration` (`NARRATION_EXCEEDS_MAX_DURATION`), validation fails with an exact overflow measurement and recommends extending the scene or revising the script.
- **Overlap detection:** Any two narration clips whose `[start, end]` windows overlap fail validation (`NARRATION_OVERLAP`).
- **Configurable silence warnings:** Controlled by `audio.silenceDetection`:
  ```json
  "silenceDetection": {
    "enabled": true,
    "thresholdDb": -42.0,
    "minSilenceSeconds": 2.0,
    "maxAllowedPauseSeconds": 3.5
  }
  ```
  Internal pauses longer than `maxAllowedPauseSeconds` produce a **warning** (`UNEXPECTED_SILENCE`), never a hard error, so intentional pedagogical pauses are preserved.

---

## 5. Subtitles Architecture

Subtitles never assume that a plain narration transcript provides accurate timing. Three timed modes are supported:
1. **`"external_srt"`** — Point `subtitles.file` to an `.srt` file; syntax, ordering, overlaps, and bounds are validated.
2. **`"external_vtt"`** — Point `subtitles.file` to a WebVTT (`.vtt`) file with a `WEBVTT` header; syntax and timings are validated.
3. **`"explicit_cues"`** — Supply `subtitles.cues` with explicit `{ "start", "end", "text" }` entries.

---

## 6. Creating a New Lesson Configuration

1. Create a folder under `lessons/<your_lesson_slug>/`.
2. Copy `lessons/pythagorean_theorem/lesson.config.json` as a starting template.
3. Update `id`, `title`, `subject`, `video` settings, and `scenes` to match your storytelling flow.
4. Place audio files in `lessons/<your_lesson_slug>/audio/` and reference them with relative paths (e.g. `"audio/scene1.wav"`).
5. Run `python3 -m pipeline.validate lessons/<your_lesson_slug>/lesson.config.json` and resolve any reported errors before rendering.
