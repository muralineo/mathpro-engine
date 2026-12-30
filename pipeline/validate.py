"""CLI entry point for validating Mathpro Animation Engine V1 lesson configs.

Usage:
    python3 -m pipeline.validate lessons/pythagorean_theorem/lesson.config.json
    python3 -m pipeline.validate lessons/pythagorean_theorem/lesson.config.json --json
    python3 -m pipeline.validate lessons/pythagorean_theorem/lesson.config.json --require-audio
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from pipeline.config_loader import load_and_validate_lesson


def format_report_text(report_dict: dict) -> str:
    lines: List[str] = []
    status = "VALID" if report_dict["valid"] else "INVALID"
    lesson_id = report_dict.get("lesson_id") or "<unknown>"
    lines.append(f"Mathpro Lesson Validation: {status} ({lesson_id})")
    lines.append(f"Config:   {report_dict['config_path']}")
    lines.append(
        f"Summary:  {report_dict['error_count']} error(s), "
        f"{report_dict['warning_count']} warning(s)"
    )

    frames = report_dict.get("summary", {}).get("frames")
    if frames:
        lines.append(
            f"Schedule: {frames['total_frames']} frames "
            f"({frames['duration']:.2f}s @ {frames['fps']} fps)"
        )

    issues = report_dict.get("issues", [])
    if issues:
        lines.append("")
        for issue in issues:
            sev = issue["severity"].upper()
            loc = f" [{issue['path']}]" if issue.get("path") else ""
            lines.append(f"  [{sev}] {issue['code']}{loc}: {issue['message']}")
            if issue.get("recommendation"):
                lines.append(f"         -> Recommendation: {issue['recommendation']}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a Mathpro Animation Engine V1 lesson configuration."
    )
    parser.add_argument(
        "config_path",
        help="Path to the lesson.config.json file.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit validation report as structured JSON.",
    )
    parser.add_argument(
        "--require-audio",
        action="store_true",
        help="Treat unassigned narration audio files as errors instead of warnings.",
    )
    parser.add_argument(
        "--strict-warnings",
        action="store_true",
        help="Exit non-zero if any warnings are reported.",
    )
    args = parser.parse_args(argv)

    _, report = load_and_validate_lesson(
        args.config_path, require_audio=args.require_audio
    )
    report_dict = report.to_dict()

    if args.json:
        print(json.dumps(report_dict, indent=2))
    else:
        print(format_report_text(report_dict))

    if not report.is_valid:
        return 1
    if args.strict_warnings and report.warnings:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
