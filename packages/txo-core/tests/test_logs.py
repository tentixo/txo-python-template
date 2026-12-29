from __future__ import annotations

import logging

import pytest
from conftest import LOGGING, REDACTION, write
from txo_core.errors import ConfigError, SecurityError
from txo_core.logs import get_context, log_context, set_context, setup_logging
from txo_core.paths import Dir


def read_log(project, name: str = "demo") -> str:
    for handler in logging.getLogger().handlers:
        handler.flush()
    return (project.root / f"logs/{name}.log").read_text(encoding="utf-8")


def test_redacts_message_args_and_exception_text(project):
    setup_logging(project, app="demo")
    log = logging.getLogger("demo")
    log.info("header Bearer abc.def.ghi and %s", "client_secret=hunter2")
    try:
        raise RuntimeError("failed with Bearer zzz")
    except RuntimeError:
        log.exception("boom")
    text = read_log(project)
    assert "abc.def.ghi" not in text and "hunter2" not in text and "zzz" not in text
    assert "Bearer [REDACTED]" in text and "client_secret=[REDACTED]" in text


def test_simple_patterns_redact_what_follows_the_prefix(project):
    write(project.file(Dir.CONFIG, "log-redaction-patterns.json"), {"redaction-patterns": {
        "patterns": REDACTION["redaction-patterns"]["patterns"],
        "simple-patterns": [{"name": "pw", "contains": ["password=", "pwd="], "replacement": "[REDACTED]"}]}})
    setup_logging(project, app="demo")
    logging.getLogger("demo").info("login password=hunter2&next=1 and pwd=topsecret; done")
    text = read_log(project)
    assert "hunter2" not in text and "topsecret" not in text
    assert "password=[REDACTED]&next=1" in text and "pwd=[REDACTED]; done" in text


def test_works_with_no_context_at_all(project):
    setup_logging(project, app="demo")
    logging.getLogger("demo").info("hello")
    line = read_log(project).strip()
    assert "demo [-] hello" in line
    assert line.split()[0].endswith("Z")


def test_run_context_is_on_every_line_and_may_name_the_file(project):
    cfg = {**LOGGING, "handlers": {"file": {**LOGGING["handlers"]["file"],
                                            "filename": "logs/{app}_{org_id}-{env_type}.log"}}}
    write(project.file(Dir.CONFIG, "logging-config.json"), cfg)
    set_context(org_id="acme", env_type="test")
    setup_logging(project, app="demo")
    logging.getLogger("demo").info("hello")
    assert "demo [acme-test] hello" in read_log(project, "demo_acme-test")


def test_filename_field_that_is_not_set_is_a_hard_fail(project):
    cfg = {**LOGGING, "handlers": {"file": {**LOGGING["handlers"]["file"], "filename": "logs/{org_id}.log"}}}
    write(project.file(Dir.CONFIG, "logging-config.json"), cfg)
    with pytest.raises(ConfigError, match="org_id"):
        setup_logging(project, app="demo")


def test_block_context_carries_the_target_and_falls_away(project):
    set_context(org_id="acme", env_type="test")
    setup_logging(project, app="demo")
    log = logging.getLogger("demo")
    with log_context(target="SandboxSE:Example AB", attempt=2):
        log.info("inside")
    log.info("outside")
    text = read_log(project)
    assert "[acme-test → SandboxSE:Example AB attempt=2] inside" in text
    assert "[acme-test] outside" in text
    assert "target" not in get_context()


def test_block_context_falls_away_on_an_error(project):
    with pytest.raises(RuntimeError), log_context(target="x"):
        raise RuntimeError("boom")
    assert get_context() == {}


def test_a_secret_in_the_context_is_redacted(project):
    setup_logging(project, app="demo")
    with log_context(target="https://api.example/?client_secret=hunter2"):
        logging.getLogger("demo").info("call")
    assert "hunter2" not in read_log(project)


def test_named_fields_exist_even_when_not_set(project):
    cfg = {**LOGGING, "formatters": {"f": {**LOGGING["formatters"]["f"],
                                           "format": "%(org_id)s|%(env_type)s|%(target)s|%(message)s"}}}
    write(project.file(Dir.CONFIG, "logging-config.json"), cfg)
    setup_logging(project, app="demo")
    logging.getLogger("demo").info("hello")
    assert "-|-|-|hello" in read_log(project)


