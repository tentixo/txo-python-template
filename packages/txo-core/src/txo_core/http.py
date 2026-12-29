"""HTTP client for API-heavy code (ADR-PS004): timeouts, rate limit, retry with backoff — and no replayed writes.

Batteries included: a client is never built without its behaviour, and the behaviour is never written in code.
It comes from the `script-behavior` section of the configuration as a base with overrides:

    "script-behavior": {
      "api":  { ...all eight settings — what holds for every API this repo calls... },
      "apis": { "some-api": { ...only the settings that differ for this one... } }
    }

`HttpPolicy.resolve(section, "some-api")` merges the two. The result must be complete, and an override may
only name a known setting — otherwise ConfigError (no defaults in code, ADR-B003).

Retry rule — the one that matters most:
- Idempotent methods (GET, HEAD, OPTIONS, PUT, DELETE) retry on 429, 500, 502, 503, 504, timeouts and
  connection errors.
- Non-idempotent methods (POST, PATCH) retry ONLY on 429: the server refused before processing, so a replay is
  safe. Everything else surfaces to the caller, who decides — a timed-out POST may have succeeded, and a
  transport-level replay creates a duplicate (txo-bc-setup, 2026-08-22: a replayed company create).
- A Retry-After longer than the policy's maximum raises instead of sleeping unbounded.

Every line the client logs carries where the call went: the client's `target` label and the attempt are put
in the logging context for the length of each call (`txo_core.logs.log_context`).
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from txo_core.errors import (
    ApiAuthError,
    ApiClientError,
    ApiConnectionError,
    ApiError,
    ApiNotFoundError,
    ApiRateLimitError,
    ApiServerError,
    ApiTimeoutError,
    ConfigError,
    SecurityError,
)
from txo_core.logs import log_context

log = logging.getLogger(__name__)

IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_BODY_LIMIT = 2000
BASE_KEY = "api"
OVERRIDES_KEY = "apis"


@dataclass(frozen=True)
class HttpPolicy:
    timeout_seconds: float
    max_retries: int
    backoff_seconds: float
    backoff_max_seconds: float
    jitter_min_factor: float
    jitter_max_factor: float
    requests_per_second: float
    burst: int

    @classmethod
    def keys(cls) -> tuple[str, ...]:
        """The settings' names as written in configuration (kebab-case)."""
        return tuple(f.name.replace("_", "-") for f in fields(cls))

    @classmethod
    def from_config(cls, section: Mapping[str, Any]) -> HttpPolicy:
        """Build from one complete kebab-case section. Every key is required (KeyError → ConfigError)."""
        try:
            policy = cls(
                timeout_seconds=float(section["timeout-seconds"]),
                max_retries=int(section["max-retries"]),
                backoff_seconds=float(section["backoff-seconds"]),
                backoff_max_seconds=float(section["backoff-max-seconds"]),
                jitter_min_factor=float(section["jitter-min-factor"]),
                jitter_max_factor=float(section["jitter-max-factor"]),
                requests_per_second=float(section["requests-per-second"]),
                burst=int(section["burst"]),
            )
        except KeyError as e:
            raise ConfigError(f"HTTP policy is missing {e}", fix=(
                f"Add it to script-behavior.{BASE_KEY} in config/global-config.json. All of these are required "
                f"there: {', '.join(cls.keys())}.")) from None
        except (TypeError, ValueError) as e:
            raise ConfigError(f"HTTP policy has a setting that is not a number: {e}") from None
        for key in ("max-retries", "burst"):  # int() would quietly turn 2.9 into 2 and true into 1
            if isinstance(section[key], bool) or section[key] != int(section[key]):
                raise ConfigError(f"HTTP policy: {key} must be a whole number, not {section[key]!r}")
        if policy.backoff_seconds < 0 or policy.backoff_max_seconds <= 0:
            raise ConfigError("HTTP policy: need backoff-seconds >= 0 and backoff-max-seconds > 0")
        if not (0 < policy.jitter_min_factor <= policy.jitter_max_factor):
            raise ConfigError("HTTP policy: need 0 < jitter-min-factor <= jitter-max-factor")
        if policy.max_retries < 0 or policy.timeout_seconds <= 0:
            raise ConfigError("HTTP policy: need max-retries >= 0 and timeout-seconds > 0")
        return policy

    @classmethod
    def resolve(cls, script_behavior: Mapping[str, Any], api: str, *, known_apis: Collection[str]) -> HttpPolicy:
        """The base (`api`) with this API's overrides (`apis.<api>`) on top.

        An API that behaves like the rest is not mentioned under `apis` at all — and that is the only way a
        name may be absent. `known_apis` is every API this repo calls (the names it declares its endpoints
        under): an override for a name that is not one of them is a misspelling, and it is refused. Without
        that, `apis.clokify` would leave the `clockify` client quietly on the base.

        The resolved values, with the overrides marked, are logged once, so "why is the timeout 300 here?" is
        answered in the log.
        """
        try:
            base, overrides = script_behavior[BASE_KEY], script_behavior[OVERRIDES_KEY]
        except KeyError as e:
            raise ConfigError(f"script-behavior is missing {e} — it needs '{BASE_KEY}' (the base every API starts "
                              f"from) and '{OVERRIDES_KEY}' (the differences; {{}} when there are none)") from None
        if not isinstance(base, Mapping) or not isinstance(overrides, Mapping):
            raise ConfigError(f"script-behavior: '{BASE_KEY}' and '{OVERRIDES_KEY}' must be objects")
        if api not in known_apis:
            raise ConfigError(f"'{api}' is not an API this repo declares (declared: {', '.join(sorted(known_apis))})",
                              fix="Declare the API where this repo declares its endpoints, or correct the name.")
        strangers = sorted(set(overrides) - set(known_apis))
        if strangers:
            raise ConfigError(f"script-behavior.{OVERRIDES_KEY} names {', '.join(strangers)} — not an API this repo "
                              f"declares (declared: {', '.join(sorted(known_apis))}). A misspelled name would "
                              f"leave its API on the base without a word",
                              fix=f"Spell each name under script-behavior.{OVERRIDES_KEY} as it is declared.")
        override = overrides.get(api, {})  # absent = behaves like the rest; checked above that it is not a typo
        if not isinstance(override, Mapping):
            raise ConfigError(f"script-behavior.{OVERRIDES_KEY}.{api} must be an object of settings")
        for where, section in ((BASE_KEY, base), (f"{OVERRIDES_KEY}.{api}", override)):
            unknown = sorted(set(section) - set(cls.keys()))
            if unknown:
                raise ConfigError(f"script-behavior.{where} names unknown settings: {', '.join(unknown)}")
        cls.from_config(base)  # the base must be complete by itself: an override states a difference, never a gap
        policy = cls.from_config({**base, **override})
        resolved = {key: {**base, **override}[key] for key in cls.keys()}
        log.info("API behaviour for '%s': %s", api, ", ".join(
            f"{key}={value}{' (override)' if key in override else ''}" for key, value in resolved.items()))
        return policy


