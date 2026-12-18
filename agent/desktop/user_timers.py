"""The user session's timers wait while a test runs (GAP-278, docs/09-exceptions.md SYS-005 ⑦).

2026-12-18 R20261218-173832 (senderPC): at 18:00:35 all three senders ran 4~7 ms late at
once; the user session's snap firmware-notifier timer had started then (plus an AppArmor
denial and a timedated activation). GAP-275 holds the system's timers from the Deployer
(root), which cannot reach a user's own (``systemctl --user``). The user: "사용자 타이머도
미루기". Agent Desktop runs in that session: while the node's test is on it stops that
session's active timers, writes which ones into ``user-timers-held``, and starts the same
ones again after ``IDLE_S`` of no test (a timer someone stopped stays stopped). A marker
left by a crash is given back at the next start. Linux only (systemd).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from core.blocks.process_runner import NO_WINDOW

TEST_RUNNING = ("STARTING", "RUNNING", "STOPPING", "FAULT")  # as the Deployer's hold
IDLE_S = 300.0  # as GAP-275's system timers: a run soon after keeps them held
MARKER = "user-timers-held"
RETRY_S = 60.0  # a refused stop or start is tried again after this, not every check

Run = Callable[[list[str]], tuple[int, str]]


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(
            argv, capture_output=True, text=True, timeout=10, check=False, creationflags=NO_WINDOW
        )
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


class UserTimerHold:
    def __init__(self, folder: Path, run: Run = _run,
                 say: Callable[[str], None] | None = None) -> None:  # fmt: skip
        self.marker = folder / MARKER
        self._run = run
        self._say = say or (lambda text: print(text, file=sys.stderr, flush=True))
        self._idle_since: float | None = None
        self._failed_at: float | None = None

    @property
    def held(self) -> bool:
        return self.marker.exists()

    def clear_leftover(self) -> None:
        """A marker a crash left: its timers come back now."""
        if self.held:
            self._hold(False)

    def seen(self, state: str | None, now: float | None = None) -> None:
        """The node's state (None = not known: keep as it is)."""
        now = time.monotonic() if now is None else now
        if state is None or (self._failed_at is not None and now - self._failed_at < RETRY_S):
            return
        self._failed_at = None
        if state in TEST_RUNNING:
            self._idle_since = None
            if not self.held and not self._hold(True):
                self._failed_at = now
            return
        if self._idle_since is None:
            self._idle_since = now
        if self.held and now - self._idle_since >= IDLE_S and not self._hold(False):
            self._failed_at = now

    def _hold(self, on: bool) -> bool:
        """Hold (``on``) or give back the timers; False when systemd refused."""
        if on:
            rc, out = self._run(["systemctl", "--user", "list-units", "--type=timer",
                                 "--state=active", "--plain", "--no-legend"])  # fmt: skip
            if rc != 0:
                self._say(f"ZL-SYS-005 user timers not read: {out}")
                return False
            active = [line.split()[0] for line in out.splitlines() if line.strip()]
            active = [t for t in active if t.endswith(".timer")]
            if active:
                rc, out = self._run(["systemctl", "--user", "stop", *active])
                if rc != 0:
                    self._say(f"ZL-SYS-005 user timers not stopped: {out}")
                    return False
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.marker.write_text("".join(t + "\n" for t in active), encoding="utf-8")
            self._say(f"ZL-SYS-005 user timers held for the test: {', '.join(active) or 'none'}")
            return True
        ours = [t for t in self.marker.read_text(encoding="utf-8").split() if t.endswith(".timer")]
        if ours:
            rc, out = self._run(["systemctl", "--user", "start", *ours])
            if rc != 0:
                self._say(f"ZL-SYS-005 user timers not started again: {out}")
                return False
        self.marker.unlink(missing_ok=True)
        self._say("ZL-SYS-005 user timers back on")
        return True


def user_timer_hold(folder: Path) -> UserTimerHold | None:
    """Only where the user session has systemd."""
    if sys.platform == "win32" or shutil.which("systemctl") is None:
        return None
    return UserTimerHold(folder)
