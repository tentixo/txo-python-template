"""Run context: the two mandatory positional parameters org_id and env_type (ADR-B001)."""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

# Allowlist (GLOBAL-MUST-9): both values become parts of file names, so nothing else may pass.
_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


@dataclass(frozen=True)
class RunContext:
    org_id: str
    env_type: str

    @property
    def stem(self) -> str:
        """`{org}-{env}` — the prefix of every per-deployment config file."""
        return f"{self.org_id}-{self.env_type}"


def _identifier(value: str) -> str:
    if not _ID.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r}: use lowercase letters, digits and single hyphens")
    return value


def parse_args(
    description: str,
    argv: Sequence[str] | None,
    add_arguments: Callable[[argparse.ArgumentParser], None] | None,
) -> tuple[RunContext, argparse.Namespace]:
    """Parse `<org_id> <env_type> [named options...]`. Extra named options come from `add_arguments`."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("org_id", type=_identifier, help="organisation id, e.g. txo")
    parser.add_argument("env_type", type=_identifier, help="environment, e.g. test or prod")
    if add_arguments is not None:
        add_arguments(parser)
    args = parser.parse_args(argv)
    return RunContext(args.org_id, args.env_type), args
