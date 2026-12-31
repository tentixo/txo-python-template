"""Smoke tests of the skeleton itself: the checked-in config holds, and the example worker runs on it."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import httpx
import pytest
from txo_core.config import load_config
from txo_core.context import RunContext
from txo_core.http import HttpPolicy
from txo_core.paths import Dir, ProjectPaths
from txo_core.runner import run

from example_app.__main__ import APP, add_arguments, fetch, main, store

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo_copy(tmp_path: Path) -> ProjectPaths:
    """The repo's own config and schemas in a throwaway root, with the secrets file made from its template."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'copy'\n", encoding="utf-8")
    shutil.copytree(REPO / "config", tmp_path / "config")
    shutil.copytree(REPO / "schemas", tmp_path / "schemas")
    shutil.copy(REPO / "config/templates/org-env-config-secrets_example.json",
                tmp_path / "config/demo-test-config-secrets.json")
    return ProjectPaths(tmp_path)


def test_checked_in_config_loads_and_gives_a_complete_api_behaviour(repo_copy):
    config = load_config(repo_copy, RunContext("demo", "test"), secrets=True)
    policy = HttpPolicy.resolve(config["script-behavior"], "example", known_apis=config["endpoints"])
    assert policy.max_retries == 5 and policy.timeout_seconds == 60
    assert config["_example-api-key"] == "replace-me"


def test_the_examples_in_templates_fit_their_schemas(repo_copy):
    shutil.copy(REPO / "config/templates/org-env-config_example.json", repo_copy.root / "config/acme-prod-config.json")
    shutil.copy(REPO / "config/templates/org-env-config-secrets_example.json",
                repo_copy.root / "config/acme-prod-config-secrets.json")
    assert load_config(repo_copy, RunContext("acme", "prod"), secrets=True)["_org_id"] == "acme"


def test_the_worker_fetches_through_the_client_with_its_key(repo_copy):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[{"id": 1}, {"id": 2}])

    config = load_config(repo_copy, RunContext("demo", "test"), secrets=True)
    assert fetch(config, transport=httpx.MockTransport(handler)) == [{"id": 1}, {"id": 2}]
    assert seen[0].url.path == "/items" and seen[0].headers["X-Api-Key"] == "replace-me"


def test_what_was_fetched_is_kept_under_output_with_a_utc_time_in_its_name(repo_copy):
    path = store(repo_copy, "items", [{"id": 1}])
    assert path.parent == repo_copy.root / "output" and path.name.startswith("items_") and path.name.endswith("Z.json")
    assert json.loads(path.read_text(encoding="utf-8")) == [{"id": 1}]


def test_dry_run_through_the_runner_exits_zero_and_logs_to_the_named_file(repo_copy):
    code = run(main, app=APP, start=repo_copy.root, secrets=True, argv=["demo", "test", "--dry-run"],
               add_arguments=add_arguments)
    assert code == 0
    text = (repo_copy.root / "logs/example-app_demo-test.log").read_text(encoding="utf-8")
    assert "example-app [demo-test]" in text and "API behaviour for 'example'" in text
    assert "replace-me" not in text


def test_a_missing_secrets_file_is_exit_2_not_a_silent_run(repo_copy):
    (repo_copy.root / "config/demo-test-config-secrets.json").unlink()
    assert run(main, app=APP, start=repo_copy.root, secrets=True, argv=["demo", "test", "--dry-run"],
               add_arguments=add_arguments) == 2


def test_an_api_setting_removed_from_the_base_is_exit_2(repo_copy):
    path = repo_copy.root / "config/global-config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["script-behavior"]["api"]["max-retries"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert run(main, app=APP, start=repo_copy.root, secrets=True, argv=["demo", "test", "--dry-run"],
               add_arguments=add_arguments) == 2


def test_an_override_for_an_api_the_repo_does_not_declare_is_exit_2(repo_copy):
    path = repo_copy.root / "config/global-config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["script-behavior"]["apis"]["exampel"] = {"burst": 1}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert run(main, app=APP, start=repo_copy.root, secrets=True, argv=["demo", "test", "--dry-run"],
               add_arguments=add_arguments) == 2


def test_the_tracked_secrets_example_holds_placeholders_only():
    """The one secrets file git tracks. Filling it in instead of a copy would commit a secret: this goes red first."""
    example = json.loads((REPO / "config/templates/org-env-config-secrets_example.json").read_text(encoding="utf-8"))
    filled = {key: value for key, value in example.items() if not key.startswith("_") and value != "replace-me"}
    assert filled == {}, f"real values in the tracked example: {sorted(filled)} — put them in a copy, not here"


def test_every_standard_directory_comes_with_the_skeleton():
    """`Dir` and the skeleton say the same: a name in one without the other is a directory nobody can find."""
    missing = [d.value for d in Dir if not (REPO / d.value).is_dir()]
    assert missing == []


@pytest.mark.parametrize("directory", [Dir.LOGS, Dir.TMP, Dir.GENERATED_PAYLOADS])
def test_an_untracked_directory_holds_its_own_gitignore(directory):
    assert (REPO / directory.value / ".gitignore").read_text(encoding="utf-8").split() == ["*", "!.gitignore"]
