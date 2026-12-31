"""Project directories (ADR-B010) with type-safe access and no path traversal.

The standard directory names are here, in `Dir`, and nowhere else. A repo that needs a directory of its own
does NOT edit this file: it declares its names the same way, in its own code —

    # src/<app>/dirs.py
    from enum import StrEnum

    class AppDir(StrEnum):
        PAYLOADS = "payloads"

— and uses them wherever a `Dir` is used: `paths.file(AppDir.PAYLOADS, "order.json")`,
`save_json(paths, AppDir.PAYLOADS, ...)`. A bare string is refused, so every directory a repo uses is named in
one of two places: here, or in its own `dirs.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePath

from txo_core.errors import ConfigError

_DIR_NAME = re.compile(r"[a-z0-9]+([_-][a-z0-9]+)*")


class Dir(StrEnum):
    """The directories every TXO Python repo has."""

    CONFIG = "config"
    SCHEMAS = "schemas"
    DATA = "data"
    FILES = "files"
    OUTPUT = "output"                          # results worth keeping — tracked in git
    GENERATED_PAYLOADS = "generated_payloads"  # what a run built to send — not tracked
    LOGS = "logs"                              # not tracked
    TMP = "tmp"                                # not tracked


@dataclass(frozen=True)
class ProjectPaths:
    """Resolves files inside the *consuming* project — never inside txo-core's own install location."""

    root: Path

    @classmethod
    def discover(cls, start: Path) -> ProjectPaths:
        """Walk up from `start` to the first directory holding both `pyproject.toml` and `config/`.

        A workspace member such as packages/txo-core has a pyproject.toml but no config/, so discovery
        passes through it to the project root.
        """
        start = start.resolve()
        for candidate in (start, *start.parents):
            if (candidate / "pyproject.toml").is_file() and (candidate / Dir.CONFIG).is_dir():
                return cls(candidate)
        raise ConfigError(f"No project root (pyproject.toml + config/) found at or above {start}",
                          fix="Run the script from inside the repo, and check that config/ exists at its root.")

    def dir(self, directory: StrEnum) -> Path:
        """The directory's path. `directory` is a `Dir` or a member of the repo's own StrEnum — never a string."""
        if not isinstance(directory, StrEnum):
            raise ConfigError(
                f"Directory given as {directory!r}, not as a named constant",
                fix="Use Dir.<NAME>, or for a directory of this repo's own add it to the repo's AppDir (StrEnum).")
        if not _DIR_NAME.fullmatch(directory.value):
            raise ConfigError(f"{type(directory).__name__}.{directory.name} = {directory.value!r} is not a plain "
                              f"directory name",
                              fix="Name one directory at the repo's root: lowercase letters, digits, - or _.")
        return self.root / directory.value

    def file(self, directory: StrEnum, name: str) -> Path:
        """Path of `name` inside `directory`. Refuses absolute names and `..` (GLOBAL-MUST-9)."""
        relative = PurePath(name)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ConfigError(f"Refusing file name outside {directory}/: {name!r}",
                              fix="Give a file name, or a path below the directory, without '..'.")
        return self.dir(directory) / relative

    def ensure(self, directory: StrEnum) -> Path:
        """Create a directory if missing and return it. The standard ones come with the skeleton; this is for a
        repo's own, and for a copy that lost an empty one."""
        path = self.dir(directory)
        path.mkdir(parents=True, exist_ok=True)
        return path
