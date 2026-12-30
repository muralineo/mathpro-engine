"""Timeline, asset, narration, and subtitle validators for Mathpro Animation Engine V1.

Design rules:
- Deterministic time-based timeline calculations (frame index -> exact timestamp).
- Never accelerate narration to fit a scene; report overflows with actionable guidance.
- Silence detection is warning-only and configurable so intentional pauses are respected.
- Subtitles support external SRT, external VTT, or explicit start/end cues.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from pydub import AudioSegment
    from pydub.silence import detect_silence

    HAS_PYDUB = True
except ImportError:  # pragma: no cover - optional fallback
    HAS_PYDUB = False


@dataclass
class ValidationIssue:
    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    path: str = ""
    recommendation: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        if payload["recommendation"] is None:
            del payload["recommendation"]
        if not payload["details"]:
            del payload["details"]
        return payload


@dataclass
class ValidationReport:
    config_path: str
    lesson_id: Optional[str] = None
    issues: List[ValidationIssue] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)

    def add(
        self,
        severity: str,
        code: str,
        message: str,
        path: str = "",
        recommendation: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.issues.append(
            ValidationIssue(
                severity=severity,
                code=code,
                message=message,
                path=path,
                recommendation=recommendation,
                details=details or {},
            )
        )

    @property
    def errors(self) -> List[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> List[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "config_path": self.config_path,
            "lesson_id": self.lesson_id,
            "valid": self.is_valid,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "summary": self.summary,
            "issues": [i.to_dict() for i in self.issues],
        }


def compute_file_sha256(path: Path) -> str:
    """Compute the lowercase hexadecimal SHA-256 digest of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_baseline_manifest(
    manifest_path: Path,
    baseline_dir: Optional[Path] = None,
) -> List[str]:
    """Verify baseline files and their SHA-256 digests against a JSON manifest.

    Returns a list of error strings; an empty list indicates the baseline is intact.
    """
    errors: List[str] = []
    if not manifest_path.is_file():
        return [f"Baseline manifest not found: {manifest_path}"]

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"Failed to read baseline manifest '{manifest_path}': {exc}"]

    if not isinstance(manifest, dict):
        return [f"Baseline manifest root must be a JSON object: {manifest_path}"]

    if manifest.get("algorithm") != "sha256":
        return [f"Unsupported manifest algorithm '{manifest.get('algorithm')}' (expected 'sha256')."]

    expected_files = manifest.get("files")
    if not isinstance(expected_files, dict) or not expected_files:
        return ["Baseline manifest 'files' must be a non-empty object mapping filenames to SHA-256 digests."]

    if baseline_dir is None:
        rel_dir = manifest.get("baselineDir")
        if not isinstance(rel_dir, str) or not rel_dir:
            return ["Baseline manifest is missing 'baselineDir'."]
        baseline_dir = manifest_path.parent.parent / rel_dir

    if not baseline_dir.is_dir():
        return [f"Baseline directory not found: {baseline_dir}"]

    actual_names = {p.name for p in baseline_dir.iterdir() if p.is_file()}
    expected_names = set(expected_files.keys())

    missing = sorted(expected_names - actual_names)
    unexpected = sorted(actual_names - expected_names)
    for name in missing:
        errors.append(f"Missing baseline file: {name}")
    for name in unexpected:
        errors.append(f"Unexpected baseline file: {name}")

    for name, expected_hash in sorted(expected_files.items()):
        file_path = baseline_dir / name
        if not file_path.is_file():
            continue
        actual_hash = compute_file_sha256(file_path)
        if actual_hash != str(expected_hash).lower():
            errors.append(
                f"SHA-256 mismatch for baseline file '{name}': expected {expected_hash}, got {actual_hash}"
            )

    return errors


def resolve_lesson_path(rel_path: str, lesson_dir: Path) -> Tuple[Optional[Path], Optional[str]]:
    """Resolve a lesson-relative path and ensure it stays within lesson_dir."""
    lesson_root = lesson_dir.resolve()
    raw_path = Path(rel_path)
    if raw_path.is_absolute() or bool(raw_path.anchor):
        return (
            None,
            f"Path '{rel_path}' must be relative to the lesson directory ('{lesson_root}').",
        )
    resolved = (lesson_root / raw_path).resolve()
    try:
        resolved.relative_to(lesson_root)
    except ValueError:
        return (
            None,
            f"Path '{rel_path}' resolves outside the lesson directory ('{resolved}' is not within '{lesson_root}').",
        )
    return resolved, None


