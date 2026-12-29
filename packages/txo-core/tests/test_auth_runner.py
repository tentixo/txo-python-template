from __future__ import annotations

import logging
from pathlib import Path

import httpx
import pytest
from txo_core.auth import ApiKeyAuth, ClientCredentialsAuth
from txo_core.errors import ApiAuthError, ConfigError
from txo_core.paths import Dir
from txo_core.runner import run


def token_server(tokens: list[str], expires_in: int = 3600):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"access_token": tokens[len(calls) - 1], "expires_in": expires_in})

    return httpx.MockTransport(handler), calls


def auth(transport, now) -> ClientCredentialsAuth:
    return ClientCredentialsAuth(token_url="https://login.example/token", client_id="id", client_secret="sec",
                                 scope="s", timeout_seconds=5, refresh_skew_seconds=60, transport=transport,
                                 clock=lambda: now[0])


def api(auth_flow: httpx.Auth, statuses: list[int]) -> tuple[httpx.Client, list[httpx.Request]]:
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(statuses[len(seen) - 1])

    return httpx.Client(auth=auth_flow, transport=httpx.MockTransport(handler)), seen


def test_token_is_cached_and_refreshed_after_expiry():
    transport, calls = token_server(["t1", "t2"])
    now = [0.0]
    client, seen = api(auth(transport, now), [200, 200, 200])
    client.get("https://api.example/a")
    client.get("https://api.example/a")
    now[0] = 3600 - 60  # reaches expiry minus skew
    client.get("https://api.example/a")
    assert len(calls) == 2
    assert [r.headers["Authorization"] for r in seen] == ["Bearer t1", "Bearer t1", "Bearer t2"]


def test_401_on_cached_token_refreshes_once_and_replays():
    transport, calls = token_server(["t1", "t2"])
    client, seen = api(auth(transport, [0.0]), [200, 401, 200])
    client.get("https://api.example/a")
    assert client.get("https://api.example/a").status_code == 200
    assert len(calls) == 2 and seen[-1].headers["Authorization"] == "Bearer t2"


def test_refused_token_request_does_not_leak_secret():
    """The token endpoint echoes what it was sent; nothing of that may reach the error."""
    transport = httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error": "invalid_client", "echo": r.content.decode()}))
    client, _ = api(auth(transport, [0.0]), [200])
    with pytest.raises(ApiAuthError) as info:
        client.get("https://api.example/a")
    assert "client_secret=sec" not in f"{info.value} {info.value.body} {info.value.args}"


def test_a_token_reply_that_is_not_the_expected_json_is_an_auth_error():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"access_token": "t-secret"}))
    client, _ = api(auth(transport, [0.0]), [200])
    with pytest.raises(ApiAuthError) as info:
        client.get("https://api.example/a")
    assert "t-secret" not in str(info.value)


def test_an_identifier_with_a_trailing_newline_is_refused(project):
    with pytest.raises(SystemExit):
        run(lambda *a: None, app="demo", start=Path(project.root), secrets=False, argv=["acme\n", "test"])


def test_api_key_auth_sets_header_and_refuses_empty_key():
    client, seen = api(ApiKeyAuth("X-Api-Key", "k"), [200])
    client.get("https://api.example/a")
    assert seen[0].headers["X-Api-Key"] == "k"
    with pytest.raises(ConfigError):
        ApiKeyAuth("X-Api-Key", "")


def test_runner_happy_path_returns_zero(project):
    seen = {}

    def main(ctx, config, args, paths):
        seen["url"] = config["service"]["url"]
        logging.getLogger("demo").info("ran with Bearer secret-token")

    code = run(main, app="demo", start=project.root / "src", secrets=True, argv=["acme", "test"])
    assert code == 0 and seen["url"] == "https://acme.example"
    assert "secret-token" not in (project.root / "logs/demo.log").read_text(encoding="utf-8")


def test_runner_maps_config_error_to_exit_2(project):
    project.file(Dir.CONFIG, "acme-test-config.json").unlink()
    assert run(lambda *a: None, app="demo", start=project.root, secrets=False, argv=["acme", "test"]) == 2


def test_runner_maps_missing_redaction_to_exit_3(project):
    project.file(Dir.CONFIG, "log-redaction-patterns.json").unlink()
    assert run(lambda *a: None, app="demo", start=project.root, secrets=False, argv=["acme", "test"]) == 3


def test_runner_rejects_unsafe_org_id(project):
    with pytest.raises(SystemExit):  # argparse rejects it before anything runs
        run(lambda *a: None, app="demo", start=Path(project.root), secrets=False, argv=["../x", "test"])
