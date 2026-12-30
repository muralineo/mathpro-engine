"""CLI entry point for Stage 4.1 deterministic frame rendering.

Usage:
    python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json
    python -m pipeline.render lessons/pythagorean_theorem/lesson.config.json --fps 24 --width 1280 --height 720 --workers 2
    python -m pipeline.render demo/demo.config.json --format png --output-dir output
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from pipeline.renderer.frame_renderer import (
    RenderConfigError,
    invalidate_stale_manifest_for_config,
    render_lesson,
)
from pipeline.renderer.models import RenderManifest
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
from pipeline.video.narration import NarrationError


def _positive_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected a positive integer, got '{raw}'.") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"Expected a positive integer, got {value}.")
    return value


def _positive_float(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected a positive number, got '{raw}'.") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"Expected a positive number, got {value}.")
    return value


def _quality_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected an integer in 1..100, got '{raw}'.") from exc
    if not (1 <= value <= 100):
        raise argparse.ArgumentTypeError(f"Quality must be between 1 and 100, got {value}.")
    return value


def _crf_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected an integer in 0..51, got '{raw}'.") from exc
    if not (0 <= value <= 51):
        raise argparse.ArgumentTypeError(f"CRF must be between 0 and 51, got {value}.")
    return value


def _extract_cli_target(raw_argv: Sequence[str]) -> tuple[Optional[str], Optional[str], str]:
    """Leniently extract (config_path, output_dir, player_html) from raw CLI args."""
    probe = argparse.ArgumentParser(add_help=False)
    probe.add_argument("config_path", nargs="?", default=None)
    probe.add_argument("--output-dir", default=None)
    probe.add_argument("--fps", default=None)
    probe.add_argument("--width", default=None)
    probe.add_argument("--height", default=None)
    probe.add_argument("--workers", default=None)
    probe.add_argument("--timeout", default=None)
    probe.add_argument("--format", dest="capture_format", default=None)
    probe.add_argument("--quality", default=None)
    probe.add_argument("--player-html", default="index.html")
    probe.add_argument("--chrome-binary", default=None)
    probe.add_argument("--no-sandbox", action="store_true")
    probe.add_argument("--assemble", action="store_true")
    probe.add_argument("--assemble-only", action="store_true")
    probe.add_argument("--validate-video", action="store_true")
    probe.add_argument("--video-output", default=None)
    probe.add_argument("--codec", default=None)
    probe.add_argument("--pixel-format", default=None)
    probe.add_argument("--crf", default=None)
    probe.add_argument("--preset", default=None)
    probe.add_argument("--ffmpeg-binary", default=None)
    probe.add_argument("--ffprobe-binary", default=None)
    probe.add_argument("--silent", action="store_true")
    probe.add_argument("--require-narration", action="store_true")
    probe.add_argument("--json", action="store_true")
    try:
        ns, _ = probe.parse_known_args(list(raw_argv))
    except SystemExit:
        return None, None, "index.html"
    return ns.config_path, ns.output_dir, ns.player_html or "index.html"


class _RenderArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that safely invalidates a matching stale manifest on CLI errors."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._raw_argv: List[str] = []

    def parse_args(self, args=None, namespace=None):  # type: ignore[override]
        self._raw_argv = list(sys.argv[1:] if args is None else args)
        return super().parse_args(self._raw_argv, namespace)

    def error(self, message: str) -> None:  # type: ignore[override]
        is_video_only_mode = any(
            flag in self._raw_argv for flag in ("--assemble-only", "--validate-video")
        )
        if not is_video_only_mode:
            config_path, output_dir, player_html = _extract_cli_target(self._raw_argv)
            if config_path:
                invalidate_stale_manifest_for_config(
                    config_path,
                    output_dir=output_dir,
                    error_message=f"Invalid CLI arguments: {message}",
                    player_html=player_html,
                )
        super().error(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _RenderArgumentParser(
        description="Render a Mathpro lesson configuration into a deterministic image sequence."
    )
    parser.add_argument(
        "config_path",
        help="Path to the lesson.config.json file.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Root output directory (defaults to <repo>/output; frames go to <output-dir>/<lesson_id>/frames).",
    )
    parser.add_argument(
        "--fps",
        type=_positive_int,
        default=None,
        help="Override FPS from lesson config (positive integer).",
    )
    parser.add_argument(
        "--width",
        type=_positive_int,
        default=None,
        help="Override render width in pixels (positive integer).",
    )
    parser.add_argument(
        "--height",
        type=_positive_int,
        default=None,
        help="Override render height in pixels (positive integer).",
    )
    parser.add_argument(
        "--workers",
        type=_positive_int,
        default=2,
        help="Number of parallel Headless Chrome workers (default: 2).",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_float,
        default=30.0,
        help="Browser scene readiness timeout in seconds (default: 30.0).",
    )
    parser.add_argument(
        "--format",
        dest="capture_format",
        choices=("jpg", "jpeg", "png"),
        default="jpg",
        help="Frame image capture format (default: jpg).",
    )
    parser.add_argument(
        "--quality",
        type=_quality_int,
        default=92,
        help="JPEG capture quality from 1 to 100 (default: 92; ignored for PNG).",
    )
    parser.add_argument(
        "--player-html",
        default="index.html",
        help="Lesson-relative HTML player file (default: index.html).",
    )
    parser.add_argument(
        "--chrome-binary",
        default=None,
        help="Optional explicit path to the Chrome/Chromium executable.",
    )
    parser.add_argument(
        "--no-sandbox",
        action="store_true",
        help="Disable Chrome sandbox (explicit opt-in for restricted containers without user namespaces only).",
    )
    parser.add_argument(
        "--assemble",
        action="store_true",
        help="Stage 4.2: Assemble and FFprobe-validate an MP4 after frame rendering succeeds.",
    )
    parser.add_argument(
        "--assemble-only",
        action="store_true",
        help="Stage 4.2: Skip browser rendering and assemble MP4 from an existing validated render_manifest.json.",
    )
    parser.add_argument(
        "--validate-video",
        action="store_true",
        help="Stage 4.2: Skip rendering/encoding and validate an existing MP4 output with FFprobe.",
    )
    parser.add_argument(
        "--video-output",
        default=None,
        help="Stage 4.2: Optional destination MP4 path (defaults to <output-dir>/<lesson_id>/<lesson_id>.mp4).",
    )
    parser.add_argument(
        "--codec",
        choices=SUPPORTED_CODECS,
        default=None,
        help="Stage 4.2: Override video codec (default: lesson config or libx264).",
    )
    parser.add_argument(
        "--pixel-format",
        choices=SUPPORTED_PIXEL_FORMATS,
        default=None,
        help="Stage 4.2: Override output pixel format (default: lesson config or yuv420p).",
    )
    parser.add_argument(
        "--crf",
        type=_crf_int,
        default=None,
        help="Stage 4.2: Override CRF quality value from 0 to 51 (default: lesson config or 18).",
    )
    parser.add_argument(
        "--preset",
        choices=SUPPORTED_PRESETS,
        default=None,
        help="Stage 4.2: Override FFmpeg encoding preset (default: lesson config or medium).",
    )
    parser.add_argument(
        "--ffmpeg-binary",
        default=None,
        help="Stage 4.2: Optional explicit path to the ffmpeg executable.",
    )
    parser.add_argument(
        "--ffprobe-binary",
        default=None,
        help="Stage 4.2: Optional explicit path to the ffprobe executable.",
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
        help="Emit the final render manifest as JSON to stdout.",
    )
    return parser


def format_manifest_text(manifest: RenderManifest, manifest_path: Optional[Path] = None) -> str:
    lines = [
        f"Mathpro Stage 4.1 Render: {manifest.status.upper()} ({manifest.lesson_id})",
        f"Config:   {manifest.config_path}",
        f"Frames:   {manifest.rendered_frame_count}/{manifest.total_expected_frames} valid "
        f"({manifest.duration:.2f}s @ {manifest.fps} fps)",
        f"Viewport: {manifest.resolution['width']}x{manifest.resolution['height']} ({manifest.capture_format})",
        f"Workers:  {manifest.worker_count} (requested {manifest.requested_workers})",
        f"Elapsed:  {manifest.elapsed_seconds:.2f}s",
    ]
    if manifest_path is not None:
        lines.append(f"Manifest: {manifest_path}")
    if manifest.error:
        lines.append(f"Error:    {manifest.error}")
    return "\n".join(lines)


def _resolve_lesson_output_dir(config_path: str | Path, output_dir: Optional[str | Path]) -> Path:
    cfg_path = Path(config_path).resolve()
    if not cfg_path.is_file():
        raise SourceFrameError(f"Lesson configuration file does not exist: {cfg_path}")
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceFrameError(f"Failed to parse lesson configuration '{cfg_path}': {exc}") from exc
    lesson_id = cfg.get("id") if isinstance(cfg, dict) else None
    if not isinstance(lesson_id, str) or not lesson_id.strip():
        raise SourceFrameError(f"Lesson configuration '{cfg_path}' is missing a valid 'id'.")
    if "/" in lesson_id or "\\" in lesson_id or ".." in lesson_id:
        raise SourceFrameError(f"Unsafe lesson id in '{cfg_path}': {lesson_id!r}.")
    output_root = (
        Path(output_dir).resolve()
        if output_dir is not None
        else Path(__file__).resolve().parent.parent / "output"
    )
    return output_root / lesson_id


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(raw_argv)

    mode_flags = [args.assemble, args.assemble_only, args.validate_video]
    if sum(bool(flag) for flag in mode_flags) > 1:
        parser.error("Options --assemble, --assemble-only, and --validate-video are mutually exclusive.")
    if args.silent and args.require_narration:
        parser.error("Options --silent and --require-narration are mutually exclusive.")

    include_audio = not args.silent

    output_root = (
        Path(args.output_dir).resolve()
        if args.output_dir is not None
        else Path(__file__).resolve().parent.parent / "output"
    )

    if args.assemble_only or args.validate_video:
        from pipeline.assemble import format_validation_text, format_video_manifest_text

        try:
            lesson_output_dir = _resolve_lesson_output_dir(args.config_path, args.output_dir)
            if args.validate_video:
                val_result = validate_existing_video(
                    lesson_output_dir,
                    video_path=args.video_output,
                    codec=args.codec,
                    pixel_format=args.pixel_format,
                    ffprobe_binary=args.ffprobe_binary,
                    include_narration=include_audio,
                    require_narration=args.require_narration,
                    include_bgm=include_audio,
                    include_sfx=include_audio,
                )
                if args.json:
                    print(json.dumps(val_result.to_dict(), indent=2))
                else:
                    print(format_validation_text(val_result))
                return 0 if val_result.valid else 1

            video_manifest = assemble_video(
                lesson_output_dir,
                output_path=args.video_output,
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
            RenderConfigError,
        ) as exc:
            if args.json:
                print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
            else:
                print(f"Video assembly configuration error: {exc}", file=sys.stderr)
            return 2
        except (VideoAssemblyError, Exception) as exc:
            if args.json:
                print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
            else:
                print(f"Video assembly failed: {exc}", file=sys.stderr)
            return 1

        video_manifest_path = lesson_output_dir / "video_manifest.json"
        if args.json:
            print(json.dumps(video_manifest.to_dict(), indent=2))
        else:
            print(format_video_manifest_text(video_manifest, video_manifest_path))
        return 0 if video_manifest.status == "succeeded" else 1

    try:
        manifest = render_lesson(
            args.config_path,
            output_dir=args.output_dir,
            fps=args.fps,
            width=args.width,
            height=args.height,
            workers=args.workers,
            timeout_seconds=args.timeout,
            capture_format=args.capture_format,
            quality=args.quality,
            player_html=args.player_html,
            chrome_binary=args.chrome_binary,
            no_sandbox=args.no_sandbox,
        )
    except RenderConfigError as exc:
        if args.json:
            print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
        else:
            print(f"Render configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        if args.json:
            print(json.dumps({"status": "failed", "error": str(exc)}, indent=2))
        else:
            print(f"Render failed: {exc}", file=sys.stderr)
        return 1

    manifest_path = output_root / manifest.lesson_id / "render_manifest.json"

    if manifest.status != "succeeded" or not args.assemble:
        if args.json:
            print(json.dumps(manifest.to_dict(), indent=2))
        else:
            print(format_manifest_text(manifest, manifest_path))
        return 0 if manifest.status == "succeeded" else 1

    from pipeline.assemble import format_video_manifest_text

    lesson_output_dir = output_root / manifest.lesson_id
    try:
        video_manifest = assemble_video(
            lesson_output_dir,
            output_path=args.video_output,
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
            print(json.dumps({"status": "failed", "render": manifest.to_dict(), "error": str(exc)}, indent=2))
        else:
            print(format_manifest_text(manifest, manifest_path))
            print(f"Video assembly configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        if args.json:
            print(json.dumps({"status": "failed", "render": manifest.to_dict(), "error": str(exc)}, indent=2))
        else:
            print(format_manifest_text(manifest, manifest_path))
            print(f"Video assembly failed: {exc}", file=sys.stderr)
        return 1

    video_manifest_path = lesson_output_dir / "video_manifest.json"
    if args.json:
        print(
            json.dumps(
                {
                    "status": video_manifest.status,
                    "render": manifest.to_dict(),
                    "video": video_manifest.to_dict(),
                },
                indent=2,
            )
        )
    else:
        print(format_manifest_text(manifest, manifest_path))
        print("")
        print(format_video_manifest_text(video_manifest, video_manifest_path))
    return 0 if video_manifest.status == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
