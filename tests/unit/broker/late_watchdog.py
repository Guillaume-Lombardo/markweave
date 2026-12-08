"""Model a dispatch watchdog that the scheduler starts only after the dispatch ends."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class ControlledClock:
    """A monotonic clock that a test moves explicitly."""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def late_watchdog(clock: ControlledClock, checked_at: float) -> type[Any]:
    """Return a ``Thread`` stand-in whose target runs at ``checked_at`` on join."""

    class LateWatchdog:
        def __init__(
            self, *, target: Callable[..., None], args: tuple[Any, ...], name: str
        ) -> None:
            del name
            self._target = target
            self._args = args

        def start(self) -> None:
            """Leave the watchdog unscheduled while the dispatch runs."""

        def join(self) -> None:
            clock.now = checked_at
            self._target(*self._args)

    return LateWatchdog
