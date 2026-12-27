"""Sliding-window rate limiter. No web framework imports.

One instance per connection, so state disappears with the socket.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable


class SlidingWindowLimiter:
    """Allow at most `limit` events per `window` seconds, for every rule.

    rules is a tuple of (limit, window_seconds) pairs. An event must fit
    all of them, so one short burst rule and one longer sustained rule can
    be combined.
    """

    def __init__(
        self,
        rules: tuple[tuple[int, float], ...],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rules = rules
        self.clock = clock
        self._hits: deque[float] = deque()
        self._longest = max(window for _, window in rules)

    def check(self) -> float:
        """Try to record one event.

        Returns 0.0 if it is allowed (and records it), otherwise the number
        of seconds to wait. Refused attempts are not recorded, so hammering
        the limiter never extends the wait.
        """
        now = self.clock()
        while self._hits and now - self._hits[0] >= self._longest:
            self._hits.popleft()

        wait = 0.0
        for limit, window in self.rules:
            recent = [t for t in self._hits if now - t < window]
            if len(recent) >= limit:
                wait = max(wait, window - (now - recent[-limit]))
        if wait > 0:
            return wait

        self._hits.append(now)
        return 0.0