def compute_frame_schedule(duration: float, fps: int) -> Dict[str, Any]:
    """Deterministically compute total frames and frame timing parameters."""
    if duration <= 0:
        raise ValueError("duration must be positive")
    if fps <= 0:
        raise ValueError("fps must be positive")
    total_frames = int(round(duration * fps))
    frame_interval = 1.0 / float(fps)
    return {
        "duration": float(duration),
        "fps": int(fps),
        "total_frames": total_frames,
        "frame_interval": frame_interval,
        "last_frame_time": (total_frames - 1) * frame_interval if total_frames > 0 else 0.0,
    }


def frame_index_to_time(frame_index: int, fps: int) -> float:
    """Deterministic mapping from integer frame index to timestamp in seconds."""
    if frame_index < 0:
        raise ValueError("frame_index must be >= 0")
    if fps <= 0:
        raise ValueError("fps must be > 0")
    return frame_index / float(fps)


def probe_audio_duration(audio_path: Path) -> Optional[float]:
    """Measure real audio duration in seconds without modifying the file."""
    suffix = audio_path.suffix.lower()
    if suffix == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wf:
                frames = wf.getnframes()
                rate = wf.getframerate()
                if rate > 0:
                    return frames / float(rate)
        except (wave.Error, EOFError, OSError):
            pass

    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            data = json.loads(result.stdout)
            dur = data.get("format", {}).get("duration")
            if dur is not None:
                return float(dur)
    except (OSError, ValueError, json.JSONDecodeError):
        pass

    return None


def detect_audio_silences(
    audio_path: Path,
    threshold_db: float = -42.0,
    min_silence_seconds: float = 2.0,
) -> Tuple[List[Tuple[float, float]], Optional[float]]:
    """Return list of (start_s, end_s) silent spans and total duration using pydub."""
    if not HAS_PYDUB:
        return [], None
    try:
        fmt = audio_path.suffix.lstrip(".").lower() or None
        with open(audio_path, "rb") as fh:
            segment = AudioSegment.from_file(fh, format=fmt)
    except Exception:
        return [], None

    total_sec = len(segment) / 1000.0
    min_len_ms = max(1, int(round(min_silence_seconds * 1000)))
    spans_ms = detect_silence(
        segment, min_silence_len=min_len_ms, silence_thresh=threshold_db
    )
    spans_sec = [(start / 1000.0, end / 1000.0) for start, end in spans_ms]
    return spans_sec, total_sec


