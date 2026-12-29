"""The base with overrides, the per-call timeout, the target label on the client's lines, and the parallel helper."""

from __future__ import annotations

import logging
import random
import threading

import httpx
import pytest
from test_logs import read_log
from txo_core.auth import ApiKeyAuth
from txo_core.errors import (
    ApiClientError,
    ApiNotFoundError,
    ApiRateLimitError,
    ApiServerError,
    ConfigError,
    PartialFailure,
    SecurityError,
)
from txo_core.http import ApiClient, HttpPolicy
from txo_core.logs import get_context, log_context, set_context, setup_logging
from txo_core.parallel import run_parallel

BASE = {
    "timeout-seconds": 60, "max-retries": 5, "backoff-seconds": 2, "backoff-max-seconds": 120,
    "jitter-min-factor": 1, "jitter-max-factor": 1, "requests-per-second": 1000, "burst": 1000,
}


KNOWN = ("x", "clockify", "other", "quiet-api")


def resolve(behaviour: dict, api: str, known=KNOWN) -> HttpPolicy:
    return HttpPolicy.resolve({"apis": {}, **behaviour}, api, known_apis=known)


def test_an_api_not_mentioned_gets_the_base():
    policy = resolve({"api": BASE}, "quiet-api")
    assert policy == HttpPolicy.from_config(BASE)


def test_an_override_states_only_its_difference():
    behaviour = {"api": BASE, "apis": {"clockify": {"requests-per-second": 10, "burst": 10}}}
    policy = resolve(behaviour, "clockify")
    assert (policy.requests_per_second, policy.burst) == (10, 10)
    assert policy.timeout_seconds == 60 and policy.max_retries == 5
    assert resolve(behaviour, "other") == HttpPolicy.from_config(BASE)


def test_an_incomplete_base_is_a_hard_fail_even_when_an_override_would_complete_it():
    base = {k: v for k, v in BASE.items() if k != "burst"}
    with pytest.raises(ConfigError, match="burst"):
        resolve({"api": base}, "x")
    with pytest.raises(ConfigError, match="burst"):
        resolve({"api": base, "apis": {"x": {"burst": 3}}}, "x")


def test_an_unknown_setting_in_the_base_is_a_hard_fail():
    with pytest.raises(ConfigError, match="time-out-seconds"):
        resolve({"api": {**BASE, "time-out-seconds": 5}}, "x")


@pytest.mark.parametrize("bad", [
    {"timeout-seconds": "fast"}, {"max-retries": 2.9}, {"burst": True}, {"backoff-seconds": -1},
    {"backoff-max-seconds": 0}, {"max-retries": None},
])
def test_a_setting_of_the_wrong_kind_is_a_config_error_not_a_crash(bad):
    with pytest.raises(ConfigError):
        resolve({"api": BASE, "apis": {"x": bad}}, "x")


def test_an_override_that_is_not_an_object_is_a_config_error():
    with pytest.raises(ConfigError):
        resolve({"api": BASE, "apis": {"x": None}}, "x")


def test_a_misspelled_api_name_is_a_hard_fail_not_a_quiet_base():
    with pytest.raises(ConfigError, match="clokify"):
        resolve({"api": BASE, "apis": {"clokify": {"burst": 1}}}, "clockify")
    with pytest.raises(ConfigError, match="not an API this repo declares"):
        resolve({"api": BASE}, "undeclared")


def test_the_overrides_section_must_be_there_even_when_empty():
    with pytest.raises(ConfigError, match="apis"):
        HttpPolicy.resolve({"api": BASE}, "x", known_apis=KNOWN)


def test_a_missing_base_is_a_hard_fail():
    with pytest.raises(ConfigError, match="base"):
        resolve({"apis": {"x": BASE}}, "x")


def test_a_misspelled_override_is_a_hard_fail():
    with pytest.raises(ConfigError, match="time-out-seconds"):
        resolve({"api": BASE, "apis": {"x": {"time-out-seconds": 5}}}, "x")


def test_the_resolved_behaviour_is_logged_with_its_overrides(caplog):
    with caplog.at_level(logging.INFO, logger="txo_core.http"):
        resolve({"api": BASE, "apis": {"x": {"burst": 3}}}, "x")
    assert "API behaviour for 'x'" in caplog.text
    assert "burst=3 (override)" in caplog.text and "timeout-seconds=60," in caplog.text


def make_client(handler, sleeps: list[float], target: str = "SandboxSE:Example AB", auth=None, **policy) -> ApiClient:
    return ApiClient("https://api.example/", target=target, policy=HttpPolicy.from_config({**BASE, **policy}),
                     auth=auth, transport=httpx.MockTransport(handler), sleep=sleeps.append, rng=random.Random(0))


def test_a_client_needs_its_target():
    with pytest.raises(ConfigError, match="target"):
        make_client(lambda request: httpx.Response(200), [], target="")


def test_per_call_timeout_overrides_the_policy_for_that_call_only():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={})

    client = make_client(handler, [])
    client.post_json("companies", {}, timeout_seconds=300)
    client.get_json("companies")
    assert seen == [300, 60]


def test_the_clients_own_retry_lines_carry_the_target_and_the_attempt(project):
    set_context(org_id="acme", env_type="test")
    setup_logging(project, app="demo")
    steps = [httpx.Response(503), httpx.Response(200, json={"ok": 1})]
    assert make_client(lambda request: steps.pop(0), []).get_json("x") == {"ok": 1}
    text = read_log(project)
    assert "[acme-test → SandboxSE:Example AB] GET x: HTTP 503 — retrying" in text
    assert "[acme-test → SandboxSE:Example AB attempt=2] GET" in text
    assert "target" not in get_context()  # it falls away when the call ends


