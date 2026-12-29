"""Wait for something on the other side to finish — a long-running operation an API has only accepted.

Some APIs answer "accepted" (202) and finish later; the caller asks again until it is done. This is one small
function a script calls where it needs it. The client is not involved: a script that never waits never meets it.

    def import_status() -> dict | None:
        status = client.get_json(f"imports({import_id})")
        return status if status["state"] in ("Completed", "Failed") else None     # None = not yet

    result = wait_until(import_status, what=f"import {import_id}",
                        policy=WaitPolicy.from_config(config["script-behavior"]["wait"]))

How often to ask and how long to keep asking come from configuration. Giving up is a hard fail (WaitTimeout).
What "done" means — and whether done is a success — is the caller's: `check` returns the answer, or None.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from txo_core.errors import ConfigError, WaitTimeout
from txo_core.logs import log_context

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WaitPolicy:
    poll_seconds: float
    timeout_seconds: float

    @classmethod
    def from_config(cls, section: Mapping[str, Any]) -> WaitPolicy:
        """Build from `script-behavior.wait`. Both keys are required; neither has a default in code."""
        try:
            policy = cls(float(section["poll-seconds"]), float(section["timeout-seconds"]))
        except KeyError as e:
            raise ConfigError(f"script-behavior.wait is missing {e}") from None
        except (TypeError, ValueError) as e:
            raise ConfigError(f"script-behavior.wait has a setting that is not a number: {e}") from None
        if policy.poll_seconds <= 0 or policy.timeout_seconds < policy.poll_seconds:
            raise ConfigError("script-behavior.wait: need poll-seconds > 0 and timeout-seconds >= poll-seconds")
        return policy


def wait_until[T](
    check: Callable[[], T | None],
    *,
    what: str,
    policy: WaitPolicy,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> T:
    """Call `check()` every `poll-seconds` until it returns something other than None, and return that.

    `what` names the thing waited for, for the log and for the error. An error raised by `check` is not caught:
    a failed status call ends the wait with that error.
    """
    started = clock()
    asked = 0
    while True:
        asked += 1
        with log_context(waiting_for=what, asked=asked):
            answer = check()
            waited = clock() - started
            if answer is not None:
                log.info("Done after %.0fs: %s", waited, what)
                return answer
            if waited + policy.poll_seconds > policy.timeout_seconds:
                raise WaitTimeout(f"Gave up on {what} after {waited:.0f}s and {asked} checks "
                                  f"(timeout-seconds is {policy.timeout_seconds:.0f})")
            log.debug("Not yet: %s — asking again in %.0fs", what, policy.poll_seconds)
        sleep(policy.poll_seconds)