def validate_timeline(config: Dict[str, Any], report: ValidationReport) -> None:
    """Validate scene start times, durations, overlaps, gaps, and cue bounds."""
    video = config.get("video", {})
    video_duration = float(video.get("duration", 0))
    fps = int(video.get("fps", 30))
    scenes = config.get("scenes", [])

    if video_duration > 0 and fps > 0:
        report.summary["frames"] = compute_frame_schedule(video_duration, fps)

    seen_ids = set()
    ordered_scenes: List[Tuple[int, Dict[str, Any], float, float]] = []

    for idx, scene in enumerate(scenes):
        sid = scene.get("id", f"<index:{idx}>")
        base_path = f"scenes[{idx}]"

        if sid in seen_ids:
            report.add(
                "error",
                "DUPLICATE_SCENE_ID",
                f"Duplicate scene id '{sid}'. Scene identifiers must be unique.",
                path=f"{base_path}.id",
            )
        seen_ids.add(sid)

        start = float(scene.get("start", 0))
        duration = float(scene.get("duration", 0))
        end = start + duration

        if start < 0:
            report.add(
                "error",
                "INVALID_SCENE_START",
                f"Scene '{sid}' has negative start time ({start:.3f}s).",
                path=f"{base_path}.start",
            )
        if duration <= 0:
            report.add(
                "error",
                "INVALID_SCENE_DURATION",
                f"Scene '{sid}' must have a positive duration (got {duration:.3f}s).",
                path=f"{base_path}.duration",
            )
        if end > video_duration + 1e-6:
            report.add(
                "error",
                "SCENE_EXCEEDS_VIDEO_DURATION",
                f"Scene '{sid}' ends at {end:.2f}s, exceeding video.duration ({video_duration:.2f}s).",
                path=base_path,
                recommendation=f"Increase video.duration to at least {end:.2f}s or reduce scene '{sid}' duration.",
                details={"scene_end": end, "video_duration": video_duration},
            )

        # Validate camera keyframes relative to scene duration
        cam = scene.get("camera") or {}
        for k_idx, kf in enumerate(cam.get("keyframes", [])):
            kf_at = float(kf.get("at", 0))
            kf_dur = float(kf.get("duration", 0))
            if kf_at > duration + 1e-6:
                report.add(
                    "error",
                    "CAMERA_KEYFRAME_OUT_OF_BOUNDS",
                    f"Camera keyframe {k_idx} in scene '{sid}' starts at {kf_at:.2f}s, past scene duration ({duration:.2f}s).",
                    path=f"{base_path}.camera.keyframes[{k_idx}]",
                )
            elif kf_at + kf_dur > duration + 1e-6:
                report.add(
                    "warning",
                    "CAMERA_KEYFRAME_OVERRUN",
                    f"Camera keyframe {k_idx} in scene '{sid}' finishes at {kf_at + kf_dur:.2f}s, past scene duration ({duration:.2f}s).",
                    path=f"{base_path}.camera.keyframes[{k_idx}]",
                )

        # Validate component ID uniqueness within this scene
        component_ids = set()
        for c_idx, comp in enumerate(scene.get("components", [])):
            cid = comp.get("id")
            if cid in component_ids:
                report.add(
                    "error",
                    "DUPLICATE_COMPONENT_ID",
                    f"Duplicate component id '{cid}' in scene '{sid}'. Component identifiers must be unique within each scene.",
                    path=f"{base_path}.components[{c_idx}].id",
                    recommendation=f"Rename component '{cid}' at '{base_path}.components[{c_idx}].id' to a unique id within scene '{sid}'.",
                    details={"scene_id": sid, "component_id": cid},
                )
            elif cid is not None:
                component_ids.add(cid)

        # Validate animation targets and cues relative to scene duration
        for a_idx, anim in enumerate(scene.get("animations", [])):
            target = anim.get("target")
            if target not in component_ids:
                report.add(
                    "error",
                    "UNKNOWN_ANIMATION_TARGET",
                    f"Animation target '{target}' in scene '{sid}' does not reference any component id in that scene.",
                    path=f"{base_path}.animations[{a_idx}].target",
                    recommendation=f"Add a component with id '{target}' to '{base_path}.components' or update '{base_path}.animations[{a_idx}].target'.",
                    details={"scene_id": sid, "target": target},
                )
            a_at = float(anim.get("at", 0))
            a_dur = float(anim.get("duration", 0))
            if a_at > duration + 1e-6:
                report.add(
                    "error",
                    "ANIMATION_OUT_OF_BOUNDS",
                    f"Animation '{anim.get('target')}' in scene '{sid}' starts at {a_at:.2f}s, past scene duration ({duration:.2f}s).",
                    path=f"{base_path}.animations[{a_idx}]",
                )
            elif a_at + a_dur > duration + 1e-6:
                report.add(
                    "warning",
                    "ANIMATION_OVERRUN",
                    f"Animation '{anim.get('target')}' in scene '{sid}' finishes at {a_at + a_dur:.2f}s, past scene duration ({duration:.2f}s).",
                    path=f"{base_path}.animations[{a_idx}]",
                )

        ordered_scenes.append((idx, scene, start, end))

    # Sort by start time to detect overlaps and gaps
    ordered_scenes.sort(key=lambda item: (item[2], item[0]))

    if ordered_scenes and ordered_scenes[0][2] > 1e-6:
        report.add(
            "warning",
            "TIMELINE_LEADING_GAP",
            f"First scene '{ordered_scenes[0][1]['id']}' starts at {ordered_scenes[0][2]:.2f}s instead of 0.00s.",
            path=f"scenes[{ordered_scenes[0][0]}].start",
        )

    for prev, curr in zip(ordered_scenes, ordered_scenes[1:]):
        prev_idx, prev_scene, prev_start, prev_end = prev
        curr_idx, curr_scene, curr_start, curr_end = curr
        if curr_start < prev_end - 1e-6:
            overlap = prev_end - curr_start
            report.add(
                "error",
                "SCENE_OVERLAP",
                f"Scene '{curr_scene['id']}' ({curr_start:.2f}s–{curr_end:.2f}s) overlaps scene '{prev_scene['id']}' ({prev_start:.2f}s–{prev_end:.2f}s) by {overlap:.2f}s.",
                path=f"scenes[{curr_idx}].start",
                recommendation=f"Set '{curr_scene['id']}'.start >= {prev_end:.2f}s or shorten '{prev_scene['id']}'.duration.",
                details={
                    "previous_scene": prev_scene["id"],
                    "current_scene": curr_scene["id"],
                    "overlap_seconds": round(overlap, 3),
                },
            )
        elif curr_start > prev_end + 1e-6:
            gap = curr_start - prev_end
            report.add(
                "warning",
                "SCENE_GAP",
                f"Gap of {gap:.2f}s between scene '{prev_scene['id']}' (ends {prev_end:.2f}s) and '{curr_scene['id']}' (starts {curr_start:.2f}s).",
                path=f"scenes[{curr_idx}].start",
            )

    if ordered_scenes:
        last_end = max(item[3] for item in ordered_scenes)
        if last_end < video_duration - 1e-6:
            report.add(
                "warning",
                "VIDEO_TRAILING_GAP",
                f"Last scene ends at {last_end:.2f}s while video.duration is {video_duration:.2f}s ({video_duration - last_end:.2f}s trailing time).",
                path="video.duration",
            )

    # Preview keyframes
    preview = config.get("preview") or {}
    for p_idx, kf in enumerate(preview.get("keyframes", [])):
        t = float(kf.get("time", 0))
        if t > video_duration + 1e-6:
            report.add(
                "error",
                "PREVIEW_KEYFRAME_OUT_OF_BOUNDS",
                f"Preview keyframe '{kf.get('label')}' at {t:.2f}s exceeds video.duration ({video_duration:.2f}s).",
                path=f"preview.keyframes[{p_idx}].time",
            )

    report.summary["scene_count"] = len(scenes)


