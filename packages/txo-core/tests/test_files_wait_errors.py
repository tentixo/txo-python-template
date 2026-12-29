"""files (JSON and text, the UTC suffix), paths (a repo's own directories), wait, errors that say how to fix."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from enum import StrEnum

import httpx
import pytest
from conftest import write
from test_logs import read_log
from txo_core.errors import ApiAuthError, ConfigError, FileError, WaitTimeout
from txo_core.files import load_json, load_text, save_json, save_text, utc_stamp, with_utc_suffix
from txo_core.paths import Dir
from txo_core.runner import run
from txo_core.wait import WaitPolicy, wait_until


class AppDir(StrEnum):
    """What a repo declares in its own code for a directory the core does not have."""

    PAYLOADS = "payloads"


class BadDir(StrEnum):
    ESCAPE = "../elsewhere"


# files ----------------------------------------------------------------------------------------------------------

def test_utc_suffix_goes_before_the_extension_in_the_txo_form():
    moment = datetime(2026, 12, 29, 14, 30, 45, tzinfo=UTC)
    assert utc_stamp(moment) == "2026-12-29T143045Z"
    assert with_utc_suffix("report.json", moment) == "report_2026-12-29T143045Z.json"
    assert with_utc_suffix("notes", moment) == "notes_2026-12-29T143045Z"
    assert with_utc_suffix("sub/report.tar.gz", moment) == "sub/report.tar_2026-12-29T143045Z.gz"


def test_the_stamp_is_utc_whatever_the_moments_own_zone():
    from datetime import timedelta, timezone
    stockholm = datetime(2026, 12, 29, 15, 30, 45, tzinfo=timezone(timedelta(hours=1)))
    assert utc_stamp(stockholm) == "2026-12-29T143045Z"


def test_json_round_trip_keeps_order_and_non_ascii(project):
    data = {"namn": "Mårelius", "b": 1, "a": [1, 2]}
    path = save_json(project, Dir.OUTPUT, "result.json", data, utc_suffix=False)
    assert path == project.root / "output/result.json"
    assert load_json(project, Dir.OUTPUT, "result.json") == data
    text = path.read_text(encoding="utf-8")
    assert "Mårelius" in text and text.index('"b"') < text.index('"a"') and text.endswith("}\n")


def test_with_the_suffix_every_save_is_its_own_file_and_without_it_the_latest_replaces(project):
    stamped = save_json(project, Dir.OUTPUT, "run.json", {"n": 1}, utc_suffix=True)
    assert re.fullmatch(r"run_\d{4}-\d{2}-\d{2}T\d{6}Z\.json", stamped.name)
    save_text(project, Dir.OUTPUT, "latest.txt", "one", utc_suffix=False)
    save_text(project, Dir.OUTPUT, "latest.txt", "two", utc_suffix=False)
    assert load_text(project, Dir.OUTPUT, "latest.txt") == "two"
    assert not list((project.root / "output").glob(".*.part"))  # nothing half-written is left behind


def test_the_suffix_must_be_stated(project):
    with pytest.raises(TypeError):
        save_json(project, Dir.OUTPUT, "x.json", {})  # no default: the caller says which it is


def test_what_cannot_be_read_parsed_or_written_is_a_file_error_with_a_fix(project):
    with pytest.raises(FileError, match="No such file") as info:
        load_json(project, Dir.DATA, "missing.json")
    assert "data/" in info.value.fix
    write(project.file(Dir.DATA, "broken.json"), {})
    project.file(Dir.DATA, "broken.json").write_text('{"a": ', encoding="utf-8")
    with pytest.raises(FileError, match="line 1"):
        load_json(project, Dir.DATA, "broken.json")
    with pytest.raises(FileError, match="cannot be written as JSON") as info:
        save_json(project, Dir.OUTPUT, "x.json", {"when": datetime.now(UTC)}, utc_suffix=False)
    assert "Convert" in info.value.fix
    assert not (project.root / "output/x.json").exists()


# paths: a repo's own directories -----------------------------------------------------------------------------------

def test_a_repo_adds_a_directory_in_its_own_code_and_uses_it_like_a_standard_one(project):
    path = save_json(project, AppDir.PAYLOADS, "order.json", {"id": 1}, utc_suffix=False)
    assert path == project.root / "payloads/order.json"
    assert load_json(project, AppDir.PAYLOADS, "order.json") == {"id": 1}


def test_a_bare_string_or_a_name_that_leaves_the_root_is_refused(project):
    with pytest.raises(ConfigError, match="named constant") as info:
        project.file("payloads", "order.json")
    assert "AppDir" in info.value.fix
    with pytest.raises(ConfigError, match="plain directory name"):
        project.dir(BadDir.ESCAPE)
    with pytest.raises(ConfigError, match="Refusing"):
        project.file(AppDir.PAYLOADS, "../../etc/passwd")


# wait -------------------------------------------------------------------------------------------------------------

POLICY = WaitPolicy.from_config({"poll-seconds": 5, "timeout-seconds": 20})


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_wait_returns_the_answer_as_soon_as_there_is_one():
    clock, answers = Clock(), [None, None, {"state": "Completed"}]
    result = wait_until(lambda: answers.pop(0), what="import 7", policy=POLICY, sleep=clock.sleep, clock=clock)
    assert result == {"state": "Completed"} and clock.now == 10


def test_a_falsy_answer_is_an_answer():
    assert wait_until(lambda: 0, what="count", policy=POLICY, sleep=lambda s: None) == 0


def test_wait_gives_up_as_a_hard_fail_and_never_sleeps_past_the_timeout():
    clock, asked = Clock(), []
    with pytest.raises(WaitTimeout, match="import 7") as info:
        wait_until(lambda: asked.append(1), what="import 7", policy=POLICY, sleep=clock.sleep, clock=clock)
    assert clock.now == 20 and len(asked) == 5
    assert "timeout-seconds" in info.value.fix


def test_an_error_from_the_check_ends_the_wait_with_that_error():
    def check():
        raise ApiAuthError("Unauthorized", method="GET", url="status", status=401)

    with pytest.raises(ApiAuthError):
        wait_until(check, what="import 7", policy=POLICY, sleep=lambda s: None)


@pytest.mark.parametrize("section", [
    {"poll-seconds": 5}, {"poll-seconds": 0, "timeout-seconds": 10}, {"poll-seconds": 30, "timeout-seconds": 10},
    {"poll-seconds": "often", "timeout-seconds": 10},
])
def test_the_wait_settings_are_required_and_checked(section):
    with pytest.raises(ConfigError):
        WaitPolicy.from_config(section)


# errors: what went wrong, and how to fix it --------------------------------------------------------------------

def test_every_error_class_says_how_to_fix_it():
    import txo_core.errors as errors
    classes = [c for c in vars(errors).values() if isinstance(c, type) and issubclass(c, errors.TxoError)]
    assert len(classes) >= 14
    silent = [c.__name__ for c in classes if c not in (errors.TxoError, errors.ApiError) and not c.fix]
    assert silent == []


def test_the_runner_logs_what_went_wrong_then_how_to_fix_it(project):
    project.file(Dir.CONFIG, "acme-test-config.json").unlink()
    (project.root / "config/templates").mkdir()
    assert run(lambda *a: None, app="demo", start=project.root, secrets=False, argv=["acme", "test"]) == 2
    lines = [line for line in read_log(project).splitlines() if "CRITICAL" in line]
    assert "ConfigError: Missing mandatory file" in lines[0] and "acme-test-config.json" in lines[0]
    assert "How to fix: Copy the matching *_example.json from config/templates/" in lines[1]


def test_an_api_error_reaches_the_log_with_its_fix_and_its_body_redacted(project):
    def main(ctx, config, args, paths):
        request = httpx.Request("GET", "https://api.example/x")
        response = httpx.Response(400, request=request, text="error=bad&client_secret=hunter2")
        from txo_core.http import _error_for
        raise _error_for(response, "GET", "example")

    assert run(main, app="demo", start=project.root, secrets=False, argv=["acme", "test"]) == 4
    text = read_log(project)
    assert "How to fix: The request is wrong" in text and "Reply body:" in text and "hunter2" not in text
    assert logging.getLogger().handlers  # the body went to the file through the handlers, not to a bare stderr
