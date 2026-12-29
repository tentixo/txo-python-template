"""A throwaway TXO project per test: pyproject.toml, config/, schemas/ — the shape txo-core expects."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from txo_core.context import RunContext
from txo_core.logs import _EMPTY, _bag
from txo_core.paths import ProjectPaths

GLOBAL_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["service"],
    "patternProperties": {"^_": {}},
    "additionalProperties": False,
    "properties": {"service": {"type": "object"}},
}
ORG_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["service"],
    "patternProperties": {"^_": {}},
    "properties": {"service": {"type": "object", "properties": {"url": {"type": "string"}}}},
}
SECRETS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "propertyNames": {"pattern": "^[a-z0-9]+(-[a-z0-9]+)*$"},
    "additionalProperties": {"type": "string", "minLength": 1},
}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"f": {"()": "txo_core.logs.UTCFormatter",
                         "format": "%(asctime)s %(levelname)s %(app)s [%(context)s] %(message)s"}},
    "handlers": {"file": {"class": "logging.handlers.RotatingFileHandler", "formatter": "f",
                          "filename": "logs/{app}.log", "maxBytes": 100000,
                          "backupCount": 1, "encoding": "utf-8"}},
    "root": {"level": "DEBUG", "handlers": ["file"]},
}
REDACTION = {"redaction-patterns": {"patterns": [
    {"name": "bearer", "pattern": "Bearer\\s+[A-Za-z0-9\\-._~+/]+=*", "replacement": "Bearer [REDACTED]"},
    {"name": "kv", "pattern": "(?i)\\b(client[-_]?secret\\s*=\\s*)[^&\\s]+", "replacement": "\\1[REDACTED]"},
]}}


def write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> ProjectPaths:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    write(tmp_path / "config/global-config.json",
          {"_comment": "metadata", "service": {"url": "https://global.example", "retries": 3}})
    write(tmp_path / "config/acme-test-config.json", {"service": {"url": "https://acme.example"}})
    write(tmp_path / "config/acme-test-config-secrets.json", {"api-key": "s3cr3t"})
    write(tmp_path / "config/logging-config.json", LOGGING)
    write(tmp_path / "config/log-redaction-patterns.json", REDACTION)
    write(tmp_path / "schemas/global-config-schema.json", GLOBAL_SCHEMA)
    write(tmp_path / "schemas/org-env-config-schema.json", ORG_SCHEMA)
    write(tmp_path / "schemas/org-env-config-secrets-schema.json", SECRETS_SCHEMA)
    return ProjectPaths(tmp_path)


@pytest.fixture
def ctx() -> RunContext:
    return RunContext("acme", "test")


@pytest.fixture(autouse=True)
def reset_logging():
    """dictConfig is process-global, and so is the main thread's context bag; undo both after every test."""
    token = _bag.set(_EMPTY)
    yield
    _bag.reset(token)
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
