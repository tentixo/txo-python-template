"""Logging with mandatory redaction, rotation and a context bag (ADR-B005, B006, B009; GLOBAL-MUST-8, MUST-10).

Named `logs` so it never shadows the standard library's `logging` inside the package.

    config/logging-config.json          a logging.config.dictConfig document, plus the checks below
    config/log-redaction-patterns.json  {"redaction-patterns": {"patterns": [...], "simple-patterns": [...]}}

A general logger: it knows no context field by name.
- A module asks for a logger the standard way (`logging.getLogger(__name__)`) at import. That configures
  nothing, so nothing "initiates early".
- `setup_logging(paths, app=...)` is called once by whatever starts the program. The app name is the only
  thing it needs.
- Context is a bag. `set_context(...)` adds to it for the rest of the run (the runner adds org_id and
  env_type — the "from"); `log_context(...)` adds for the length of a block (the API client adds the target of
  a call — the "to"). Whatever is in the bag when a line is logged is put on that line.
- Every record carries `app`, `context` (the bag, rendered) and, for format strings that want them by name,
  `org_id`, `env_type` and `target` ("-" when not set). So the same logger works with and without any of them.

Setup refuses (it never degrades):
- a missing, malformed or empty redaction file          -> SecurityError
- a file handler that does not rotate                   -> ConfigError
- `disable_existing_loggers` not explicitly false       -> ConfigError (it would silence every module logger
                                                           created at import time, before setup ran)
- a handler `filename` naming a field that is not set   -> ConfigError
Every handler gets the redaction and context filters. Timestamps are UTC, ISO 8601.
Handler `filename` may use {app} and any field set before setup, e.g. {org_id} and {env_type}; relative paths
resolve against the project root.
"""

from __future__ import annotations

import logging
import logging.config
import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from txo_core.config import load_json
from txo_core.errors import ConfigError, SecurityError
from txo_core.paths import Dir, ProjectPaths

LOGGING_CONFIG = "logging-config.json"
REDACTION_PATTERNS = "log-redaction-patterns.json"
_ROTATING = {"logging.handlers.RotatingFileHandler", "logging.handlers.TimedRotatingFileHandler"}
_NOT_SET = "-"
_REDACTION_KEYS = {"description", "patterns", "simple-patterns"}
# What follows one of a simple pattern's `contains` prefixes is the secret: up to a separator.
_SIMPLE_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s&;,"']+)"""
# A prefix counts only at the start of a word: `pass=` must not fire inside `bypass=`.
_WORD_START = r"(?<![A-Za-z0-9])"
# A group reference in a replacement: \1 or \g<1> or \g<name> (an escaped backslash before it is not one).
_GROUP_REF = re.compile(r"(?<!\\)(?:\\\\)*\\(?:(\d{1,2})|g<(\w+)>)")

_EMPTY: Mapping[str, Any] = MappingProxyType({})
_bag: ContextVar[Mapping[str, Any]] = ContextVar("txo_log_context", default=_EMPTY)


# The context bag ------------------------------------------------------------------------------------------------

def get_context() -> Mapping[str, Any]:
    """The bag as it is now, read-only."""
    return _bag.get()


def set_context(**fields: Any) -> None:
    """Add fields for the rest of this run (in a worker: the rest of this worker's task). None removes a field."""
    _bag.set(_merged(fields))


@contextmanager
def log_context(**fields: Any) -> Generator[None]:
    """Add fields for the length of a `with` block; they fall away when it ends, also on an error."""
    token = _bag.set(_merged(fields))
    try:
        yield
    finally:
        _bag.reset(token)


def _merged(fields: Mapping[str, Any]) -> Mapping[str, Any]:
    bag = {**_bag.get(), **fields}
    return MappingProxyType({k: v for k, v in bag.items() if v is not None})


def render_context(bag: Mapping[str, Any]) -> str:
    """`org-env → target key=value …` from whatever is set; "-" when nothing is."""
    rest = {k: v for k, v in bag.items() if k not in ("org_id", "env_type", "target")}
    origin = "-".join(str(bag[k]) for k in ("org_id", "env_type") if k in bag)
    parts = [origin] if origin else []
    if "target" in bag:
        parts.append(f"→ {bag['target']}")
    parts += [f"{k}={v}" for k, v in rest.items()]
    return " ".join(parts) or _NOT_SET


