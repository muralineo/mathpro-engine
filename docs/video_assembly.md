# Stage 4.2 Video Assembly and Output Validation

Stage 4.2 converts validated Stage 4.1 frame sequences (`output/<lesson_id>/frames/`) into final constant-frame-rate MP4 videos using FFmpeg, and verifies every output with FFprobe before promoting it atomically.

> Stage 4.2 covers silent video assembly and FFprobe validation. Stage 4.3.1 adds narration audio integration and deterministic timing. **Stage 4.3.2 adds optional background music (BGM) and sound effects (SFX)** with deterministic 3-bus mixing. Subtitles, audio ducking, loudness normalization, TTS, and ASR belong to later stages.

## Prerequisites: FFmpeg and FFprobe

Both `ffmpeg` and `ffprobe` are required for real video assembly (unit tests use mocks and do **not** require FFmpeg):

- **Recommended:** Install FFmpeg and add its `bin/` directory to your system `PATH`.
- **Alternative:** Set environment variables `MATHPRO_FFMPEG_BINARY` and `MATHPRO_FFPROBE_BINARY`, or pass `--ffmpeg-binary` / `--ffprobe-binary` on the CLI.

Verify availability:

```bash
ffmpeg -version
ffprobe -version
```

## Architecture

```text
pipeline/
  assemble.py                    # Standalone CLI (python -m pipeline.assemble)
  video/
    __init__.py
    models.py                    # VideoEncodingSettings, VideoProbeMetadata, VideoValidationResult, VideoManifest
    ffprobe.py                   # Binary resolution, FFprobe metadata probing, strict MP4 validation
    assembler.py                 # Source verification, FFmpeg execution, atomic MP4 promotion & manifest
```

Output directory structure:

```text
output/
  <lesson_id>/
    frames/                      # Stage 4.1 validated frames (read-only input)
    logs/
      ffmpeg.log                 # Full FFmpeg command, exit code, stdout, stderr
      video.log                  # Stage 4.2 assembly and validation summary
    render_manifest.json         # Stage 4.1 frame render manifest (never modified by Stage 4.2)
    video_manifest.json          # Stage 4.2 atomic video manifest
    <lesson_id>.mp4              # Final validated MP4 (promoted atomically)
```

## Supported Encoding Options

Defaults are read from the lesson configuration's `video` section when present, with these fallbacks:

| Option | CLI Flag | Default | Supported Values |
| --- | --- | --- | --- |
| Codec | `--codec` | `libx264` | `libx264`, `libx265` |
| Pixel format | `--pixel-format` | `yuv420p` | `yuv420p`, `yuv422p`, `yuv444p`, `yuv420p10le` |
| Quality (CRF) | `--crf` | `18` | integer `0..51` |
| Preset | `--preset` | `medium` | `ultrafast`, `superfast`, `veryfast`, `faster`, `fast`, `medium`, `slow`, `slower`, `veryslow` |

`yuv420p` requires even frame width and height. All assembled videos use constant frame rate (`-vsync cfr -r <fps>`) and fast-start web playback (`-movflags +faststart`). When no narration clips are assigned (or `--silent` is passed), `-an` is used (silent Stage 4.2 mode).

## Stage 4.3.1 Narration Integration

When `audio.narration` contains assigned audio clips (`file` is non-null):

