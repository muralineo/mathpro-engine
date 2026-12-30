"""CLI entry point for Stage 4.2 video assembly and FFprobe output validation.

Usage:
    python -m pipeline.assemble output/pythagorean-theorem-3d
    python -m pipeline.assemble output/pythagorean-theorem-3d/render_manifest.json --crf 20 --preset slow
    python -m pipeline.assemble output/pythagorean-theorem-3d --validate-only
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from pipeline.video.assembler import (
    SUPPORTED_CODECS,
    SUPPORTED_PIXEL_FORMATS,
    SUPPORTED_PRESETS,
    SourceFrameError,
    VideoConfigError,
    assemble_video,
    validate_existing_video,
)
from pipeline.video.audio_quality import (
    AudioDuckingError,
    AudioNormalizationConfigError,
)
from pipeline.video.audio_tracks import BgmSfxError
from pipeline.video.ffprobe import VideoAssemblyError
from pipeline.video.models import VideoManifest, VideoValidationResult
from pipeline.video.narration import NarrationError


def _crf_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected an integer in 0..51, got '{raw}'.") from exc
    if not (0 <= value <= 51):
        raise argparse.ArgumentTypeError(f"CRF must be between 0 and 51, got {value}.")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Assemble a validated Stage 4.1 frame sequence into a verified MP4 using FFmpeg and FFprobe."
    )
    parser.add_argument(
        "source",
        help="Path to a Stage 4.1 lesson output directory or its render_manifest.json.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional destination MP4 path (defaults to <lesson_output_dir>/<lesson_id>.mp4).",
    )
    parser.add_argument(
        "--codec",
        choices=SUPPORTED_CODECS,
        default=None,
        help="Override video codec (default: lesson config or libx264).",
    )
    parser.add_argument(
        "--pixel-format",
        choices=SUPPORTED_PIXEL_FORMATS,
        default=None,
        help="Override output pixel format (default: lesson config or yuv420p).",
    )
    parser.add_argument(
        "--crf",
        type=_crf_int,
        default=None,
        help="Override CRF quality value from 0 to 51 (default: lesson config or 18).",
    )
    parser.add_argument(
        "--preset",
        choices=SUPPORTED_PRESETS,
        default=None,
        help="Override FFmpeg encoding preset (default: lesson config or medium).",
    )
    parser.add_argument(
        "--ffmpeg-binary",
        default=None,
        help="Optional explicit path to the ffmpeg executable.",
    )
    parser.add_argument(
        "--ffprobe-binary",
        default=None,
        help="Optional explicit path to the ffprobe executable.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Skip encoding and validate an existing MP4 output with FFprobe.",
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        help="Stage 4.3.1: Force silent video assembly/validation even when narration clips are assigned.",
    )
    parser.add_argument(
        "--require-narration",
        action="store_true",
        help="Stage 4.3.1: Fail if no narration audio clips are assigned or if any narration clip has file=null.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON manifest or validation result to stdout.",
    )
    return parser


def format_video_manifest_text(manifest: VideoManifest, manifest_path: Optional[Path] = None) -> str:
    lines = [
        f"Mathpro Stage 4.2 Video Assembly: {manifest.status.upper()} ({manifest.lesson_id})",
        f"Source:     {manifest.source_frame_manifest}",
        f"Output:     {manifest.output_path} ({manifest.file_size_bytes} bytes)",
        f"Assembly:   {manifest.assembly_status} | Validation: {manifest.validation_status} | Promoted: {manifest.promoted}",
        f"Spec:       {manifest.resolution['width']}x{manifest.resolution['height']} @ {manifest.expected_fps} fps, "
        f"{manifest.expected_frame_count} frames ({manifest.expected_duration:.2f}s)",
        f"Encoding:   {manifest.codec} / {manifest.pixel_format} / crf={manifest.crf} / preset={manifest.preset}",
        f"Elapsed:    {manifest.elapsed_seconds:.2f}s",
    ]
    if manifest_path is not None:
        lines.append(f"Manifest:   {manifest_path}")
    if manifest.current_output:
        origin = manifest.current_output.get("origin", "unknown")
        verified = manifest.current_output.get("verified", False)
        lines.append(f"Current:    origin={origin} | verified={verified}")
    if manifest.narration:
        n_mode = manifest.narration.get("mode", "silent")
        n_clips = len(manifest.narration.get("clips", []))
        n_overlaps = len(manifest.narration.get("overlaps", []))
        lines.append(f"Narration:  mode={n_mode} | clips={n_clips} | overlaps={n_overlaps}")
    if manifest.bgm or manifest.sfx:
        b_tracks = len(manifest.bgm.get("tracks", [])) if manifest.bgm else 0
        s_clips = len(manifest.sfx.get("clips", [])) if manifest.sfx else 0
        m_policy = manifest.audio_mix.get("policy", "silent") if manifest.audio_mix else "silent"
        lines.append(f"Audio mix:  policy={m_policy} | bgm={b_tracks} | sfx={s_clips}")
    if manifest.audio_ducking and manifest.audio_ducking.get("enabled"):
        d_active = manifest.audio_ducking.get("active", False)
        d_db = manifest.audio_ducking.get("ducking_db")
        d_status = manifest.audio_ducking.get("validation_status", "unknown")
        lines.append(f"Ducking:    active={d_active} | ducking_db={d_db} dB | status={d_status}")
    if manifest.audio_normalization and manifest.audio_normalization.get("enabled"):
        n_target = manifest.audio_normalization.get("target_lufs")
        n_tp = manifest.audio_normalization.get("target_true_peak")
        n_status = manifest.audio_normalization.get("validation_status", "unknown")
        lines.append(f"Loudnorm:   target={n_target} LUFS / TP<={n_tp} dBTP | status={n_status}")
    if manifest.audio_quality and manifest.audio_quality.get("available"):
        q_i = manifest.audio_quality.get("integrated_loudness")
        q_tp = manifest.audio_quality.get("true_peak")
        q_sp = manifest.audio_quality.get("sample_peak")
        q_clip = manifest.audio_quality.get("clipped_samples")
        lines.append(f"Quality:    I={q_i} LUFS | TP={q_tp} dBTP | SP={q_sp} dBFS | clipped={q_clip}")
    if manifest.preserved_existing_output:
        lines.append("Note:       Existing valid output file was preserved.")
    if manifest.error:
        lines.append(f"Error:      {manifest.error}")
    return "\n".join(lines)


def format_validation_text(result: VideoValidationResult) -> str:
    status = "VALID" if result.valid else "INVALID"
    lines = [
        f"Mathpro Stage 4.2 Video Validation: {status}",
        f"Video:  {result.video_path}",
    ]
    if result.ffprobe_version:
        lines.append(f"Probe:  {result.ffprobe_version}")
    for check_name, passed in result.checks.items():
        mark = "PASS" if passed else "FAIL"
        lines.append(f"  [{mark}] {check_name}")
    for warn in result.warnings:
        lines.append(f"  [WARNING] {warn}")
    for err in result.errors:
        lines.append(f"  [ERROR] {err}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.silent and args.require_narration:
        parser.error("Options --silent and --require-narration are mutually exclusive.")

    include_audio = not args.silent

    try:
        if args.validate_only:
            result = validate_existing_video(
                args.source,
                video_path=args.output,
                codec=args.codec,
                pixel_format=args.pixel_format,
                ffprobe_binary=args.ffprobe_binary,
                include_narration=include_audio,
                require_narration=args.require_narration,
                include_bgm=include_audio,
                include_sfx=include_audio,
            )
            if args.json:
                print(json.dumps(result.to_dict(), indent=2))
            else:
                print(format_validation_text(result))
            return 0 if result.valid else 1

        manifest = assemble_video(
            args.source,
            output_path=args.output,
            codec=args.codec,
            pixel_format=args.pixel_format,
            crf=args.crf,
            preset=args.preset,
            ffmpeg_binary=args.ffmpeg_binary,
            ffprobe_binary=args.ffprobe_binary,
            include_narration=include_audio,
            require_narration=args.require_narration,
            include_bgm=include_audio,
            include_sfx=include_audio,
        )
    except (
        SourceFrameError,
        VideoConfigError,
        NarrationError,
        BgmSfxError,
        AudioDuckingError,
        AudioNormalizationConfigError,
    ) as exc:
        if args.json:
            print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
        else:
            print(f"Video assembly configuration error: {exc}", file=sys.stderr)
        return 2
    except VideoAssemblyError as exc:
        if args.json:
            print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
        else:
            print(f"Video assembly failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        if args.json:
            print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
        else:
            print(f"Video assembly failed: {exc}", file=sys.stderr)
        return 1

    manifest_path = Path(manifest.source_frame_manifest).parent / "video_manifest.json"
    if args.json:
        print(json.dumps(manifest.to_dict(), indent=2))
    else:
        print(format_video_manifest_text(manifest, manifest_path))
    return 0 if manifest.status == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
