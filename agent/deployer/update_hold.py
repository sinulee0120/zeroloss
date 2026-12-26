"""No automatic updates or reboots while a test runs (docs/09-exceptions.md SYS-005 Linux
구현, 06 4.3, 20 GAP-66).

The Deployer is root and already sees the node's state every second: while the node
is in a test it keeps one apt setting file that turns off unattended upgrades and
their automatic reboot, and removes it once the node has been idle for ``IDLE_S``.
A file left by a power cut goes at the next Deployer start. Nothing else in the
system is touched; without apt (not Debian) there is nothing to do.

Snaps too (2026-10-16, user "다 승인"): snapd refreshed a snap on the T460 46 s before
a Wi-Fi hold-and-release in a night run. While a test runs ``snap refresh --hold=SNAP_HOLD``
(bounded: a Deployer that dies cannot hold them for ever), ``--unhold`` after, only when
this hold set it; a marker file says so across a Deployer restart. A hold someone else
set is left alone.

Windows too (2026-11-28, win_update_pause.py): Windows Update paused as Settings does it,
bounded, taken off after; a pause the person set is left alone.

The OS's daily jobs too (2026-12-18, user "미루게", 20 GAP-275): at 00:00 Ubuntu's timers
ran logrotate (which restarted cups), dpkg-db-backup and others on the ProBook and the
pacers fell 6~8 ms behind on all three channels at once. While a test runs the Deployer
stops those of ``HELD_TIMERS`` that are active and starts the same ones after; most are
Persistent, so a missed run comes once the test is over, but only after ``TIMER_IDLE_S`` of
idle: a run started right after the last one keeps them held. A marker file lists the ones
it stopped, so a Deployer restart or a power cut gives them back at the next start.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

APT_DIR = Path("/etc/apt/apt.conf.d")
FILE = "99zeroloss-test-hold"
IDLE_S = 5.0
TEXT = """// ZeroLoss: a test is running on this PC (docs/09-exceptions.md SYS-005).
// The ZeroLoss Deployer removes this file when the test ends.
Unattended-Upgrade::Automatic-Reboot "false";
APT::Periodic::Unattended-Upgrade "0";
"""
TEST_RUNNING = ("STARTING", "RUNNING", "STOPPING", "FAULT")
SNAP_HOLD = "210h"  # longer than the longest test (200 h), then snapd goes on by itself
SNAP_MARKER = "snap-held"
TIMER_MARKER = "timers-held"
# senderPC 2026-12-18 (R20261218-012506): a Persistent timer started again catches up its
# missed job within about a minute (motd-news 49 s after); timers come back only after
# this long idle, so a run started soon after the last one does not meet that job
TIMER_IDLE_S = 300.0
RETRY_S = 60.0  # as user_timers.py: a refusal is not tried again every second
# Ubuntu's daily and weekly system jobs (GAP-275); one that is not there reads "inactive"
HELD_TIMERS = (
    "logrotate.timer", "dpkg-db-backup.timer", "man-db.timer", "anacron.timer", "apt-daily.timer",
    "apt-daily-upgrade.timer", "fstrim.timer", "e2scrub_all.timer", "motd-news.timer",
    "update-notifier-download.timer", "update-notifier-motd.timer", "fwupd-refresh.timer",
    "plocate-updatedb.timer", "sysstat-summary.timer", "systemd-tmpfiles-clean.timer",
)  # fmt: skip

Run = Callable[[list[str]], tuple[int, str]]


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


class UpdateHold:
    def __init__(self, apt_dir: Path | None = APT_DIR, state_dir: Path | None = None,
                 run: Run = _run, snap: bool | None = None,
                 win_pause: Any = None, timers: bool | None = None) -> None:  # fmt: skip
        self.path = apt_dir / FILE if apt_dir is not None and apt_dir.is_dir() else None
        self._idle_since: float | None = None
        self._errors: dict[str, str] = {}  # part -> why it is not as it should be
        self._run = run
        has_snap = shutil.which("snap") is not None if snap is None else snap
        self.marker = state_dir / SNAP_MARKER if state_dir is not None and has_snap else None
        self.win = win_pause  # WindowsUpdatePause on a Windows node, else None
        has_systemd = shutil.which("systemctl") is not None if timers is None else timers
        self.timer_marker = (state_dir / TIMER_MARKER
                             if state_dir is not None and has_systemd else None)  # fmt: skip
        self._timers_failed_at: float | None = None
        self._snap_at = 0.0  # the next try of a snap refresh --unhold that was refused

    @property
    def error(self) -> str | None:
        """What went wrong and still is. GAP-302: one text for all parts kept the timers'
        after they were held, and the snaps' wiped it."""
        return "; ".join(self._errors.values()) or None

    def _is(self, part: str, why: str | None) -> bool:
        """Note one part's result; True when it worked."""
        if why:
            self._errors[part] = why
        else:
            self._errors.pop(part, None)
        return not why

    @property
    def held(self) -> bool:
        return self.updates_held or self.timers_held

    @property
    def updates_held(self) -> bool:
        apt = self.path is not None and self.path.exists()
        return apt or (self.win is not None and self.win.paused)

    @property
    def timers_held(self) -> bool:
        return self.timer_marker is not None and self.timer_marker.exists()

    def clear_leftover(self) -> None:
        """Deployer start: a file from before (power cut) goes; a running test puts it
        back within a second."""
        self._write(False)
        self._timers(False)

    def seen(self, state: str | None, now: float | None = None) -> None:
        """The node's state from the watch (None = not answering: keep as it is)."""
        now = time.monotonic() if now is None else now
        if state is None:
            return
        if state in TEST_RUNNING:
            self._idle_since = None
            if not self.updates_held:
                self._write(True)
            if not self.timers_held:
                self._try_timers(True, now)
            return
        if self._idle_since is None:
            self._idle_since = now
        if now - self._idle_since >= IDLE_S:
            if self.updates_held:
                self._write(False)
            elif self.marker is not None and self.marker.exists() and now >= self._snap_at:
                self._snap_at = now + RETRY_S  # refused before: snaps stayed held for 210 h
                self._snap(False)
        if self.timers_held and now - self._idle_since >= TIMER_IDLE_S:
            self._try_timers(False, now)

    def _try_timers(self, on: bool, now: float) -> None:
        """GAP-298: a refusal is tried again after ``RETRY_S``; it was every second, each
        time stopping and starting the timers systemd did let go."""
        if self._timers_failed_at is None or now - self._timers_failed_at >= RETRY_S:
            self._timers_failed_at = None if self._timers(on) else now

    def _write(self, on: bool) -> None:
        self._apt(on)
        self._snap(on)
        if self.win is not None:
            self._is("windows", self.win.set(on))

    def _apt(self, on: bool) -> None:
        if self.path is None:
            return
        try:
            if on:
                tmp = self.path.with_name(FILE + ".tmp")
                tmp.write_text(TEXT, encoding="utf-8")
                tmp.replace(self.path)
            else:
                self.path.unlink(missing_ok=True)
            self._is("apt", None)
        except OSError as e:
            self._is("apt", f"{self.path}: {e}")

    def _snap(self, on: bool) -> None:
        m = self.marker
        if m is None or on == m.exists():
            return
        if on:
            rc, out = self._run(["snap", "get", "system", "refresh.hold"])
            if rc == 0 and out.strip():
                return  # someone's own hold: theirs to keep and to lift
            if not self._note("snap", m, SNAP_HOLD + "\n"):  # first, as the timers' (GAP-284)
                return
            rc, out = self._run(["snap", "refresh", f"--hold={SNAP_HOLD}"])
            if not self._is("snap", f"snap refresh --hold: {out}" if rc != 0 else None):
                m.unlink(missing_ok=True)
            return
        rc, out = self._run(["snap", "refresh", "--unhold"])
        if self._is("snap", f"snap refresh --unhold: {out}" if rc != 0 else None):
            m.unlink(missing_ok=True)

    def _note(self, part: str, marker: Path, text: str) -> bool:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            tmp = marker.with_name(marker.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(marker)
        except OSError as e:
            return self._is(part, f"{marker}: {e}")
        return True

    def _timers(self, on: bool) -> bool:
        """GAP-275: the OS's own daily jobs wait until the test is over. False: refused."""
        m = self.timer_marker
        if m is None or on == m.exists():
            return True
        if on:
            rc, out = self._run(["systemctl", "is-active", *HELD_TIMERS])
            states = out.splitlines()
            if len(states) != len(HELD_TIMERS):  # no answer in time, not "none is active"
                return self._is("timers", f"systemctl is-active: {out or 'no answer'}")
            active = [t for t, st in zip(HELD_TIMERS, states, strict=False) if st == "active"]
            # GAP-284: the list first -- stopped with no list, they never came back
            if not self._note("timers", m, "".join(t + "\n" for t in active)):
                return False
            if active:
                rc, out = self._run(["systemctl", "stop", *active])
                if rc != 0:
                    if not self._start(active):  # some may have stopped
                        m.unlink(missing_ok=True)
                    # else still noted (GAP-298): started again after the test
                    return self._is("timers", f"systemctl stop timers: {out}")
            return self._is("timers", None)
        try:
            ours = [t for t in m.read_text(encoding="utf-8").split() if t in HELD_TIMERS]
        except OSError as e:
            return self._is("timers", f"{m}: {e}")
        why = self._start(ours) if ours else ""
        if not self._is("timers", f"systemctl start timers: {why}" if why else None):
            return False
        m.unlink(missing_ok=True)
        return True

    def _start(self, timers: list[str]) -> str:
        """The timers started again: "" when all that still exist run, else why not. One
        whose package went meanwhile fails the whole command though the others start: it
        was tried for ever, and no later test held any timer (GAP-298)."""
        rc, out = self._run(["systemctl", "start", *timers])
        if rc == 0:
            return ""
        rc, shown = self._run(["systemctl", "show", "-p", "Id", "-p", "LoadState", *timers])
        gone = set()
        for unit in shown.split("\n\n") if rc == 0 else []:
            told = dict(x.split("=", 1) for x in unit.splitlines() if "=" in x)
            if told.get("LoadState") in ("not-found", "masked"):
                gone.add(told.get("Id"))
        there = [t for t in timers if t not in gone]
        if len(there) == len(timers):
            return out  # refused for another reason
        rc, out = self._run(["systemctl", "start", *there]) if there else (0, "")
        return "" if rc == 0 else out