# Formatter and filters ------------------------------------------------------------------------------------------

class UTCFormatter(logging.Formatter):
    """ISO 8601 UTC timestamps with milliseconds: 2026-11-16T14:03:07.123Z."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:  # noqa: N802 — stdlib API
        moment = datetime.fromtimestamp(record.created, UTC)
        return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RedactionFilter(logging.Filter):
    """Redacts the rendered message, exception text and stack text. Patterns are data, never code."""

    def __init__(self, patterns: list[tuple[re.Pattern[str], str]]):
        super().__init__()
        if not patterns:
            raise SecurityError("No redaction patterns loaded — refusing to log unredacted")
        self._patterns = patterns

    def redact(self, text: str) -> str:
        for pattern, replacement in self._patterns:
            text = pattern.sub(replacement, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        # Render first, then redact: a secret passed as a %-argument is caught the same way as one in the text.
        try:
            rendered = record.getMessage()
        except Exception:  # a wrong %-format in the caller must not crash the caller from inside a filter
            rendered = f"{record.msg!s} (log arguments did not fit the message: {record.args!r})"
        record.msg = self.redact(rendered)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = self.redact(record.exc_text)
        if record.stack_info:
            record.stack_info = self.redact(record.stack_info)
        return True


class ContextFilter(logging.Filter):
    """Puts the app name and the context bag on every record. Runs before redaction, so the bag is redacted too."""

    def __init__(self, app: str, redaction: RedactionFilter):
        super().__init__()
        self._app = app
        self._redaction = redaction

    def filter(self, record: logging.LogRecord) -> bool:
        bag = _bag.get()
        record.app = self._app
        record.context = self._redaction.redact(render_context(bag))
        for name in ("org_id", "env_type", "target"):
            setattr(record, name, self._redaction.redact(str(bag[name])) if name in bag else _NOT_SET)
        return True


# Setup ----------------------------------------------------------------------------------------------------------

def load_redaction(paths: ProjectPaths) -> RedactionFilter:
    """Read the redaction file. Missing, malformed or empty is a SecurityError: there is no built-in set."""
    path = paths.file(Dir.CONFIG, REDACTION_PATTERNS)
    try:
        data = load_json(path)
    except ConfigError as e:
        raise SecurityError(f"Log redaction unavailable: {e}", fix=(
            f"Restore config/{REDACTION_PATTERNS} from the skeleton (txo-python-template). Logging never runs "
            f"without it, and there is no switch to turn that off.")) from None
    try:
        section = data["redaction-patterns"]
        unknown = sorted(set(section) - _REDACTION_KEYS)
        if unknown:  # a misspelled "simple-pattern" would drop a whole list of patterns without a word
            raise KeyError(f"unknown key(s) {', '.join(unknown)} in redaction-patterns")
        compiled = [_checked(re.compile(p["pattern"]), p["replacement"]) for p in section["patterns"]]
        for simple in section.get("simple-patterns", []):
            prefixes = "|".join(re.escape(prefix) for prefix in simple["contains"])
            if not prefixes:
                raise KeyError(f"simple pattern {simple['name']!r} has no 'contains'")
            replacement = simple["replacement"].replace("\\", "\\\\")
            compiled.append((re.compile(f"{_WORD_START}({prefixes}){_SIMPLE_VALUE}"), f"\\g<1>{replacement}"))
    except (KeyError, TypeError) as e:
        raise SecurityError(f"{path.name}: malformed — expected redaction-patterns.patterns[] of "
                            f"{{name, pattern, replacement}} and simple-patterns[] of "
                            f"{{name, contains[], replacement}} ({e!r})") from None
    except (re.error, IndexError) as e:
        raise SecurityError(f"{path.name}: invalid regular expression or replacement: {e}") from None
    return RedactionFilter(compiled)


def _checked(pattern: re.Pattern[str], replacement: str) -> tuple[re.Pattern[str], str]:
    """Refuse a replacement the pattern cannot fill (a bad group reference) now, not at the first matching line."""
    for number, name in _GROUP_REF.findall(replacement):
        known = int(number) <= pattern.groups if number else (
            int(name) <= pattern.groups if name.isdigit() else name in pattern.groupindex)
        if not known:
            raise IndexError(f"replacement {replacement!r} refers to group {number or name!r}, which "
                             f"{pattern.pattern!r} does not have")
    return pattern, replacement


def _check_and_resolve(cfg: dict[str, Any], paths: ProjectPaths, fields: Mapping[str, Any]) -> None:
    if cfg.get("disable_existing_loggers") is not False:
        raise ConfigError(f"{LOGGING_CONFIG}: set \"disable_existing_loggers\": false explicitly")
    if cfg.get("incremental"):
        raise ConfigError(f"{LOGGING_CONFIG}: \"incremental\" is refused — it would leave handlers without redaction")
    if not cfg.get("root", {}).get("handlers"):
        # Without a handler on the root, logging's last-resort handler prints to stderr, unredacted.
        raise ConfigError(f"{LOGGING_CONFIG}: the root logger needs at least one handler")
    for name, handler in cfg["handlers"].items():
        if "filename" not in handler:
            continue
        if handler["class"] not in _ROTATING:
            raise ConfigError(f"{LOGGING_CONFIG}: file handler '{name}' must rotate (GLOBAL-MUST-10)")
        if handler["class"] == "logging.handlers.RotatingFileHandler":
            sizes = (handler["maxBytes"], handler["backupCount"])
            if not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in sizes):
                raise ConfigError(f"{LOGGING_CONFIG}: handler '{name}' needs whole maxBytes > 0 and backupCount > 0")
        elif not (isinstance(handler.get("backupCount"), int) and handler["backupCount"] > 0):
            raise ConfigError(f"{LOGGING_CONFIG}: handler '{name}' needs backupCount > 0, or old files stay forever")
        try:
            filename = handler["filename"].format_map(fields)
        except KeyError as e:
            raise ConfigError(f"{LOGGING_CONFIG}: handler '{name}' names {{{e.args[0]}}} in its filename, "
                              f"which is not set for this run (set: {', '.join(sorted(fields))})") from None
        except (ValueError, IndexError, AttributeError) as e:
            raise ConfigError(f"{LOGGING_CONFIG}: handler '{name}' has a filename that cannot be filled: {e}") from None
        target = (paths.root / filename).resolve()
        if not target.is_relative_to(paths.root.resolve()):
            raise ConfigError(f"{LOGGING_CONFIG}: handler '{name}' would write outside the project: {filename}")
        target.parent.mkdir(parents=True, exist_ok=True)
        handler["filename"] = str(target)


def setup_logging(paths: ProjectPaths, *, app: str) -> None:
    """Configure logging for this run. Call once, before anything else logs.

    `app` names the program on every line. Context set before this call (`set_context`) may be used in a
    handler's filename; context set after it still reaches every line.
    """
    if not app:
        raise ConfigError("setup_logging needs the app's name")
    redaction = load_redaction(paths)
    raw = load_json(paths.file(Dir.CONFIG, LOGGING_CONFIG))
    if not isinstance(raw, dict):
        raise ConfigError(f"{LOGGING_CONFIG}: top level must be a JSON object")
    cfg = {k: v for k, v in raw.items() if not k.startswith("_")}
    try:
        _check_and_resolve(cfg, paths, {**_bag.get(), "app": app})
    except (KeyError, TypeError, AttributeError) as e:
        raise ConfigError(f"{LOGGING_CONFIG}: missing or malformed key ({e!r})") from None
    paths.ensure(Dir.LOGS)
    try:
        logging.config.dictConfig(cfg)
    except (ValueError, TypeError, AttributeError, ImportError) as e:
        raise ConfigError(f"{LOGGING_CONFIG}: dictConfig refused it: {e}") from None

    context = ContextFilter(app, redaction)
    loggers = [logging.getLogger()] + [logging.getLogger(n) for n in cfg.get("loggers", {})]
    handlers = list({id(h): h for lg in loggers for h in lg.handlers}.values())
    for handler in handlers:
        handler.addFilter(context)
        handler.addFilter(redaction)
    if not logging.getLogger().handlers:
        raise SecurityError(f"{LOGGING_CONFIG}: no handler on the root logger after setup — lines would go unredacted")
