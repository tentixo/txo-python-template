"""Build the API client for the `example` endpoint from configuration — nothing about its behaviour is written here.

Where it calls comes from `endpoints.example` in {org}-{env}-config.json; how it behaves (timeouts, retries,
backoff, jitter, rate limit) from `script-behavior` in global-config.json: the base, plus `apis.example` if
this API differs. The key comes from the secrets file.
"""

from __future__ import annotations

from typing import Any

from txo_core.auth import ApiKeyAuth
from txo_core.http import ApiClient, HttpPolicy

API = "example"


def example_client(config: dict[str, Any], **client_options: Any) -> ApiClient:
    """`client_options` reach ApiClient unchanged — tests pass a transport; a script passes nothing."""
    endpoint = config["endpoints"][API]
    return ApiClient(
        endpoint["base-url"],
        target=API,
        policy=HttpPolicy.resolve(config["script-behavior"], API, known_apis=config["endpoints"]),
        auth=ApiKeyAuth(endpoint["api-key-header"], config["_example-api-key"]),
        **client_options,
    )
