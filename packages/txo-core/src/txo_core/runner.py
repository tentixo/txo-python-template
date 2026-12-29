"""Script entrypoint (ADR-B001, PS005): parse args, set up logging, load config, run, map errors to exit codes.

The only place in txo-core that decides an exit code. It still does not exit: it returns the code, and the
script's `__main__` does `raise SystemExit(run(...))`.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from txo_core.config import load_config
from txo_core.context import RunContext, parse_args
from txo_core.errors import EXIT_CODES, ApiError, TxoError
from txo_core.logs import log_context, setup_logging
from txo_core.paths import ProjectPaths

log = logging.getLogger(__name__)

Main = Callable[[RunContext, dict[str, Any], argparse.Namespace, ProjectPaths], None]


def exit_code(error: TxoError) -> int:
    for kind, code in EXIT_CODES.items():  # most specific first
        if isinstance(error, kind):
            return code
    return 1


def run(
    main: Main,
    *,
    app: str,
    start: Path,
    secrets: bool,
    argv: Sequence[str] | None = None,
    add_arguments: Callable[[argparse.ArgumentParser], None] | None = None,
) -> int:
    """Run `main` with the standard TXO preamble.

    `app` names the program in every log line and in the log file's name. `start` is the calling script's
    path (project discovery). org_id and env_type are put in the logging context for the whole run, so every
    line on disk says which deployment it belongs to.
    """
    ctx, args = parse_args(app, argv, add_arguments)
    with log_context(org_id=ctx.org_id, env_type=ctx.env_type):
        try:
            paths = ProjectPaths.discover(start)
            setup_logging(paths, app=app)  # first, so config errors are logged through redaction
            config = load_config(paths, ctx, secrets=secrets)
            log.info("Starting %s for %s", app, ctx.stem)
            main(ctx, config, args, paths)
        except TxoError as e:
            # Before setup_logging succeeds there are no handlers; logging's last-resort handler writes to stderr.
            log.critical("%s: %s", type(e).__name__, e)  # what went wrong
            if e.fix:
                log.critical("How to fix: %s", e.fix)
            if isinstance(e, ApiError) and e.body:
                log.debug("Reply body: %s", e.body)  # to the log file only, through redaction
            return exit_code(e)
        except Exception:
            log.exception("Unexpected failure")
            return 1
        log.info("Finished %s for %s", app, ctx.stem)
        return 0
