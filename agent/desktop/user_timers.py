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
import threading
import time
from collections.abc import Callable
from pathlib import Path

from core.blocks.process_runner import NO_WINDOW

TEST_RUNNING = ("STARTING", "RUNNING", "STOPPING", "FAULT")  # as the Deployer's hold
IDLE_S = 300.0  # as GAP-275's system timers: a run soon after keeps them held
MARKER = "user-timers-held"
RETRY_S = 60.0  # a refused stop or start is tried again after this, not every check

STOP_S = 15.0  # Quit waits this long for a systemctl under way

Run = Callable[[list[str]], tuple[int, str]]
Tell = Callable[[str, str, str, list[str]], bool]  # code, level, text, clears -> taken


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


class UserTimerHold:
    def __init__(self, folder: Path, run: Run = _run,
                 say: Callable[[str], None] | None = None,
                 tell: Tell | None = None) -> None:  # fmt: skip
        self.marker = folder / MARKER
        self._run = run
        self._say = say or (lambda text: print(text, file=sys.stderr, flush=True))
        self._tell = tell or (lambda *_: True)  # to the user, through the node (GAP-302)
        self._told = ""  # the refusal the user knows of
        self._idle_since: float | None = None
        self._silent_since: float | None = None
        self._failed_at: float | None = None

    @property
    def held(self) -> bool:
        return self.marker.exists()

    def clear_leftover(self) -> None:
        """A marker a crash left: its timers come back now."""
        if self.held:
            self._hold(False)

    def wrong(self, text: str) -> bool:
        """A refusal: in this Desktop's log each time, once to the user. Always False."""
        self._say(f"ZL-SYS-005 user timers {text}")
        if text != self._told and self._tell("ZL-SYS-005", "warn", f"User timers {text}", []):
            self._told = text
        return False

    def _right(self, text: str) -> None:
        if self._told and self._tell("ZL-INFO", "info", f"User timers {text}", ["ZL-SYS-005"]):
            self._told = ""

    def seen(self, state: str | None, now: float | None = None) -> None:
        """The node's state (None = not known: keep as it is, but not for ever -- after
        [Shut Down All] no node answers, and held timers never came back, GAP-302)."""
        now = time.monotonic() if now is None else now
        if state is not None:
            self._silent_since = None
        elif self._silent_since is None:
            self._silent_since = now
        elif now - self._silent_since >= IDLE_S:
            state, self._idle_since = "IDLE", self._idle_since or self._silent_since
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
                return self.wrong(f"not read: {out}")
            active = [line.split()[0] for line in out.splitlines() if line.strip()]
            active = [t for t in active if t.endswith(".timer")]
            if active:
                made = self._show("Transient", active)
                if made is None:
                    return self.wrong("not held: systemd did not say which have a unit file")
                # one made by hand (systemd-run) is gone with its job once it is stopped, and
                # its name failed every later start: left running, and said (GAP-298)
                loose = [t for t in active if made.get(t) == "yes"]
                active = [t for t in active if t not in loose]
                if loose:
                    self.wrong("left running (made by hand, a stop would delete them): "
                               f"{', '.join(loose)}")  # fmt: skip
            try:  # GAP-284: the list first -- stopped with no list, they never came back
                self.marker.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.marker.with_name(MARKER + ".tmp")
                tmp.write_text("".join(t + "\n" for t in active), encoding="utf-8")
                tmp.replace(self.marker)
            except OSError as e:
                return self.wrong(f"not held: {e}")
            if active:
                rc, out = self._run(["systemctl", "--user", "stop", *active])
                if rc != 0:
                    if not self._start(active):  # some may have
                        self.marker.unlink(missing_ok=True)
                    # else still noted (GAP-298): started again after the test
                    return self.wrong(f"not stopped: {out}")
            self._say(f"ZL-SYS-005 user timers held for the test: {', '.join(active) or 'none'}")
            self._right("held for the test")
            return True
        try:
            listed = self.marker.read_text(encoding="utf-8").split()
        except OSError as e:
            return self.wrong(f"not started again: {e}")
        ours = [t for t in listed if t.endswith(".timer")]
        if ours:
            why = self._start(ours)
            if why:
                return self.wrong(f"not started again: {why}")
        self.marker.unlink(missing_ok=True)
        self._say("ZL-SYS-005 user timers back on")
        self._right("back on")
        return True

    def _start(self, timers: list[str]) -> str:
        """The timers started again: "" when all that still exist run, else why not (as the
        Deployer's hold, which uses no Core code: agent/deployer/update_hold.py, GAP-298)."""
        rc, out = self._run(["systemctl", "--user", "start", *timers])
        if rc == 0:
            return ""
        loaded = self._show("LoadState", timers) or {}
        there = [t for t in timers if loaded.get(t) not in ("not-found", "masked")]
        if len(there) == len(timers):
            return out  # refused for another reason
        rc, out = self._run(["systemctl", "--user", "start", *there]) if there else (0, "")
        return "" if rc == 0 else out

    def _show(self, prop: str, timers: list[str]) -> dict[str, str] | None:
        """{timer: its ``prop``} as systemd has it; None when it did not say."""
        rc, out = self._run(["systemctl", "--user", "show", "-p", "Id", "-p", prop, *timers])
        if rc != 0:
            return None
        got: dict[str, str] = {}
        for unit in out.split("\n\n"):
            told = dict(x.split("=", 1) for x in unit.splitlines() if "=" in x)
            if "Id" in told:
                got[told["Id"]] = told.get(prop, "")
        return got


class TimerWatch:
    """The hold on a thread of its own: systemctl may take 10 s, and Agent Desktop's screen
    thread never waits (GAP-284). ``stop`` gives held timers back (no Desktop is left to)."""

    def __init__(self, hold: UserTimerHold, state: Callable[[], str | None],
                 every_s: float = 2.0) -> None:  # fmt: skip
        self.hold = hold
        self._state = state
        self._every_s = every_s
        self._halt = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="user-timers", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _loop(self) -> None:
        told = ""
        self._safely(self.hold.clear_leftover)
        while not self._halt.wait(self._every_s):
            error = self._safely(lambda: self.hold.seen(self._state()))
            if error and error != told:
                self.hold.wrong(f"watch error, it goes on: {error}")
            told = error
        self._safely(self.hold.clear_leftover)

    @staticmethod
    def _safely(job: Callable[[], None]) -> str:
        try:
            job()
        except Exception as e:  # the watch never dies: said once, tried again
            return repr(e)
        return ""

    def stop(self) -> None:
        self._halt.set()
        self._thread.join(STOP_S)


def user_timer_hold(folder: Path, tell: Tell | None = None) -> UserTimerHold | None:
    """Only where the user session has systemd."""
    if sys.platform == "win32" or shutil.which("systemctl") is None:
        return None
    return UserTimerHold(folder, tell=tell)
