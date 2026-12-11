"""The display kept on while a ZeroLoss window runs on Windows (03 F20, 20 GAP-225).

2026-12-05 user: "앱이 켜져있으면 컴퓨터가 화면이 안꺼져야하는데 아침에 보니 또 잠겨있네" — the
Controller PC (a Modern Standby laptop) turned its screen off at 00:05 between tests,
went into standby and was locked in the morning; the node holds the display only during
a test (SYS-005, sleep_guard). Agent Desktop and the Controller window hold it for as
long as they run. A lid, the power button or a lock the person chooses is theirs.
"""

from __future__ import annotations

from collections.abc import Callable

ES_CONTINUOUS, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000002


class WinScreen:
    """Windows: the display stays on (so the PC neither blanks nor locks on idle) while
    the window runs. The hold belongs to the thread that asked, so the window's own
    (main) thread asks and gives it back at the end."""

    def __init__(self, set_state: Callable[[int], int] | None = None) -> None:
        if set_state is None:
            import ctypes

            set_state = getattr(ctypes, "windll").kernel32.SetThreadExecutionState  # noqa: B009
        self._set = set_state
        self.held = False

    def check(self) -> None:
        if not self.held:
            self.held = bool(self._set(ES_CONTINUOUS | ES_DISPLAY_REQUIRED))

    def release(self) -> None:
        if self.held:
            self._set(ES_CONTINUOUS)
        self.held = False
