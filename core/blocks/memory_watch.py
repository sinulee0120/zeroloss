"""Too little free memory on a PC during a test (docs/09-exceptions.md SYS-001).

One job: from readings of the free memory, say once a minute when it is ``low`` (below
``WARN_PCT``), almost gone (``stop``, below ``STOP_PCT``) and enough again (``ok``). The
minute's middle reading counts: a program that starts and takes the memory for a few
seconds must not end a 100-hour test.
"""

from __future__ import annotations

from statistics import median

WARN_PCT, STOP_PCT = 15.0, 5.0
JUDGE_EVERY_S = 60.0


class MemoryWatch:
    def __init__(self, every_s: float = JUDGE_EVERY_S) -> None:
        self.every_s = every_s
        self.level = "ok"
        self.free_pct: float | None = None  # what the level was judged by
        self._since: float | None = None
        self._readings: list[float] = []

    def update(self, free_pct: float | None, now: float) -> str | None:
        """One reading (None: the OS does not say). The new level when it changes."""
        if self._since is None:
            self._since = now
        if free_pct is not None:
            self._readings.append(free_pct)
        if now - self._since < self.every_s:
            return None
        got, self._readings, self._since = self._readings, [], now
        if not got:
            return None
        self.free_pct = round(median(got), 1)
        level = ("stop" if self.free_pct < STOP_PCT
                 else "low" if self.free_pct < WARN_PCT else "ok")  # fmt: skip
        before, self.level = self.level, level
        return level if level != before else None

    def reset(self) -> str | None:
        """The test ended: so does a low memory, and its readings are not the next one's."""
        before, self.level = self.level, "ok"
        self._since, self._readings = None, []
        return "ok" if before != "ok" else None