def _check_file_exists(
    rel_path: str,
    lesson_dir: Path,
    report: ValidationReport,
    code: str,
    json_path: str,
    label: str,
    severity: str = "error",
) -> Optional[Path]:
    resolved, traversal_error = resolve_lesson_path(rel_path, lesson_dir)
    if resolved is None:
        report.add(
            "error",
            "PATH_TRAVERSAL",
            f"Invalid {label}: {traversal_error}",
            path=json_path,
            recommendation=f"Use a relative path within the lesson directory for '{json_path}'.",
            details={"path": rel_path},
        )
        return None
    if not resolved.is_file():
        report.add(
            severity,
            code,
            f"Missing {label}: '{rel_path}' (resolved to {resolved}).",
            path=json_path,
            recommendation=f"Provide the file at '{rel_path}' relative to the lesson folder or update '{json_path}'.",
        )
        return None
    if resolved.stat().st_size == 0:
        report.add(
            severity,
            "EMPTY_ASSET_FILE",
            f"Empty {label} (0 bytes): '{rel_path}'.",
            path=json_path,
        )
        return None
    return resolved


def validate_assets(
    config: Dict[str, Any],
    lesson_dir: Path,
    report: ValidationReport,
    require_audio: bool = False,
) -> None:
    """Verify all referenced scripts, static assets, audio files, and subtitle files exist."""
    scene_entry = config.get("sceneEntry")
    if scene_entry:
        _check_file_exists(
            scene_entry, lesson_dir, report, "MISSING_SCENE_ENTRY", "sceneEntry", "scene entry module"
        )

    asset_ids = set()
    for idx, asset in enumerate(config.get("assets", [])):
        aid = asset.get("id", f"<index:{idx}>")
        if aid in asset_ids:
            report.add(
                "error",
                "DUPLICATE_ASSET_ID",
                f"Duplicate asset id '{aid}'.",
                path=f"assets[{idx}].id",
            )
        asset_ids.add(aid)
        severity = "error" if asset.get("required", True) else "warning"
        _check_file_exists(
            asset["path"],
            lesson_dir,
            report,
            "MISSING_ASSET",
            f"assets[{idx}].path",
            f"{asset.get('type', 'static')} asset '{aid}'",
            severity=severity,
        )

    # Check component assetRef links
    for s_idx, scene in enumerate(config.get("scenes", [])):
        for c_idx, comp in enumerate(scene.get("components", [])):
            ref = comp.get("assetRef")
            if ref and ref not in asset_ids:
                report.add(
                    "error",
                    "UNKNOWN_ASSET_REF",
                    f"Component '{comp.get('id')}' references unknown assetRef '{ref}'.",
                    path=f"scenes[{s_idx}].components[{c_idx}].assetRef",
                )

    audio = config.get("audio") or {}
    for n_idx, clip in enumerate(audio.get("narration", [])):
        clip_file = clip.get("file")
        if clip_file:
            _check_file_exists(
                clip_file,
                lesson_dir,
                report,
                "MISSING_AUDIO_ASSET",
                f"audio.narration[{n_idx}].file",
                f"narration clip '{clip.get('id')}'",
            )
        else:
            severity = "error" if require_audio else "warning"
            report.add(
                severity,
                "NARRATION_FILE_UNASSIGNED",
                f"Narration clip '{clip.get('id')}' has no audio file assigned yet.",
                path=f"audio.narration[{n_idx}].file",
                recommendation="Record and assign a WAV/audio file before final narrated rendering.",
            )

    bgm = audio.get("bgm")
    if isinstance(bgm, dict) and bgm.get("file"):
        _check_file_exists(
            bgm["file"],
            lesson_dir,
            report,
            "MISSING_AUDIO_ASSET",
            "audio.bgm.file",
            "background music file",
        )
    elif isinstance(bgm, list):
        for bgm_idx, bgm_item in enumerate(bgm):
            if isinstance(bgm_item, dict) and bgm_item.get("file"):
                _check_file_exists(
                    bgm_item["file"],
                    lesson_dir,
                    report,
                    "MISSING_AUDIO_ASSET",
                    f"audio.bgm[{bgm_idx}].file",
                    f"background music track '{bgm_item.get('id', bgm_idx)}'",
                )

    for sfx_idx, sfx in enumerate(audio.get("sfx", [])):
        _check_file_exists(
            sfx["file"],
            lesson_dir,
            report,
            "MISSING_AUDIO_ASSET",
            f"audio.sfx[{sfx_idx}].file",
            f"sound effect '{sfx.get('id')}'",
        )

    subtitles = config.get("subtitles") or {}
    sub_mode = subtitles.get("mode", "none")
    if sub_mode in ("external_srt", "external_vtt"):
        sub_file = subtitles.get("file")
        if not sub_file:
            report.add(
                "error",
                "MISSING_SUBTITLE_FILE",
                f"Subtitle mode is '{sub_mode}' but subtitles.file is not set.",
                path="subtitles.file",
            )
        else:
            _check_file_exists(
                sub_file,
                lesson_dir,
                report,
                "MISSING_SUBTITLE_FILE",
                "subtitles.file",
                f"external subtitle ({sub_mode}) file",
            )