def test_a_failed_call_names_its_target_after_the_context_has_ended():
    client = make_client(lambda request: httpx.Response(404), [])
    with pytest.raises(ApiNotFoundError) as info:
        client.get_json("x")
    assert info.value.target == "SandboxSE:Example AB"
    assert str(info.value).startswith("[→ SandboxSE:Example AB] GET https://api.example/x HTTP 404")


def test_jittered_backoff_never_exceeds_the_maximum_and_is_not_taken_for_a_server_wait():
    """Backoff 30, maximum 60, jitter up to 1.3: the third wait would be 120 × jitter. It is capped, not an error."""
    steps = [httpx.Response(503)] * 5 + [httpx.Response(200, json={"ok": 1})]
    sleeps: list[float] = []
    client = make_client(lambda request: steps.pop(0), sleeps, **{
        "backoff-seconds": 30, "backoff-max-seconds": 60, "jitter-min-factor": 1.1, "jitter-max-factor": 1.3})
    assert client.get_json("x") == {"ok": 1}
    assert len(sleeps) == 5 and max(sleeps) <= 60 and sleeps[-1] == 60


def test_a_server_wait_longer_than_the_policy_allows_keeps_its_own_status():
    client = make_client(lambda request: httpx.Response(503, headers={"Retry-After": "600"}), [])
    with pytest.raises(ApiRateLimitError) as info:
        client.get_json("x")
    assert info.value.status == 503 and "600s" in str(info.value)


def test_credentials_are_never_sent_to_another_host():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"next": "https://evil.example/steal"})

    client = make_client(handler, [], auth=ApiKeyAuth("X-Api-Key", "K"))
    link = client.get_json("items")["next"]  # a URL that arrived as data
    with pytest.raises(SecurityError, match="evil.example"):
        client.get_json(link)
    assert [r.url.host for r in seen] == ["api.example"]  # the second request never left
    assert client.get_json("https://api.example/items")["next"]  # the client's own host, absolute, is fine


def test_a_redirect_is_an_error_not_a_success():
    client = make_client(lambda request: httpx.Response(302, headers={"Location": "https://api.example/y"}), [])
    with pytest.raises(ApiClientError):
        client.get_json("x")


def test_parallel_workers_keep_the_run_and_never_mix_targets(project):
    """Two environments at once: every line says which run it belongs to and only its own target."""
    set_context(org_id="acme", env_type="test")
    setup_logging(project, app="demo")
    log = logging.getLogger("demo")
    together = threading.Barrier(2, timeout=5)

    def work(env: str) -> str:
        set_context(worker=env)  # set for the rest of the worker's task and never reset by the worker
        with log_context(target=env):
            together.wait()  # both workers are inside their block at the same moment
            for step in range(20):
                log.info("step %d for %s", step, env)
        return env.upper()

    outcomes = run_parallel(["env-a", "env-b"], work, max_workers=2)
    assert [(o.item, o.value, o.ok) for o in outcomes] == [("env-a", "ENV-A", True), ("env-b", "ENV-B", True)]
    lines = [line for line in read_log(project).splitlines() if "step" in line]
    assert len(lines) == 40
    for line in lines:
        env = line.rsplit(" for ", 1)[1]
        assert f"[acme-test → {env} worker={env}]" in line
    assert get_context() == {"org_id": "acme", "env_type": "test"}  # nothing a worker set leaks back to the caller


def test_a_reused_pool_thread_starts_each_item_from_the_callers_context():
    seen: list[dict] = []

    def work(n: int) -> None:
        seen.append(dict(get_context()))
        set_context(left_behind=n)

    set_context(org_id="acme")
    run_parallel([1, 2, 3], work, max_workers=1)  # one thread, three items
    assert seen == [{"org_id": "acme"}] * 3


def test_parallel_finishes_the_rest_and_then_refuses_to_pass_a_failure_by():
    def work(n: int) -> int:
        if n == 2:
            raise ValueError("two is bad")
        return n * 10

    with pytest.raises(PartialFailure, match="1 of 3 failed") as info:
        run_parallel([1, 2, 3], work, max_workers=3)
    outcomes = info.value.outcomes
    assert [o.value for o in outcomes] == [10, None, 30]  # the others finished
    assert isinstance(outcomes[1].error, ValueError) and not outcomes[1].ok


def test_parallel_with_one_worker_runs_in_order():
    order: list[int] = []
    run_parallel([1, 2, 3], order.append, max_workers=1)
    assert order == [1, 2, 3]
    with pytest.raises(ConfigError):
        run_parallel([1], order.append, max_workers=0)


def test_a_reply_that_is_not_json_or_not_the_expected_shape_is_an_api_error():
    client = make_client(lambda request: httpx.Response(200, text="<html>maintenance</html>"), [])
    with pytest.raises(ApiServerError, match="not JSON"):
        client.get_json("x")
    client = make_client(lambda request: httpx.Response(200, json={"items": []}), [])
    with pytest.raises(ApiServerError, match="array"):
        list(client.iter_pages("x", params=None, page_param="page", size_param="size", page_size=5, first_page=1))


def test_an_unreadable_retry_after_falls_back_to_our_backoff_and_says_so(caplog):
    steps = [httpx.Response(429, headers={"Retry-After": "soon"}), httpx.Response(200, json={})]
    sleeps: list[float] = []
    with caplog.at_level(logging.WARNING, logger="txo_core.http"):
        make_client(lambda request: steps.pop(0), sleeps).get_json("x")
    assert sleeps == [2] and "Unreadable Retry-After 'soon'" in caplog.text
