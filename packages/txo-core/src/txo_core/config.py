"""Layered JSON configuration: hard-fail, schema-validated, no defaults in code (ADR-B002..B004, B009, B011, PS003).

Layers, lowest first — a later layer overrides an earlier one key by key (objects merge, values replace):

    config/global-config.json               repo invariants, checked in     schemas/global-config-schema.json
    config/{org}-{env}-config.json          one deployment                  schemas/org-env-config-schema.json
    config/{org}-{env}-config-secrets.json  flat secrets, gitignored        schemas/org-env-config-secrets-schema.json

The result is one plain dict (ADR-B002) with injected runtime fields:
    _org_id, _env_type          from the command line
    _<secret-key>               each secret, underscore-prefixed (GLOBAL-SHOULD-3)

Top-level keys starting with `_` in the files are human metadata (`_comment`) and are dropped at load, so an
injected key can never collide with a file key.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from txo_core.context import RunContext
from txo_core.errors import ConfigError
from txo_core.paths import Dir, ProjectPaths

GLOBAL_CONFIG = "global-config.json"
GLOBAL_SCHEMA = "global-config-schema.json"
ORG_SCHEMA = "org-env-config-schema.json"
SECRETS_SCHEMA = "org-env-config-secrets-schema.json"

_KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_MAX_REPORTED_ERRORS = 10


class _DuplicateKey(Exception):
    pass


def _refuse_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise _DuplicateKey(key)
        obj[key] = value
    return obj


def load_json(path: Path) -> Any:
    """Read a JSON file; every failure becomes a ConfigError naming the file.

    Duplicate keys are refused: the json module keeps the last one silently, which in a config or a map quietly
    changes behaviour.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        template = (path.parent / "templates").is_dir() and path.parent.name == "config"
        raise ConfigError(f"Missing mandatory file: {path}", fix=(
            f"Copy the matching *_example.json from config/templates/ to config/{path.name} and fill it in."
            if template else f"Create {path.name}, or restore it from the skeleton (txo-python-template).")) from None
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"Cannot read {path}: {type(e).__name__}: {e}") from None
    try:
        return json.loads(text, object_pairs_hook=_refuse_duplicates)
    except _DuplicateKey as e:
        raise ConfigError(f"Duplicate key {e.args[0]!r} in {path} — JSON would keep only the last one") from None
    except json.JSONDecodeError as e:
        raise ConfigError(f"Invalid JSON in {path} at line {e.lineno}, column {e.colno}: {e.msg}") from None


def validate(instance: Any, schema_path: Path, *, source: str, sensitive: bool) -> None:
    """Validate against a Draft 2020-12 schema, reporting every error (up to a limit) with its JSON path.

    `sensitive=True` reports only path and failed keyword — a schema message quotes the offending value,
    and in a secrets file that value is the secret.
    """
    schema = load_json(schema_path)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as e:
        raise ConfigError(f"Schema {schema_path.name} is itself invalid: {e.message}") from None
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    errors = sorted(validator.iter_errors(instance), key=lambda err: list(err.absolute_path))
    if not errors:
        return
    lines = []
    for err in errors[:_MAX_REPORTED_ERRORS]:
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        lines.append(f"  {where}: {'fails ' + repr(err.validator) if sensitive else err.message}")
    more = f"\n  … and {len(errors) - _MAX_REPORTED_ERRORS} more" if len(errors) > _MAX_REPORTED_ERRORS else ""
    raise ConfigError(f"{source} fails {schema_path.name}:\n" + "\n".join(lines) + more)


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any], *, where: str = "") -> dict[str, Any]:
    """Override wins per key; objects merge recursively. An object meeting a non-object is a ConfigError."""
    merged = dict(base)
    for key, value in override.items():
        path = f"{where}/{key}" if where else key
        if key in merged and isinstance(merged[key], Mapping) != isinstance(value, Mapping):
            raise ConfigError(f"Config layers disagree on the type of '{path}' (object vs value)")
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = deep_merge(merged[key], value, where=path)
        else:
            merged[key] = value
    return merged


def load_document(paths: ProjectPaths, name: str, schema: str, *, sensitive: bool) -> dict[str, Any]:
    """Load one JSON object from config/, validate it against schemas/`schema`, drop top-level `_` metadata.

    For config-like files outside the three layers, e.g. an app's own map file.
    """
    data = load_json(paths.file(Dir.CONFIG, name))
    if not isinstance(data, dict):
        raise ConfigError(f"{name}: top level must be a JSON object")
    validate(data, paths.file(Dir.SCHEMAS, schema), source=name, sensitive=sensitive)
    return {k: v for k, v in data.items() if not k.startswith("_")}


def load_config(paths: ProjectPaths, ctx: RunContext, *, secrets: bool) -> dict[str, Any]:
    """Load, validate, merge and inject. `secrets` is explicit: an API script says so (ADR-B008)."""
    config = deep_merge(
        load_document(paths, GLOBAL_CONFIG, GLOBAL_SCHEMA, sensitive=False),
        load_document(paths, f"{ctx.stem}-config.json", ORG_SCHEMA, sensitive=False),
    )
    config["_org_id"] = ctx.org_id
    config["_env_type"] = ctx.env_type
    if secrets:
        name = f"{ctx.stem}-config-secrets.json"
        for key, value in load_document(paths, name, SECRETS_SCHEMA, sensitive=True).items():
            # The schema should already enforce this; the loader does not trust a schema to keep secrets flat.
            if not _KEBAB.fullmatch(key) or not isinstance(value, str):
                raise ConfigError(f"{name}: every secret must be a kebab-case key with a string value ('{key}')")
            config[f"_{key}"] = value
    return config