def test_module_loggers_created_before_setup_still_log(project):
    early = logging.getLogger("txo_core.some_module")
    setup_logging(project, app="demo")
    early.warning("still here")
    assert "still here" in read_log(project)


def test_missing_redaction_file_refuses_to_start(project):
    project.file(Dir.CONFIG, "log-redaction-patterns.json").unlink()
    with pytest.raises(SecurityError):
        setup_logging(project, app="demo")


def test_empty_redaction_list_refuses_to_start(project):
    write(project.file(Dir.CONFIG, "log-redaction-patterns.json"), {"redaction-patterns": {"patterns": []}})
    with pytest.raises(SecurityError):
        setup_logging(project, app="demo")


def test_malformed_simple_pattern_refuses_to_start(project):
    write(project.file(Dir.CONFIG, "log-redaction-patterns.json"), {"redaction-patterns": {
        "patterns": REDACTION["redaction-patterns"]["patterns"], "simple-patterns": [{"name": "pw"}]}})
    with pytest.raises(SecurityError):
        setup_logging(project, app="demo")


def test_non_rotating_file_handler_rejected(project):
    cfg = {**LOGGING, "handlers": {"file": {**LOGGING["handlers"]["file"], "class": "logging.FileHandler"}}}
    write(project.file(Dir.CONFIG, "logging-config.json"), cfg)
    with pytest.raises(ConfigError, match="must rotate"):
        setup_logging(project, app="demo")


def test_disable_existing_loggers_must_be_explicit_false(project):
    write(project.file(Dir.CONFIG, "logging-config.json"), {**LOGGING, "disable_existing_loggers": True})
    with pytest.raises(ConfigError, match="disable_existing_loggers"):
        setup_logging(project, app="demo")


def test_setup_needs_the_app_name(project):
    with pytest.raises(ConfigError, match="app"):
        setup_logging(project, app="")


def test_a_config_with_no_root_handler_is_refused(project):
    """Without one, logging's last-resort handler would print to stderr, unredacted."""
    write(project.file(Dir.CONFIG, "logging-config.json"), {**LOGGING, "root": {"level": "DEBUG"}})
    with pytest.raises(ConfigError, match="root logger"):
        setup_logging(project, app="demo")


def test_an_incremental_config_is_refused(project):
    write(project.file(Dir.CONFIG, "logging-config.json"), {**LOGGING, "incremental": True})
    with pytest.raises(ConfigError, match="incremental"):
        setup_logging(project, app="demo")


def test_a_wrong_format_in_a_log_call_does_not_crash_the_caller(project):
    setup_logging(project, app="demo")
    logging.getLogger("demo").info("count %d and Bearer abc.def", "three")
    text = read_log(project)
    assert "did not fit the message" in text and "abc.def" not in text


def test_a_replacement_the_pattern_cannot_fill_is_refused_at_setup(project):
    write(project.file(Dir.CONFIG, "log-redaction-patterns.json"), {"redaction-patterns": {"patterns": [
        {"name": "bad", "pattern": "(secret=)\\S+", "replacement": "\\2[REDACTED]"}]}})
    with pytest.raises(SecurityError, match="replacement"):
        setup_logging(project, app="demo")


@pytest.mark.parametrize("filename", ["../../outside_{app}.log", "logs/{}.log"])
def test_a_log_filename_outside_the_project_or_unfillable_is_refused(project, filename):
    cfg = {**LOGGING, "handlers": {"file": {**LOGGING["handlers"]["file"], "filename": filename}}}
    write(project.file(Dir.CONFIG, "logging-config.json"), cfg)
    with pytest.raises(ConfigError):
        setup_logging(project, app="demo")


def test_a_misspelled_section_in_the_redaction_file_is_refused(project):
    """`simple-pattern` for `simple-patterns` would drop that whole list without a word."""
    write(project.file(Dir.CONFIG, "log-redaction-patterns.json"), {"redaction-patterns": {
        "patterns": REDACTION["redaction-patterns"]["patterns"],
        "simple-pattern": [{"name": "pw", "contains": ["password="], "replacement": "[REDACTED]"}]}})
    with pytest.raises(SecurityError, match="simple-pattern"):
        setup_logging(project, app="demo")