def validate_narration(
    config: Dict[str, Any],
    lesson_dir: Path,
    report: ValidationReport,
) -> None:
    """Validate narration placement, overlaps, overflows (no speedup), and configurable silence warnings."""
    video_duration = float(config.get("video", {}).get("duration", 0))
    scenes_by_id = {
        s["id"]: (float(s["start"]), float(s["start"]) + float(s["duration"]), float(s["duration"]))
        for s in config.get("scenes", [])
        if "id" in s
    }

    audio = config.get("audio") or {}
    narration_clips = audio.get("narration", [])
    silence_cfg = audio.get("silenceDetection") or {}
    silence_enabled = bool(silence_cfg.get("enabled", True))
    silence_thresh = float(silence_cfg.get("thresholdDb", -42.0))
    min_silence_sec = float(silence_cfg.get("minSilenceSeconds", 2.0))
    max_pause_sec = float(silence_cfg.get("maxAllowedPauseSeconds", 3.5))

    resolved_windows: List[Tuple[str, int, float, float]] = []
    narration_summary: List[Dict[str, Any]] = []

    for idx, clip in enumerate(narration_clips):
        cid = clip.get("id", f"clip_{idx}")
        scene_id = clip.get("sceneId")
        start = float(clip.get("start", 0))
        base_path = f"audio.narration[{idx}]"

        scene_bounds = scenes_by_id.get(scene_id)
        if scene_bounds is None:
            report.add(
                "error",
                "UNKNOWN_NARRATION_SCENE",
                f"Narration clip '{cid}' references unknown sceneId '{scene_id}'.",
                path=f"{base_path}.sceneId",
            )
            continue

        scene_start, scene_end, scene_duration = scene_bounds

        if start < scene_start - 1e-6 or start >= scene_end - 1e-6:
            report.add(
                "error",
                "NARRATION_OUTSIDE_SCENE",
                f"Narration clip '{cid}' starts at {start:.2f}s, outside scene '{scene_id}' ({scene_start:.2f}s–{scene_end:.2f}s).",
                path=f"{base_path}.start",
            )

        clip_file = clip.get("file")
        actual_duration: Optional[float] = None
        duration_source = "none"

        if clip_file:
            resolved, _ = resolve_lesson_path(clip_file, lesson_dir)
            if resolved is not None and resolved.is_file() and resolved.stat().st_size > 0:
                actual_duration = probe_audio_duration(resolved)
                duration_source = "audio_file"
                if actual_duration is None:
                    report.add(
                        "error",
                        "UNREADABLE_AUDIO_FILE",
                        f"Could not determine duration of narration clip '{cid}' ({clip_file}).",
                        path=f"{base_path}.file",
                    )
                elif silence_enabled:
                    spans, total_s = detect_audio_silences(
                        resolved,
                        threshold_db=silence_thresh,
                        min_silence_seconds=min_silence_sec,
                    )
                    if total_s is not None and total_s > 0:
                        # Entire clip silent?
                        if spans and (spans[0][1] - spans[0][0]) >= total_s - 0.05:
                            report.add(
                                "warning",
                                "SILENT_AUDIO_CLIP",
                                f"Narration clip '{cid}' appears completely silent ({total_s:.2f}s below {silence_thresh} dBFS).",
                                path=f"{base_path}.file",
                                recommendation="Verify the recording or adjust audio.silenceDetection.thresholdDb.",
                            )
                        else:
                            for s_start, s_end in spans:
                                gap_len = s_end - s_start
                                # Ignore tiny leading/trailing trims; warn on long internal pauses
                                is_internal = s_start > 0.05 and s_end < (total_s - 0.05)
                                if is_internal and gap_len > max_pause_sec:
                                    report.add(
                                        "warning",
                                        "UNEXPECTED_SILENCE",
                                        f"Narration clip '{cid}' contains a {gap_len:.2f}s internal pause ({s_start:.2f}s–{s_end:.2f}s), exceeding maxAllowedPauseSeconds ({max_pause_sec:.2f}s).",
                                        path=f"{base_path}.file",
                                        recommendation="Keep if this pause is intentional for pacing, or trim the gap / raise audio.silenceDetection.maxAllowedPauseSeconds.",
                                        details={
                                            "clip_id": cid,
                                            "silence_start": round(s_start, 3),
                                            "silence_end": round(s_end, 3),
                                            "silence_duration": round(gap_len, 3),
                                        },
                                    )
        elif clip.get("declaredDuration") is not None:
            actual_duration = float(clip["declaredDuration"])
            duration_source = "declared"

        if actual_duration is not None:
            end = start + actual_duration
            available_in_scene = max(0.0, scene_end - start)

            # Check insufficient scene duration (clip itself longer than entire scene)
            if actual_duration > scene_duration + 1e-6:
                shortfall = actual_duration - scene_duration
                report.add(
                    "error",
                    "INSUFFICIENT_SCENE_DURATION",
                    f"Narration clip '{cid}' ({actual_duration:.2f}s) is longer than scene '{scene_id}' ({scene_duration:.2f}s) by {shortfall:.2f}s. Playback speed will NOT be accelerated.",
                    path=base_path,
                    recommendation=f"Extend scene '{scene_id}' duration to at least {actual_duration + (start - scene_start):.2f}s or revise the script.",
                    details={
                        "clip_id": cid,
                        "clip_duration": round(actual_duration, 3),
                        "scene_duration": round(scene_duration, 3),
                        "shortfall_seconds": round(shortfall, 3),
                        "playback_speed_modified": False,
                    },
                )
            elif end > scene_end + 1e-6:
                overflow = end - scene_end
                recommended_scene_duration = (end - scene_start)
                report.add(
                    "error",
                    "NARRATION_OVERFLOW",
                    f"Narration clip '{cid}' ({start:.2f}s–{end:.2f}s) overflows scene '{scene_id}' end ({scene_end:.2f}s) by {overflow:.2f}s. Playback speed will NOT be accelerated.",
                    path=base_path,
                    recommendation=f"Extend scene '{scene_id}' duration to at least {recommended_scene_duration:.2f}s, move clip start earlier, or revise the script.",
                    details={
                        "clip_id": cid,
                        "clip_end": round(end, 3),
                        "scene_end": round(scene_end, 3),
                        "overflow_seconds": round(overflow, 3),
                        "available_window": round(available_in_scene, 3),
                        "playback_speed_modified": False,
                    },
                )

            # Check explicit maxDuration cap if set
            max_dur = clip.get("maxDuration")
            if max_dur is not None and actual_duration > float(max_dur) + 1e-6:
                overflow = actual_duration - float(max_dur)
                report.add(
                    "error",
                    "NARRATION_EXCEEDS_MAX_DURATION",
                    f"Narration clip '{cid}' ({actual_duration:.2f}s) exceeds declared maxDuration ({float(max_dur):.2f}s) by {overflow:.2f}s. Playback speed will NOT be accelerated.",
                    path=f"{base_path}.maxDuration",
                    recommendation="Increase maxDuration (and scene duration if needed) or tighten the narration script.",
                    details={
                        "clip_id": cid,
                        "actual_duration": round(actual_duration, 3),
                        "max_duration": float(max_dur),
                        "overflow_seconds": round(overflow, 3),
                        "playback_speed_modified": False,
                    },
                )

            if end > video_duration + 1e-6:
                report.add(
                    "error",
                    "NARRATION_EXCEEDS_VIDEO_DURATION",
                    f"Narration clip '{cid}' ends at {end:.2f}s, exceeding video.duration ({video_duration:.2f}s).",
                    path=base_path,
                    recommendation=f"Extend video.duration to at least {end:.2f}s or revise the script.",
                )

            resolved_windows.append((cid, idx, start, end))
            narration_summary.append(
                {
                    "id": cid,
                    "sceneId": scene_id,
                    "start": round(start, 3),
                    "duration": round(actual_duration, 3),
                    "end": round(end, 3),
                    "source": duration_source,
                }
            )

    # Check overlapping narration clips across the entire timeline
    resolved_windows.sort(key=lambda item: (item[2], item[1]))
    for prev, curr in zip(resolved_windows, resolved_windows[1:]):
        prev_id, _, prev_start, prev_end = prev
        curr_id, curr_idx, curr_start, curr_end = curr
        if curr_start < prev_end - 1e-6:
            overlap = prev_end - curr_start
            report.add(
                "error",
                "NARRATION_OVERLAP",
                f"Narration clip '{curr_id}' ({curr_start:.2f}s–{curr_end:.2f}s) overlaps previous clip '{prev_id}' ({prev_start:.2f}s–{prev_end:.2f}s) by {overlap:.2f}s.",
                path=f"audio.narration[{curr_idx}].start",
                recommendation=f"Shift '{curr_id}'.start to >= {prev_end:.2f}s or revise '{prev_id}'.",
                details={
                    "previous_clip": prev_id,
                    "current_clip": curr_id,
                    "overlap_seconds": round(overlap, 3),
                },
            )

    report.summary["narration"] = narration_summary