- **Config fields:** Reads `id`, `sceneId`, `file`, `start`, optional `declaredDuration`, optional `maxDuration`, and optional `text`. Never invents defaults for omitted duration constraints.
- **Audio validation:** Enforces lesson-directory path containment via `resolve_lesson_path()`, verifies existence and nonzero size, probes actual audio duration via FFprobe, and rejects corrupt files, invalid `start` times, `actual_duration > maxDuration`, or clips extending past the scheduled video duration. Clips are **never** silently shifted, sped up, or time-stretched.
- **Encoding settings:** Reads `video.audioCodec` (`aac`), `video.audioSampleRate` (`48000` or `44100`), and `video.audioBitrate` (`192k`) from lesson config. Output audio is standardized to **2-channel stereo** (`-ac 2`).
- **Deterministic timing & mixing (`concurrency_headroom_scaling`):** Each clip is resampled to the target sample rate/layout, delayed by exact integer samples (`adelay=<start_samples>S:all=1`), padded and trimmed to `total_samples`, preserving intentional silence gaps without shifting clips or using `atempo`/time-stretching. Let `N` be the number of assigned clips and `M` be the maximum number of clips active simultaneously at any timestamp:
  - **Single clip (`N = 1`):** Direct path with no `amix` — exact unity gain (`1.0x`, `0.0 dB`).
  - **Multiple clips (`N >= 2`):** Uses `amix=inputs=N:duration=first:dropout_transition=0` (default `1/N` normalization, compatible with FFmpeg 4.3+ through FFmpeg 7+) followed by static compensation gain `G = N / M` (effective per-clip gain `1 / M`):
    - **Sequential non-overlapping clips (`M = 1`):** `G = N` (`volume=N`) preserves full unity gain (`1.0x`, `0.0 dB`) per clip.
    - **Overlapping clips (`M >= 2`):** `G = N / M` (omitted when `M = N`, i.e., `G = 1.0`). Because `M` simultaneous full-scale inputs sum to at most `M × (1/M) × 1.0 = 1.0`, this prevents digital clipping deterministically without dynamic ducking, AGC, or loudness normalization.
  - **Trade-off:** When a lesson contains overlapping narration (`M >= 2`), static `1 / M` headroom applies uniformly across the track (e.g., `-6.02 dB` when `M = 2`), attenuating non-overlapping portions as well to keep gain constant and deterministic.
- **Extended FFprobe validation:** Preserves all 8 Stage 4.2 video checks and adds 5 audio checks: `audio_stream_present`, `audio_codec`, `audio_sample_rate`, `audio_channels`, and `audio_duration`.
- **CLI flags:** Pass `--silent` to force silent Stage 4.2 assembly/validation, or `--require-narration` to fail if no narration clips are assigned or any clip has `file: null` (mutually exclusive, exit code `2`).
- **Manifest:** `video_manifest.json` includes a `narration` section (`enabled`, `mode`, `audio_settings`, `clips`, `unassigned_clip_ids`, `overlaps`, `mixing` with `policy`/`input_count`/`max_concurrent_clips`/`amix_compensation_gain`/`effective_per_clip_gain`, and `total_samples`) alongside `last_attempt` and `current_output`.

## Stage 4.3.2 Background Music (BGM) and Sound Effects (SFX)

Optional `audio.bgm` and `audio.sfx` entries are supported in `lesson.config.json` without breaking existing lessons (`bgm: null`, `bgm: { ... }` single object, or `bgm: [ ... ]` array):

```json
"audio": {
  "bgm": [
    {
      "id": "background-music",
      "file": "assets/audio/background.mp3",
      "start": 0,
      "end": 55,
      "volume": 0.15,
      "loop": true,
      "fadeIn": 2.0,
      "fadeOut": 3.0
    }
  ],
  "sfx": [
    {
      "id": "scene-transition",
      "sceneId": "scene-2",
      "file": "assets/audio/transition.wav",
      "start": 12.0,
      "volume": 0.5,
      "fadeIn": 0,
      "fadeOut": 0.2
    }
  ]
}
```

