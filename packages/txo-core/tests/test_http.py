from __future__ import annotations

import random

import httpx
import pytest
from txo_core.errors import (
    ApiNotFoundError,
    ApiRateLimitError,
    ApiServerError,
    ApiTimeoutError,
    ConfigError,
)
from txo_core.http import ApiClient, HttpPolicy, RateLimiter

POLICY = {
    "timeout-seconds": 5, "max-retries": 3, "backoff-seconds": 1, "backoff-max-seconds": 30,
    "jitter-min-factor": 1, "jitter-max-factor": 1, "requests-per-second": 1000, "burst": 1000,
}


class Script:
    """A MockTransport handler that replays a list of responses (or exceptions) and records the calls."""

    def __init__(self, *steps):
        self.steps, self.calls = list(steps), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def client(script: Script, sleeps: list[float], **policy) -> ApiClient:
    return ApiClient("https://api.example/", target="example", policy=HttpPolicy.from_config({**POLICY, **policy}),
                     auth=None, transport=httpx.MockTransport(script), sleep=sleeps.append, rng=random.Random(0))


def test_policy_requires_every_key():
    with pytest.raises(ConfigError, match="burst"):
        HttpPolicy.from_config({k: v for k, v in POLICY.items() if k != "burst"})


def test_get_retries_server_errors_with_backoff():
    script, sleeps = Script(httpx.Response(503), httpx.Response(502), httpx.Response(200, json={"ok": 1})), []
    assert client(script, sleeps).get_json("x") == {"ok": 1}
    assert len(script.calls) == 3 and sleeps == [1, 2]


def test_retry_after_is_honoured():
    script, sleeps = Script(httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=[])), []
    client(script, sleeps).get_json("x")
    assert sleeps == [7.0]


def test_retry_after_beyond_policy_raises_instead_of_sleeping():
    script, sleeps = Script(httpx.Response(429, headers={"Retry-After": "600"})), []
    with pytest.raises(ApiRateLimitError):
        client(script, sleeps).get_json("x")
    assert sleeps == []


def test_post_is_never_replayed_on_server_error():
    script, sleeps = Script(httpx.Response(503)), []
    with pytest.raises(ApiServerError):
        client(script, sleeps).post_json("x", {"a": 1})
    assert len(script.calls) == 1


def test_post_is_never_replayed_on_timeout():
    script, sleeps = Script(httpx.ReadTimeout("slow")), []
    with pytest.raises(ApiTimeoutError, match="unknown"):
        client(script, sleeps).post_json("x", {"a": 1})
    assert len(script.calls) == 1


def test_post_is_retried_on_429_because_it_was_not_processed():
    script, sleeps = Script(httpx.Response(429), httpx.Response(201, json={"id": 9})), []
    assert client(script, sleeps).post_json("x", {"a": 1}) == {"id": 9}
    assert len(script.calls) == 2


def test_get_gives_up_after_max_retries():
    script, sleeps = Script(*[httpx.Response(500)] * 3), []
    with pytest.raises(ApiServerError):
        client(script, sleeps, **{"max-retries": 2}).get_json("x")
    assert len(script.calls) == 3


def test_404_maps_to_not_found_without_retry():
    script, sleeps = Script(httpx.Response(404, text="nope")), []
    with pytest.raises(ApiNotFoundError) as info:
        client(script, sleeps).get_json("x")
    assert info.value.status == 404 and len(script.calls) == 1


def test_patch_sends_if_match():
    script, sleeps = Script(httpx.Response(200, json={})), []
    client(script, sleeps).patch_json("x", {"a": 1}, etag='W/"abc"')
    assert script.calls[0].headers["If-Match"] == 'W/"abc"'


def test_iter_pages_stops_on_short_page():
    script = Script(httpx.Response(200, json=[1, 2]), httpx.Response(200, json=[3]))
    items = client(script, []).iter_pages("x", params=None, page_param="page", size_param="page-size",
                                          page_size=2, first_page=1)
    assert list(items) == [1, 2, 3]
    assert script.calls[1].url.params["page"] == "2"


def test_rate_limiter_waits_when_bucket_is_empty():
    now, sleeps = [0.0], []
    limiter = RateLimiter(2.0, 1, clock=lambda: now[0], sleep=sleeps.append)
    limiter.acquire()
    limiter.acquire()
    assert sleeps == [0.5]