class RateLimiter:
    """Token bucket: `rate` requests per second, bursts up to `burst`. Thread-safe."""

    def __init__(self, rate: float, burst: int, *, clock: Callable[[], float], sleep: Callable[[float], None]):
        if rate <= 0 or burst < 1:
            raise ConfigError("Rate limit needs requests-per-second > 0 and burst >= 1")
        self._rate, self._burst = rate, float(burst)
        self._clock, self._sleep = clock, sleep
        self._tokens, self._last = self._burst, clock()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
            self._last = now
            if self._tokens < 1:
                self._sleep((1 - self._tokens) / self._rate)
                self._tokens, self._last = 1.0, self._clock()
            self._tokens -= 1


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds the server asks us to wait, or None when it does not say. An API's reply is the one place a
    soft fail is allowed — and it is never a silent one: a Retry-After we cannot read is logged."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError):
            log.warning("Unreadable Retry-After %r — using our own backoff", value)
            return None


def _json(response: httpx.Response, method: str, target: str) -> Any:
    """The reply's JSON. A 2xx whose body is not JSON is the server's fault, reported as one — not a crash."""
    try:
        return response.json()
    except ValueError:
        raise ApiServerError("reply is not JSON", method=method, url=str(response.request.url),
                             status=response.status_code, body=response.text[:_BODY_LIMIT], target=target) from None


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


def _error_for(response: httpx.Response, method: str, target: str) -> ApiError:
    status, url = response.status_code, str(response.request.url)
    body = response.text[:_BODY_LIMIT]
    kind: type[ApiError]
    if status == 429:
        kind = ApiRateLimitError
    elif status in (401, 403):
        kind = ApiAuthError
    elif status == 404:
        kind = ApiNotFoundError
    elif status >= 500:
        kind = ApiServerError
    else:
        kind = ApiClientError  # also a 3xx: redirects are not followed, so one is a wrong URL, not a success
    return kind(response.reason_phrase or "error", method=method, url=url, status=status, body=body, target=target)


