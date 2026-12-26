"""A capture or analysis program on a test PC (docs/09-exceptions.md RCV-013).

One job: look at the running programs' names when a test begins and once a minute, and
say when a capture program runs (``start``) and when none does any more (``end``).
ZeroLoss starts none of them itself.
"""

from __future__ import annotations

from collections.abc import Callable

from core.blocks.programs import program_names

CAPTURE_PROGRAMS = frozenset({
    "wireshark", "dumpcap", "tshark", "termshark", "tcpdump", "windump", "ngrep",
    "netsniff-ng", "netmon", "nmcap",
})  # fmt: skip
LOOK_EVERY_S = 60.0


class CaptureWatch:
    def __init__(
        self, names: Callable[[], set[str]] = program_names, every_s: float = LOOK_EVERY_S
    ) -> None:
        self.names, self.every_s = names, every_s
        self.running: list[str] = []  # the ones found at the last look
        self._next: float | None = None

    def update(self, now: float) -> str | None:
        """While a test runs. ``start`` also when one more program joins the others."""
        if self._next is not None and now < self._next:
            return None
        self._next = now + self.every_s
        before, self.running = self.running, sorted(self.names() & CAPTURE_PROGRAMS)
        if set(self.running) - set(before):
            return "start"
        return "end" if before and not self.running else None

    def reset(self) -> str | None:
        """The test ended: the next one looks at once."""
        self._next = None
        before, self.running = self.running, []
        return "end" if before else None