- **Volume controls:** Each BGM track or SFX clip accepts either linear `volume` (`0.0..1.0`) or `volumeDb` (`<= 0.0`, default `-20 dB` for BGM and `-6 dB` for SFX), never both.
- **Timeline, looping & trimming:** `start` must satisfy `0 <= start < video_duration`; optional `end` must satisfy `start < end <= video_duration`. When `loop: true` and the BGM source is shorter than its active window, `-stream_loop -1` loops the track and trims it precisely to `active_samples`. SFX clips are trimmed to their active window (`end` or video end) without looping.
- **Fades:** `fadeIn` and `fadeOut` are non-negative seconds applied via `afade` (`ss`/`ns` in samples), validated so `fadeIn + fadeOut <= active_duration`.
- **Path & asset safety:** Reuses `resolve_lesson_path()` (rejecting traversal/absolute paths), enforces unique IDs per bus, probes actual duration via FFprobe, and fails deterministically on missing or corrupt files (never silently omitted).
- **3-bus hierarchical mixing & clipping mitigation:**
  - **Narration bus:** Reuses Stage 4.3.1 `concurrency_headroom_scaling` verbatim — no silent attenuation when BGM or SFX are added.
  - **BGM & SFX buses:** Apply independent volume, fades, trimming, and concurrency-bounded headroom scaling (`volume=K/M`) when multiple tracks/effects overlap on the same bus.
  - **Master bus:** When a single bus is active (`direct_single_bus`), it routes directly to `[aout]` (narration-only is bit-for-bit identical to Stage 4.3.1). When 2+ buses are active (`unity_bus_sum_with_peak_limiter`), buses sum at unity `1.0x` followed by a transparent lookahead peak limiter (`alimiter=limit=0.95:attack=5:release=50:level=false`) compatible with FFmpeg 4.3+ through FFmpeg 7+.
  - **Trade-off:** Below `0.95` (`-0.45 dBFS`), all buses remain untouched at their configured gains; only simultaneous multi-bus peaks above `0.95` are smoothly limited to prevent digital clipping.
- **CLI & manifest:** `--silent` skips narration, BGM, and SFX (true silent Stage 4.2 mode). `video_manifest.json` adds `bgm`, `sfx`, and `audio_mix` sections alongside `narration`, `last_attempt`, and `current_output`.
- **Known limitations:** Automatic BGM ducking, loudness normalization, and subtitles are handled in later stages (Stage 4.3.3 adds ducking, two-pass loudness normalization, and EBU R128 quality measurement; subtitles remain pending).

## Stage 4.3.3 Audio Ducking, Loudness Normalization, and Quality Measurement

Stage 4.3.3 adds optional automatic BGM ducking (`audio.ducking`), two-pass EBU R128 loudness normalization (`audio.normalization`), and post-encode audio quality measurement (`pipeline/video/audio_quality.py`) while leaving existing Stage 4.2 / 4.3.1 / 4.3.2 behavior unchanged when those sections are omitted or disabled.

```json
"audio": {
  "ducking": {
    "enabled": true,
    "duckingDb": -12.0,
    "attack": 0.2,
    "release": 0.8
  },
  "normalization": {
    "enabled": true,
    "targetLufs": -16.0,
    "truePeak": -1.5,
    "lra": 11.0
  }
}
```