class ApiClient:
    """One base URL, one auth, one policy, one target label. Use as a context manager or call close().

    `target` says where this client's calls go, in the words a reader of the log needs — an API's name, or
    for Business Central the environment and company (`SandboxSE:Example AB`). It is on every line logged
    during a call, the client's own retry lines included.
    """

    def __init__(
        self,
        base_url: str,
        *,
        target: str,
        policy: HttpPolicy,
        auth: httpx.Auth | None,
        headers: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ):
        if not target:
            raise ConfigError("ApiClient needs a target label — where its calls go, for the log")
        self._target = target
        self._origin = _origin(httpx.URL(base_url))
        self._policy = policy
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._limiter = RateLimiter(policy.requests_per_second, policy.burst, clock=clock, sleep=sleep)
        self._client = httpx.Client(
            base_url=base_url,
            auth=auth,
            headers={"Accept": "application/json", **(headers or {})},
            timeout=httpx.Timeout(policy.timeout_seconds),
            transport=transport,
        )

    def __enter__(self) -> ApiClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _backoff(self, attempt: int) -> float:
        """Our own wait: exponential, jittered, and never above backoff-max-seconds — the jitter included."""
        jitter = self._rng.uniform(self._policy.jitter_min_factor, self._policy.jitter_max_factor)
        return min(self._policy.backoff_max_seconds, self._policy.backoff_seconds * 2**attempt * jitter)

    def _wait(self, delay: float, *, method: str, url: str, reason: str) -> None:
        log.warning("%s %s: %s — retrying in %.1fs", method, url, reason, delay)
        self._sleep(delay)

    def _server_wait(self, response: httpx.Response, method: str) -> float | None:
        """The wait the server asks for (Retry-After). One longer than the policy allows is an error, not a sleep."""
        delay = _retry_after(response)
        if delay is not None and delay > self._policy.backoff_max_seconds:
            raise ApiRateLimitError(
                f"server asks to wait {delay:.0f}s, policy allows {self._policy.backoff_max_seconds:.0f}s",
                method=method, url=str(response.request.url), status=response.status_code, target=self._target)
        return delay

    def _check_origin(self, url: str) -> None:
        """Refuse to send this client's credentials anywhere but its own base URL's host.

        An absolute URL reaches here from data — a next-page link in a response, a resource name in a config
        file. httpx would send the auth header along with it.
        """
        target = httpx.URL(url)
        if target.is_absolute_url and _origin(target) != self._origin:
            raise SecurityError(f"Refusing to call {target.host}: this client's credentials belong to "
                                f"{self._origin[1]} only")

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
        timeout_seconds: float | None = None,
    ) -> httpx.Response:
        """Send with the retry rule above. Returns a 2xx/3xx response or raises an ApiError subclass.

        `timeout_seconds` overrides the policy's timeout for this one call — for the one slow operation
        (creating a company), read from configuration by the caller.
        """
        method = method.upper()
        self._check_origin(url)
        idempotent = method in IDEMPOTENT
        timeout: Any = httpx.USE_CLIENT_DEFAULT if timeout_seconds is None else httpx.Timeout(timeout_seconds)
        for attempt in range(self._policy.max_retries + 1):
            last = attempt == self._policy.max_retries
            with log_context(target=self._target, attempt=attempt + 1 if attempt else None):
                self._limiter.acquire()
                try:
                    response = self._client.request(method, url, params=params, json=json, headers=headers,
                                                    timeout=timeout)
                except httpx.TimeoutException as e:
                    if idempotent and not last:
                        self._wait(self._backoff(attempt), method=method, url=url, reason="timeout")
                        continue
                    note = "" if idempotent else " (not retried: outcome on the server is unknown)"
                    raise ApiTimeoutError(f"timed out{note}", method=method, url=url, target=self._target) from e
                except httpx.TransportError as e:
                    if idempotent and not last:
                        self._wait(self._backoff(attempt), method=method, url=url, reason=f"connection error {e!r}")
                        continue
                    raise ApiConnectionError(f"connection failed: {e!r}", method=method, url=url,
                                             target=self._target) from e

                log.debug("%s %s -> %s", method, response.request.url, response.status_code)
                if response.is_success:
                    return response
                retryable = response.status_code == 429 or (idempotent and response.status_code in RETRY_STATUS)
                if retryable and not last:
                    delay = self._server_wait(response, method)
                    self._wait(self._backoff(attempt) if delay is None else delay,
                               method=method, url=url, reason=f"HTTP {response.status_code}")
                    continue
                raise _error_for(response, method, self._target)
        raise AssertionError("unreachable")  # the loop always returns or raises

    # Convenience wrappers ---------------------------------------------------------------------------------------

    def get_json(self, url: str, *, params: Mapping[str, Any] | None = None) -> Any:
        return _json(self.request("GET", url, params=params), "GET", self._target)

    def post_json(self, url: str, payload: Any, *, timeout_seconds: float | None = None) -> Any:
        response = self.request("POST", url, json=payload, timeout_seconds=timeout_seconds)
        return _json(response, "POST", self._target) if response.content else None

    def patch_json(self, url: str, payload: Any, *, etag: str, timeout_seconds: float | None = None) -> Any:
        """PATCH with If-Match — for an API that refuses an update without the record's current ETag."""
        response = self.request("PATCH", url, json=payload, headers={"If-Match": etag},
                                timeout_seconds=timeout_seconds)
        return _json(response, "PATCH", self._target) if response.content else None

    def iter_pages(
        self, url: str, *, params: Mapping[str, Any] | None, page_param: str, size_param: str, page_size: int,
        first_page: int,
    ) -> Iterator[Any]:
        """Yield items from a page-numbered JSON array endpoint until a short page."""
        page = first_page
        while True:
            items = self.get_json(url, params={**(params or {}), page_param: page, size_param: page_size})
            if not isinstance(items, list):
                raise ApiServerError("reply is not a JSON array of items", method="GET", url=url, target=self._target)
            yield from items
            if len(items) < page_size:
                return
            page += 1
