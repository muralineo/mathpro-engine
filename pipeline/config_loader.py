"""Declarative lesson configuration loader and schema/semantic validator."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from jsonschema import Draft202012Validator

from pipeline.validators import (
    ValidationReport,
    validate_assets,
    validate_narration,
    validate_subtitles,
    validate_timeline,
)

ENGINE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA_PATH = ENGINE_ROOT / "schemas" / "lesson.schema.json"


def load_schema(schema_path: Optional[Path] = None) -> Dict[str, Any]:
    path = schema_path or DEFAULT_SCHEMA_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Lesson JSON schema not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_and_validate_lesson(
    config_path: str | Path,
    *,
    schema_path: Optional[Path] = None,
    require_audio: bool = False,
) -> Tuple[Optional[Dict[str, Any]], ValidationReport]:
    """Load a lesson JSON config and run schema + timeline + asset + narration + subtitle checks."""
    path = Path(config_path).resolve()
    report = ValidationReport(config_path=str(path))

    if not path.is_file():
        report.add(
            "error",
            "CONFIG_FILE_NOT_FOUND",
            f"Lesson configuration file does not exist: {path}",
            path="",
        )
        return None, report

    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        report.add(
            "error",
            "INVALID_JSON",
            f"Failed to parse JSON in {path.name}: {exc}",
            path="",
        )
        return None, report

    if not isinstance(config, dict):
        report.add(
            "error",
            "INVALID_ROOT_TYPE",
            "Lesson configuration root must be a JSON object.",
            path="",
        )
        return None, report

    report.lesson_id = config.get("id")

    # 1. JSON Schema validation
    schema = load_schema(schema_path)
    validator = Draft202012Validator(schema)
    schema_errors = sorted(validator.iter_errors(config), key=lambda e: list(e.absolute_path))
    for err in schema_errors:
        loc = ".".join(str(p) for p in err.absolute_path)
        report.add(
            "error",
            "SCHEMA_VALIDATION_ERROR",
            err.message,
            path=loc,
        )

    # Stop before semantic checks if required top-level structure is broken
    if schema_errors:
        return config, report

    lesson_dir = path.parent

    # 2. Timeline & deterministic frame schedule validation
    validate_timeline(config, report)

    # 3. Asset existence validation
    validate_assets(config, lesson_dir, report, require_audio=require_audio)

    # 4. Narration timing, overlap, overflow (no speedup), and configurable silence warnings
    validate_narration(config, lesson_dir, report)

    # 5. Subtitle syntax & timing validation (SRT, VTT, explicit cues)
    validate_subtitles(config, lesson_dir, report)

    return config, report
