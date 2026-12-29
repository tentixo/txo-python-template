from __future__ import annotations

import pytest
from conftest import write
from txo_core.config import deep_merge, load_config
from txo_core.errors import ConfigError
from txo_core.paths import Dir, ProjectPaths


def test_layers_merge_org_over_global_and_inject_runtime(project, ctx):
    config = load_config(project, ctx, secrets=False)
    assert config["service"] == {"url": "https://acme.example", "retries": 3}
    assert config["_org_id"] == "acme" and config["_env_type"] == "test"
    assert "_comment" not in config


def test_secrets_injected_with_underscore_prefix(project, ctx):
    config = load_config(project, ctx, secrets=True)
    assert config["_api-key"] == "s3cr3t"
    assert "api-key" not in config


def test_secrets_not_required_when_not_requested(project, ctx):
    project.file(Dir.CONFIG, "acme-test-config-secrets.json").unlink()
    assert "_api-key" not in load_config(project, ctx, secrets=False)


def test_missing_org_config_is_hard_fail(project, ctx):
    project.file(Dir.CONFIG, "acme-test-config.json").unlink()
    with pytest.raises(ConfigError, match="Missing mandatory file"):
        load_config(project, ctx, secrets=False)


def test_missing_schema_is_hard_fail(project, ctx):
    project.file(Dir.SCHEMAS, "global-config-schema.json").unlink()
    with pytest.raises(ConfigError, match="Missing mandatory file"):
        load_config(project, ctx, secrets=False)


def test_schema_violation_reports_json_path(project, ctx):
    write(project.file(Dir.CONFIG, "acme-test-config.json"), {"service": {"url": 42}})
    with pytest.raises(ConfigError, match="service/url"):
        load_config(project, ctx, secrets=False)


def test_invalid_json_names_line_and_column(project, ctx):
    project.file(Dir.CONFIG, "acme-test-config.json").write_text('{"service": ', encoding="utf-8")
    with pytest.raises(ConfigError, match="line 1"):
        load_config(project, ctx, secrets=False)


def test_nested_secret_rejected_without_leaking_value(project, ctx):
    write(project.file(Dir.CONFIG, "acme-test-config-secrets.json"), {"oauth": {"client-secret": "leak-me"}})
    with pytest.raises(ConfigError) as info:
        load_config(project, ctx, secrets=True)
    assert "leak-me" not in str(info.value)


def test_type_conflict_between_layers_is_hard_fail():
    with pytest.raises(ConfigError, match="service"):
        deep_merge({"service": {"url": "x"}}, {"service": "flat"})


def test_path_traversal_refused(project):
    with pytest.raises(ConfigError, match="Refusing"):
        project.file(Dir.CONFIG, "../secrets.json")


def test_discover_skips_workspace_member_without_config(project):
    member = project.root / "packages" / "lib"
    member.mkdir(parents=True)
    (member / "pyproject.toml").write_text("", encoding="utf-8")
    assert ProjectPaths.discover(member).root == project.root
