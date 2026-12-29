"""Run the same work over several items at once — e.g. one worker per Business Central environment.

Pure concurrency: no API knowledge. What it adds to a thread pool is the logging context:
- each worker starts with a copy of the caller's context, so its lines still say which run they belong to
  (a pool thread does not get that by itself);
- what a worker adds (its own target, its own fields) stays in its copy and never shows on another worker's
  lines.

One item failing never stops the others — and never passes unnoticed: when all are done and any failed,
`run_parallel` raises PartialFailure, which carries every item's Outcome. A script that means to go on after
a failure says so by catching it.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from txo_core.errors import ConfigError, PartialFailure

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Outcome[T, R]:
    item: T
    value: R | None
    error: Exception | None

    @property
    def ok(self) -> bool:
        return self.error is None


def run_parallel[T, R](items: Sequence[T], work: Callable[[T], R], *, max_workers: int) -> list[Outcome[T, R]]:
    """Call `work(item)` for every item, at most `max_workers` at a time. Outcomes come back in item order.

    Raises PartialFailure after the last item if any failed (its `.outcomes` has them all).

    `max_workers` comes from configuration (`script-behavior.parallel-workers`); 1 runs the items one by one,
    in the same way, so a script behaves the same with the switch off.
    """
    if max_workers < 1:
        raise ConfigError("run_parallel needs max_workers >= 1")

    def one(item: T) -> Outcome[T, R]:
        try:
            return Outcome(item, work(item), None)
        except Exception as e:  # reported per item; the caller decides what a failure means
            log.exception("Work failed for %r", item)
            return Outcome(item, None, e)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(contextvars.copy_context().run, one, item) for item in items]
        outcomes = [future.result() for future in futures]
    failed = [o for o in outcomes if not o.ok]
    if failed:
        raise PartialFailure(f"{len(failed)} of {len(outcomes)} failed: " + "; ".join(
            f"{o.item!r}: {type(o.error).__name__}: {o.error}" for o in failed), outcomes)
    return outcomes
