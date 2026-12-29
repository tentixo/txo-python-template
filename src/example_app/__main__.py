"""Entrypoint: `uv run python -m example_app <org_id> <env_type> [--dry-run]`.

What it shows, in the order a new script needs it:
- org_id and env_type are the two mandatory arguments; they pick the config files and are on every log line;
- config is loaded in layers and checked against its schemas before anything runs;
- logging is set up once, by the runner, with redaction that cannot be switched off;
- the API client gets its behaviour from configuration and logs where each call went;
- a result is saved by directory name, with a UTC time in the file's name.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any

from txo_core.context import RunContext
from txo_core.files import save_json
from txo_core.paths import Dir, ProjectPaths
from txo_core.runner import run

from example_app.client import API, example_client

APP = "example-app"
log = logging.getLogger("example_app")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true", help="build everything, call nothing")


def fetch(config: dict[str, Any], **client_options: Any) -> Any:
    """GET the configured resource and return its JSON."""
    with example_client(config, **client_options) as client:
        return client.get_json(config["endpoints"][API]["resource"])


def store(paths: ProjectPaths, resource: str, data: Any) -> Path:
    """Keep what was fetched: output/<resource>_<UTC time>.json, one file per run."""
    return save_json(paths, Dir.OUTPUT, f"{resource}.json", data, utc_suffix=True)


def main(ctx: RunContext, config: dict[str, Any], args: argparse.Namespace, paths: ProjectPaths) -> None:
    if args.dry_run:
        example_client(config).close()
        log.info("Dry run: config, logging and the client are ready for %s — nothing was called", ctx.stem)
        return
    data = fetch(config)
    log.info("Fetched %s: %d item(s)", config["endpoints"][API]["resource"], len(data))
    store(paths, config["endpoints"][API]["resource"], data)


if __name__ == "__main__":
    raise SystemExit(run(main, app=APP, start=Path(__file__), secrets=True, add_arguments=add_arguments))
