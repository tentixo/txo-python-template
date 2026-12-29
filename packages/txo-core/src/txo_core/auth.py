"""Authentication as httpx.Auth flows, so ApiClient stays auth-agnostic (ADR-PS004).

- ApiKeyAuth             a static key in a header (e.g. Clockify's X-Api-Key)
- ClientCredentialsAuth  OAuth 2.0 client credentials (e.g. Microsoft Entra ID for Business Central):
                         cached until shortly before expiry; one refresh-and-replay on a 401 from a cached token.
Tokens never appear in logs or error messages from this module.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Generator

import httpx

from txo_core.errors import ApiAuthError, ConfigError

log = logging.getLogger(__name__)


def entra_token_url(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"


class ApiKeyAuth(httpx.Auth):
    def __init__(self, header: str, key: str):
        if not key:
            raise ConfigError(f"Empty API key for header {header}")
        self._header, self._key = header, key

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers[self._header] = self._key
        yield request


class ClientCredentialsAuth(httpx.Auth):
    def __init__(
        self,
        *,
        token_url: str,
        client_id: str,
        client_secret: str,
        scope: str,
        timeout_seconds: float,
        refresh_skew_seconds: float,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._token_url = token_url
        self._form = {"grant_type": "client_credentials", "client_id": client_id,
                      "client_secret": client_secret, "scope": scope}
        self._timeout, self._skew = timeout_seconds, refresh_skew_seconds
        self._transport, self._clock = transport, clock
        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def _fetch(self) -> None:
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            try:
                response = client.post(self._token_url, data=self._form)
            except httpx.TransportError as e:
                raise ApiAuthError(f"token endpoint unreachable: {type(e).__name__}",
                                   method="POST", url=self._token_url) from e
        if not response.is_success:
            # The body may echo the client id; never the secret, but keep it out of the message anyway.
            raise ApiAuthError("token request refused", method="POST", url=self._token_url,
                               status=response.status_code)
        try:
            data = response.json()
            token, expires_in = data["access_token"], float(data["expires_in"])
        except (ValueError, KeyError, TypeError):
            # The reply is not quoted: a half-valid one may still hold a token.
            raise ApiAuthError("token reply is not the expected JSON (access_token, expires_in)", method="POST",
                               url=self._token_url, status=response.status_code) from None
        self._token = token
        self._expires_at = self._clock() + expires_in - self._skew
        log.info("Acquired access token from %s (valid %ss)", self._token_url, data["expires_in"])

    def _current(self) -> tuple[str, bool]:
        """Return (token, fresh) — fresh means fetched now, so a 401 is not a stale-token problem."""
        with self._lock:
            if self._token is None or self._clock() >= self._expires_at:
                self._fetch()
                return self._token or "", True
            return self._token, False

    def _invalidate(self) -> None:
        with self._lock:
            self._token = None

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        token, fresh = self._current()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401 and not fresh:
            self._invalidate()
            token, _ = self._current()
            request.headers["Authorization"] = f"Bearer {token}"
            yield request
