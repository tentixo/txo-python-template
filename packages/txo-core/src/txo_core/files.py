"""Load and save JSON and text by directory and file name.

    save_json(paths, Dir.OUTPUT, "report.json", data, utc_suffix=True)   ->  output/report_2026-12-29T143045Z.json

Where a file goes decides whether git keeps it: output/ is tracked — save there what is worth keeping; tmp/ and
generated_payloads/ are not.
    load_json(paths, Dir.DATA, "customers.json")

- The directory is a named constant (`Dir`, or the repo's own `AppDir`), never a string or a hand-built path.
- `utc_suffix` is always stated: True keeps every run's file apart (`_2026-12-29T143045Z` before the
  extension, UTC); False means this name is the latest result and replaces the one before.
- A save is whole or not at all: it is written beside its target and moved into place.
- What cannot be read, parsed or written is a FileError naming the file.

Only JSON and text. Excel, CSV and other formats are not here by decision; a repo that needs them carries its own.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from txo_core.errors import FileError
from txo_core.paths import ProjectPaths

log = logging.getLogger(__name__)


def utc_stamp(moment: datetime | None = None) -> str:
    """`2026-12-29T143045Z` — UTC, sortable, safe in a file name on every system."""
    return (moment or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H%M%SZ")


def with_utc_suffix(name: str, moment: datetime | None = None) -> str:
    """`report.json` -> `report_2026-12-29T143045Z.json`; a name without an extension gets it at the end."""
    path = Path(name)
    return str(path.with_name(f"{path.stem}_{utc_stamp(moment)}{path.suffix}"))


def load_text(paths: ProjectPaths, directory: StrEnum, name: str) -> str:
    path = paths.file(directory, name)
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FileError(f"No such file: {path}", fix=f"Put {name} in {directory}/, or correct the name.") from None
    except (OSError, UnicodeDecodeError) as e:
        raise FileError(f"Cannot read {path}: {type(e).__name__}: {e}") from None


def load_json(paths: ProjectPaths, directory: StrEnum, name: str) -> Any:
    text = load_text(paths, directory, name)
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise FileError(f"Invalid JSON in {paths.file(directory, name)} at line {e.lineno}, column {e.colno}: {e.msg}",
                        fix="Correct the file at that line; a JSON checker shows the exact place.") from None


def save_text(paths: ProjectPaths, directory: StrEnum, name: str, text: str, *, utc_suffix: bool) -> Path:
    """Write `text` (UTF-8) and return the path written."""
    target = paths.file(directory, with_utc_suffix(name) if utc_suffix else name)
    temporary = target.with_name(f".{target.name}.part")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, target)
    except OSError as e:
        temporary.unlink(missing_ok=True)
        raise FileError(f"Cannot write {target}: {type(e).__name__}: {e}") from None
    log.info("Saved %s", target.relative_to(paths.root))
    return target


def save_json(paths: ProjectPaths, directory: StrEnum, name: str, data: Any, *, utc_suffix: bool) -> Path:
    """Write `data` as JSON (UTF-8, two-space indent, keys in their own order) and return the path written."""
    try:
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    except (TypeError, ValueError) as e:
        raise FileError(f"{name}: the data cannot be written as JSON: {e}",
                        fix="Convert dates, decimals and objects to strings or numbers before saving.") from None
    return save_text(paths, directory, name, text, utc_suffix=utc_suffix)
