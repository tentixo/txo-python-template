"""Exception hierarchy. Library code raises these; only `runner` turns them into exit codes.

Every error says three things: what went wrong (the message, with the name or value at fault), and — in
`fix` — how to put it right. Why it matters is in the class: a ConfigError is ours to correct before anything
runs, an ApiError came from the other side. Each class has a `fix` that holds in general; a raise site that
knows more passes its own.
"""

from __future__ import annotations


class TxoError(Exception):
    """Base for every error txo-core raises on purpose."""

    fix: str = ""

    def __init__(self, message: str, *, fix: str | None = None):
        super().__init__(message)
        if fix:
            self.fix = fix


class ConfigError(TxoError):
    """Configuration is missing, malformed or fails its schema (ADR-B003, B004, B009)."""

    fix = "Correct the file or key named above. config/templates/ holds a valid example of each deployment file."


class SecurityError(TxoError):
    """A security precondition failed, e.g. log redaction cannot be guaranteed (GLOBAL-MUST-8)."""

    fix = "Do not work around this. Restore what is named above; the skeleton (txo-python-template) holds a good copy."


class FileError(TxoError):
    """A data file could not be read or written."""

    fix = "Check the file named above: that it exists, is the kind of file expected, and can be read or written."


class WaitTimeout(TxoError):
    """Something we waited for did not finish within the time configuration allows."""

    fix = ("Check on the other side whether the operation is still running or has failed. If it is only slow, "
           "raise timeout-seconds under script-behavior.wait.")


class PartialFailure(TxoError):
    """Work run over several items failed for some of them. `outcomes` holds every item's result or error."""

    fix = ("Fix what the failed items report and run again. The items that succeeded are done; check that a rerun "
           "is safe.")

    def __init__(self, message: str, outcomes: list, *, fix: str | None = None):
        super().__init__(message, fix=fix)
        self.outcomes = outcomes


class ApiError(TxoError):
    """An HTTP call failed. Carries what is needed to diagnose it — never the request body or auth headers."""

    def __init__(self, message: str, *, method: str, url: str, status: int | None = None, body: str | None = None,
                 target: str | None = None, fix: str | None = None):
        super().__init__(message, fix=fix)
        self.method = method
        self.url = url
        self.status = status
        self.body = body
        self.target = target  # where the call went — the error is logged after the call's log context has ended

    def __str__(self) -> str:
        status = f" HTTP {self.status}" if self.status is not None else ""
        target = f"[→ {self.target}] " if self.target else ""
        return f"{target}{self.method} {self.url}{status}: {self.args[0]}"


class ApiTimeoutError(ApiError):
    """The request timed out. For a non-idempotent method the outcome on the server is unknown."""

    fix = ("Before sending it again, check on the server whether it went through. If this API is simply slow, raise "
           "timeout-seconds for it under script-behavior.apis.")


class ApiConnectionError(ApiError):
    """The connection failed before a response arrived."""

    fix = "Check base-url for this API in the deployment's config file, and that the host can be reached from here."


class ApiRateLimitError(ApiError):
    """HTTP 429 after retries were exhausted, or a Retry-After longer than the policy allows."""

    fix = ("Lower requests-per-second or burst for this API under script-behavior.apis, or raise backoff-max-seconds "
           "if waiting that long is acceptable.")


class ApiAuthError(ApiError):
    """HTTP 401 or 403."""

    fix = ("Check this deployment's secrets file: the key or client secret may be wrong or expired, or the account "
           "may lack the permission for this call.")


class ApiNotFoundError(ApiError):
    """HTTP 404."""

    fix = "Check the path and the identifiers in the URL above, and that base-url points at the environment you mean."


class ApiClientError(ApiError):
    """Any other HTTP 4xx — the request itself is wrong; retrying will not help."""

    fix = "The request is wrong, so sending it again will not help. The reply's body is in the log file (DEBUG)."


class ApiServerError(ApiError):
    """HTTP 5xx after retries were exhausted, on a method that is never retried, or a reply we cannot read."""

    fix = ("The fault is on the server's side. Try again later; if it lasts, report it to the API's owner with the "
           "time and the URL above.")


# Exit codes the runner returns, by error family. 0 = success.
EXIT_CODES: dict[type[TxoError], int] = {
    ConfigError: 2,
    SecurityError: 3,
    ApiError: 4,
    TxoError: 1,
}