_SRT_TIME_RE = re.compile(
    r"^(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
)
_VTT_TIME_RE = re.compile(
    r"^(?:(\d{2}):)?(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(?:(\d{2}):)?(\d{2}):(\d{2})\.(\d{3})"
)


def _hms_to_sec(h: Optional[str], m: str, s: str, ms: str) -> float:
    return (int(h) if h else 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_srt(text: str) -> List[Tuple[float, float, str]]:
    """Parse SRT subtitle content into (start, end, text) cues."""
    cues: List[Tuple[float, float, str]] = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        time_idx = 1 if len(lines) >= 2 and lines[0].isdigit() else 0
        m = _SRT_TIME_RE.match(lines[time_idx])
        if not m:
            raise ValueError(f"Invalid SRT timing line: '{lines[time_idx]}'")
        start = _hms_to_sec(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _hms_to_sec(m.group(5), m.group(6), m.group(7), m.group(8))
        cue_text = "\n".join(lines[time_idx + 1 :]).strip()
        cues.append((start, end, cue_text))
    return cues


def parse_vtt(text: str) -> List[Tuple[float, float, str]]:
    """Parse WebVTT subtitle content into (start, end, text) cues."""
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned.startswith("WEBVTT"):
        raise ValueError("WebVTT file must start with 'WEBVTT' header.")
    cues: List[Tuple[float, float, str]] = []
    blocks = re.split(r"\r?\n\s*\r?\n", cleaned)
    for block in blocks[1:]:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].startswith("NOTE"):
            continue
        time_idx = 0
        if "-->" not in lines[0] and len(lines) >= 2 and "-->" in lines[1]:
            time_idx = 1
        m = _VTT_TIME_RE.match(lines[time_idx])
        if not m:
            raise ValueError(f"Invalid VTT timing line: '{lines[time_idx]}'")
        start = _hms_to_sec(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _hms_to_sec(m.group(5), m.group(6), m.group(7), m.group(8))
        cue_text = "\n".join(lines[time_idx + 1 :]).strip()
        cues.append((start, end, cue_text))
    return cues


def _validate_cue_list(
    cues: List[Tuple[float, float, str]],
    video_duration: float,
    source_path: str,
    report: ValidationReport,
) -> None:
    if not cues:
        report.add(
            "warning",
            "EMPTY_SUBTITLES",
            "Subtitle source contains zero cues.",
            path=source_path,
        )
        return

    prev_end = -1.0
    for idx, (start, end, cue_text) in enumerate(cues):
        if end <= start:
            report.add(
                "error",
                "INVALID_SUBTITLE_TIMING",
                f"Subtitle cue {idx + 1} has end ({end:.2f}s) <= start ({start:.2f}s).",
                path=f"{source_path}[{idx}]",
            )
        if not cue_text:
            report.add(
                "warning",
                "EMPTY_SUBTITLE_CUE",
                f"Subtitle cue {idx + 1} ({start:.2f}s–{end:.2f}s) has empty text.",
                path=f"{source_path}[{idx}]",
            )
        if end > video_duration + 1e-6:
            report.add(
                "error",
                "SUBTITLE_EXCEEDS_VIDEO_DURATION",
                f"Subtitle cue {idx + 1} ends at {end:.2f}s, exceeding video.duration ({video_duration:.2f}s).",
                path=f"{source_path}[{idx}]",
            )
        if prev_end > start + 1e-6:
            report.add(
                "error",
                "SUBTITLE_OVERLAP",
                f"Subtitle cue {idx + 1} starts at {start:.2f}s before previous cue ends at {prev_end:.2f}s.",
                path=f"{source_path}[{idx}]",
            )
        prev_end = end


def validate_subtitles(
    config: Dict[str, Any],
    lesson_dir: Path,
    report: ValidationReport,
) -> None:
    """Validate explicit subtitle cues or external SRT/VTT files."""
    subtitles = config.get("subtitles") or {}
    mode = subtitles.get("mode", "none")
    video_duration = float(config.get("video", {}).get("duration", 0))

    if mode == "none":
        report.summary["subtitles"] = {"mode": "none", "cue_count": 0}
        return

    if mode == "explicit_cues":
        raw_cues = subtitles.get("cues", [])
        parsed = [
            (float(c["start"]), float(c["end"]), str(c["text"]).strip())
            for c in raw_cues
        ]
        _validate_cue_list(parsed, video_duration, "subtitles.cues", report)
        report.summary["subtitles"] = {"mode": mode, "cue_count": len(parsed)}
        return

    sub_file = subtitles.get("file")
    if not sub_file:
        return  # already reported by validate_assets

    resolved, _ = resolve_lesson_path(sub_file, lesson_dir)
    if resolved is None or not resolved.is_file() or resolved.stat().st_size == 0:
        return  # already reported by validate_assets

    content = resolved.read_text(encoding="utf-8")
    try:
        parsed = parse_srt(content) if mode == "external_srt" else parse_vtt(content)
    except ValueError as exc:
        report.add(
            "error",
            "INVALID_SUBTITLE_SYNTAX",
            f"Failed to parse {mode} file '{sub_file}': {exc}",
            path="subtitles.file",
        )
        return

    _validate_cue_list(parsed, video_duration, f"subtitles.file({sub_file})", report)
    report.summary["subtitles"] = {"mode": mode, "file": sub_file, "cue_count": len(parsed)}
