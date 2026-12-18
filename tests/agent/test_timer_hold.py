"""GAP-275 (2026-12-18, user "미루게"): the OS's daily timers wait while a test runs."""

from __future__ import annotations

import time
from pathlib import Path

from agent.deployer.update_hold import (
    FILE,
    HELD_TIMERS,
    IDLE_S,
    TIMER_IDLE_S,
    TIMER_MARKER,
    UpdateHold,
)


def _hold(tmp_path: Path, active: set[str], fail: str = "") -> tuple[UpdateHold, list[list[str]]]:
    calls: list[list[str]] = []

    def run(argv: list[str]) -> tuple[int, str]:
        calls.append(argv)
        if argv[1] == "is-active":
            return 3, "\n".join("active" if t in active else "inactive" for t in argv[2:])
        if argv[1] == fail:
            return 1, "Access denied"
        return 0, ""

    return UpdateHold(None, tmp_path / "deployer", run, snap=False, timers=True), calls


def test_active_timers_stop_for_the_test_and_start_after(tmp_path: Path) -> None:
    """R20261217-234929: logrotate, dpkg-db-backup and others at 00:00 made all three
    pacers late on the ProBook."""
    h, calls = _hold(tmp_path, {"logrotate.timer", "dpkg-db-backup.timer"})
    h.seen("RUNNING", 0.0)
    assert ["systemctl", "stop", "logrotate.timer", "dpkg-db-backup.timer"] in calls
    assert h.held and (tmp_path / "deployer" / TIMER_MARKER).exists()
    h.seen("RUNNING", 1.0)
    assert sum(c[1] == "stop" for c in calls) == 1  # once per test
    h.seen("IDLE", 2.0)
    h.seen("IDLE", 2.0 + TIMER_IDLE_S)
    assert calls[-1] == ["systemctl", "start", "logrotate.timer", "dpkg-db-backup.timer"]
    assert not h.held and h.error is None


def test_a_timer_someone_stopped_is_not_started(tmp_path: Path) -> None:
    h, calls = _hold(tmp_path, set())  # none active: nothing to stop, nothing to start
    h.seen("RUNNING", 0.0)
    assert h.held and not any(c[1] in ("stop", "start") for c in calls)
    h.seen("IDLE", 1.0)
    h.seen("IDLE", 1.0 + TIMER_IDLE_S)
    assert not h.held and not any(c[1] in ("stop", "start") for c in calls)


def test_a_restart_gives_back_what_was_stopped(tmp_path: Path) -> None:
    """A Deployer that died mid-test: its next start starts the timers it had stopped."""
    h, _ = _hold(tmp_path, {"man-db.timer"})
    h.seen("RUNNING", 0.0)
    again, calls = _hold(tmp_path, set())
    again.clear_leftover()
    assert calls == [["systemctl", "start", "man-db.timer"]] and not again.held


def test_a_refusal_is_said_and_tried_again(tmp_path: Path) -> None:
    h, calls = _hold(tmp_path, {"logrotate.timer"}, fail="stop")
    h.seen("RUNNING", 0.0)
    assert h.error == "systemctl stop timers: Access denied" and not h.held
    h.seen("RUNNING", 1.0)
    assert sum(c[1] == "stop" for c in calls) == 2


def test_no_systemd_no_timers(tmp_path: Path) -> None:
    assert UpdateHold(None, tmp_path, snap=False, timers=False).timer_marker is None
    assert UpdateHold(None, None, snap=False, timers=True).timer_marker is None
    assert len(set(HELD_TIMERS)) == len(HELD_TIMERS)


def test_a_run_soon_after_keeps_the_timers_held(tmp_path: Path) -> None:
    """senderPC 2026-12-18: motd-news caught up 49 s after the timers came back; updates
    come back after IDLE_S, the timers only after TIMER_IDLE_S."""
    apt = tmp_path / "apt"
    apt.mkdir()
    calls: list[list[str]] = []

    def run(argv: list[str]) -> tuple[int, str]:
        calls.append(argv)
        return (3, "active") if argv[1] == "is-active" else (0, "")

    h = UpdateHold(apt, tmp_path / "deployer", run, snap=False, timers=True)
    h.seen("RUNNING", 0.0)
    h.seen("IDLE", 1.0)
    h.seen("IDLE", 1.0 + IDLE_S)
    assert not (apt / FILE).exists() and h.held  # updates back, timers still held
    h.seen("RUNNING", 60.0)  # the next run
    assert (apt / FILE).exists() and sum(c[1] == "stop" for c in calls) == 1
    assert not any(c[1] == "start" for c in calls)
    h.seen("IDLE", 100.0)
    h.seen("IDLE", 100.0 + TIMER_IDLE_S)
    assert calls[-1][1] == "start" and not h.held


def test_the_deployer_says_each_part_back_on_by_itself(tmp_path: Path) -> None:
    """receiverPC 2026-12-18: updates came back at +5 s with no line of their own."""
    from agent.deployer.server import Deployer

    apt = tmp_path / "apt"
    apt.mkdir()
    lines: list[str] = []
    h = UpdateHold(apt, tmp_path / "deployer", lambda argv: (0, ""), snap=False, timers=True)
    d = Deployer.__new__(Deployer)
    d.update_hold = h
    d.log = lambda level, text: lines.append(text)  # type: ignore[method-assign]
    d._seen = {"state": "RUNNING"}
    d._hold_updates()
    d._seen = {"state": "IDLE"}
    d._hold_updates()
    h._idle_since = time.monotonic() - IDLE_S - 1
    d._hold_updates()
    h._idle_since = time.monotonic() - TIMER_IDLE_S - 1
    d._hold_updates()
    assert lines == [
        "ZL-SYS-005 automatic updates and daily jobs held for the test",
        "ZL-SYS-005 automatic updates back on",
        "ZL-SYS-005 daily jobs back on",
    ]