- **Deterministic BGM ducking (`deterministic_envelope_volume_automation`):**
  - **Why envelope automation instead of `sidechaincompress`:** Sidechain compressors depend on real-time RMS/peak detector state and frame-boundary lookahead, which can vary across signal levels and FFmpeg versions. Generating a causal piecewise-linear `volume='<expr>':eval=frame` envelope directly from merged narration timeline intervals is 100% deterministic, seek-independent, compatible with FFmpeg 4.3+ through FFmpeg 7+, and keeps the narration bus completely outside the BGM control path.
  - **Bounds & defaults:** `duckingDb` in `[-60, 0]` (default `-12.0` dB), `attack` in `[0, 5.0]` (default `0.2` s), `release` in `[0, 10.0]` (default `0.8` s).
  - **Overlaps & gaps:** Overlapping or touching narration clips are merged into a single continuous window so BGM is never double-ducked. Multiple windows combine with a balanced binary `min(...)` tree, keeping transitions continuous across gaps shorter than `release`.
  - **Bus isolation:** Ducking applies solely to the BGM sub-bus (all BGM tracks together, preserving each track's volume and fades). Narration and SFX buses are never modified.
- **Two-pass EBU R128 loudness normalization (`two_pass_loudnorm`):**
  - **Bounds & defaults:** `targetLufs` in `[-70, -5]` (default `-16.0` LUFS), `truePeak` in `[-9, 0]` (default `-1.5` dBTP), `lra` in `[1, 20]` (default `11.0` LU).
  - **Pass 1 (measure):** Audio-only FFmpeg run (`-loglevel info -f null -`) with the exact same narration/BGM/SFX inputs and ducking graph measures `input_i`, `input_tp`, `input_lra`, `input_thresh`, and `target_offset`. Non-finite inputs (e.g., `-inf` on completely silent mixes), missing `loudnorm` filter support, or malformed JSON fail deterministically and preserve any existing valid MP4.
  - **Pass 2 (normalize + mux):** Replays the identical filter graph with `linear=true` and Pass 1 measurements, then explicitly resamples back from `loudnorm`'s internal 192 kHz processing rate (`aresample=<sr>,aformat=sample_fmts=fltp:sample_rates=<sr>:channel_layouts=stereo,atrim=start_sample=0:end_sample=<total_samples>,asetpts=PTS-STARTPTS`) before AAC encoding and muxing with the original video timeline. Both Pass 1 and Pass 2 also pin `aformat=sample_fmts=fltp:sample_rates=<sr>:channel_layouts=stereo` **immediately before** `loudnorm` so FFmpeg 4.3 cannot propagate `loudnorm`'s 192 kHz rate upstream into `atrim=end_sample=...`.
  - **No silent fallback:** If normalization is enabled and either pass or post-encode validation fails, the temporary MP4 is removed, any prior valid MP4 is preserved byte-for-byte, and `video_manifest.json` records `status: "failed"`.
- **EBU R128 loudness, true-peak & clipping measurement (`audio_quality`):**
  - Measures the **encoded AAC output inside the MP4** using `ebur128=peak=true+sample` together with decoded `f32le` PCM clipping detection (`|x| >= 1.0`).
  - Reports `integrated_loudness` (LUFS), `loudness_range` (LU), `true_peak` (dBTP), `sample_peak` (dBFS), `clipped_samples`, `duration`, `sample_rate`, and `channel_layout` (`null` when unavailable), explicitly distinguishing **target**, **measured output**, and **validation status**.
  - **AAC inter-sample true-peak overshoot:** Lossy AAC encoding can introduce small inter-sample peak overshoots above `loudnorm`'s pre-encode ceiling. Validation enforces `true_peak <= min(0.0, target_true_peak + 1.0)` dBTP and `clipped_samples == 0`, emitting an explicit warning whenever `target_true_peak < true_peak <= ceiling`.
- **Manifest additions:** `video_manifest.json` adds `audio_ducking`, `audio_normalization`, and `audio_quality` sections alongside `narration`, `bgm`, `sfx`, `audio_mix`, `last_attempt`, and `current_output`. Candidate quality/normalization data is stored under `last_attempt` (`candidate_audio_quality`, `candidate_audio_normalization`) and `current_output.audio_quality` is populated **only** when the candidate is promoted—never from a rejected candidate.
- **FFmpeg compatibility & limitations:** Verified with FFmpeg 4.3-era (`git-2020-07-21-b5f1e05`) using `volume ... eval=frame`, `loudnorm`, `ebur128=peak=true+sample`, `aresample`, and `alimiter`. Very short test clips (< 3 s) can exhibit wider EBU R128 gating variance (`±1.5 LU` validation tolerance). Subtitles, TTS, and ASR remain outside Stage 4.3.3.

## CLI Usage

```bash
# Assemble an existing validated Stage 4.1 render directory
python -m pipeline.assemble output/pythagorean-theorem-3d

# Assemble with explicit output path and encoding overrides
python -m pipeline.assemble output/pythagorean-theorem-3d/render_manifest.json \
  --output output/pythagorean-theorem-3d/custom.mp4 --crf 20 --preset slow

# Validate an existing MP4 without re-encoding
python -m pipeline.assemble output/pythagorean-theorem-3d --validate-only

# Stage 4.1 + Stage 4.2 combined via pipeline.render (default behavior of pipeline.render is unchanged)
python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json --assemble
python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json --assemble-only
python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json --validate-video
```

Exit codes: `0` on success/valid, `1` on assembly/FFmpeg/FFprobe/validation failure, `2` on invalid CLI arguments or missing/invalid source frame manifest or config.

## Validation Behavior

Before invoking FFmpeg, Stage 4.2 verifies `render_manifest.json` (`status == "succeeded"`, `validation.valid == true`, `rendered_frame_count == total_expected_frames`, empty `failed_frame_indices`) and re-runs Stage 4.1's `validate_rendered_frames()` against disk.

After FFmpeg writes to a sibling temporary `.mp4`, FFprobe validates:

1. `file_exists_and_nonzero`: file exists and has nonzero byte size.
2. `container_format`: `mp4` is present in `format.format_name`.
3. `codec`: `codec_name` matches expected (`libx264` -> `h264`, `libx265` -> `hevc`).
4. `resolution`: exact `width × height` match.
5. `pixel_format`: exact `pix_fmt` match.
6. `frame_rate`: rejects missing/zero rates, checks `avg_frame_rate` and `r_frame_rate` match `expected_fps` (±0.01) and do not diverge (>0.05, catching VFR).
7. `duration`: checks duration against both `frame_count / fps` and `expected_duration` (±`max(0.05, 1/fps)`).
8. `frame_count`: compares `nb_frames` (falling back to `nb_read_packets` via `-count_packets`). If both are unavailable, emits an explicit `FRAME_COUNT_UNAVAILABLE` warning and requires `round(duration * fps) == expected_frame_count`.

Only when validation passes is the temporary MP4 promoted to the final path via `os.replace()`. If FFmpeg or validation fails, the temporary file is removed and any existing valid MP4 is preserved untouched.

## Video Manifest Format

`video_manifest.json` is written atomically and explicitly separates the **latest assembly attempt** from the **MP4 currently on disk**:

- **`last_attempt`**: `status`, `assembly_status`, `validation_status`, `promoted`, `error`, `started_at`, `finished_at`, `elapsed_seconds`, `ffmpeg_command`, `candidate_probe` (FFprobe metadata of the temporary candidate if probed), and `candidate_validation`.
- **`current_output`**: `exists`, `path`, `filename`, `file_size_bytes`, `origin` (`"promoted_by_last_attempt"`, `"preserved_from_previous_attempt"`, or `"none"`), `promoted_by_last_attempt`, `preserved_from_previous_attempt`, `verified`, `probe` (actual FFprobe metadata of the MP4 on disk — **never** a rejected candidate's metadata), and `probe_error` (when `exists=true` but probing the preserved file failed or FFprobe was unavailable).
- **Backward-compatible top-level fields**: `lesson_id`, `source_frame_manifest`, `config_path`, `output_filename`, `output_path`, expected settings (`expected_fps`, `resolution`, `expected_frame_count`, `expected_duration`, `codec`, `pixel_format`, `crf`, `preset`), attempt summary (`status`, `assembly_status`, `validation_status`, `promoted`, `preserved_existing_output`, `validation`, `error`), and `file_size_bytes` / `actual_*` / `probe` (strictly reflecting `current_output`).

## Troubleshooting

- **`ffmpeg executable not found` / `ffprobe executable not found`:** Add FFmpeg's `bin/` directory to `PATH`, set `MATHPRO_FFMPEG_BINARY` / `MATHPRO_FFPROBE_BINARY`, or pass `--ffmpeg-binary` / `--ffprobe-binary`.
- **`Source frame render has status 'failed'` or disk integrity failure:** Re-run Stage 4.1 (`python -m pipeline.render <config>`) to regenerate a valid frame sequence before assembling.
- **`Pixel format 'yuv420p' requires even dimensions`:** Use even width/height or choose a different pixel format.
- **`FFprobe validation failed`:** Check `logs/video.log` and `logs/ffmpeg.log` for exact check mismatches; any prior valid MP4 remains intact.
