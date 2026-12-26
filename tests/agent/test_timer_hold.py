"""GAP-275 (2026-12-18, user "미루게"): the OS's daily timers wait while a test runs."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent.deployer import update_hold
from agent.deployer.modules import Layout
from agent.deployer.server import NODE_STOPPED, Deployer
from agent.deployer.update_hold import (
    FILE,
    HELD_TIMERS,
    IDLE_S,
    RETRY_S,
    SNAP_MARKER,
    TIMER_IDLE_S,
    TIMER_MARKER,
    UpdateHold,
)
from tests.agent.conftest import FakeAgent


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
    h.seen("RUNNING", 1.0)  # GAP-298: not every second
    assert sum(c[1] == "stop" for c in calls) == 1
    h.seen("RUNNING", RETRY_S)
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
        return (0, "active\n" * len(argv[2:])) if argv[1] == "is-active" else (0, "")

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
    apt = tmp_path / "apt"
    apt.mkdir()
    lines: list[str] = []
    h = UpdateHold(apt, tmp_path / "deployer", Systemd(), snap=False, timers=True)
    d = Deployer.__new__(Deployer)
    d.layout = Layout(tmp_path / "data", tmp_path / "modules")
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


def test_the_list_is_written_before_the_timers_stop(tmp_path: Path) -> None:
    """GAP-284: a full disk (or a crash in between) left timers stopped with no record."""
    h, calls = _hold(tmp_path, {"logrotate.timer"})
    (tmp_path / "deployer").write_text("in the way", encoding="utf-8")  # cannot be written
    h.seen("RUNNING", 0.0)
    assert h.error is not None and not any(c[1] == "stop" for c in calls)


def test_a_part_stopped_before_a_refusal_comes_back(tmp_path: Path) -> None:
    h, calls = _hold(tmp_path, {"logrotate.timer"}, fail="stop")
    h.seen("RUNNING", 0.0)
    assert calls[-1] == ["systemctl", "start", "logrotate.timer"] and not h.held


class Systemd:
    """``systemctl`` as it answers: a whole ``start`` fails for one unit that is gone, the
    others start all the same."""

    def __init__(self, *units: str) -> None:
        self.running, self.gone = set(units), set[str]()
        self.stuck = ""  # a verb it refuses
        self.calls: list[str] = []

    def __call__(self, argv: list[str]) -> tuple[int, str]:
        verb = argv[1]
        self.calls.append(verb)
        if verb == "is-active":
            said = ("active" if t in self.running else "inactive" for t in argv[2:])
            return 3, "\n".join(said)
        if verb == "show":
            units = [t for t in argv if t.endswith(".timer")]
            state = {t: "not-found" if t in self.gone else "loaded" for t in units}
            return 0, "\n\n".join(f"Id={t}\nLoadState={v}" for t, v in state.items())
        if verb == self.stuck:
            return 1, "Connection timed out"
        if verb == "stop":
            self.running -= set(argv[2:])
            return 0, ""
        self.running |= set(argv[2:]) - self.gone
        gone = self.gone & set(argv[2:])
        return (5, f"Unit {gone.pop()} not found.") if gone else (0, "")


def test_a_timer_whose_package_went_never_keeps_the_others(tmp_path: Path) -> None:
    """GAP-298: its start failed for ever, the note stayed, and no later test held any
    timer: the sender was late again at 00:00."""
    sd = Systemd("logrotate.timer", "man-db.timer")
    h = UpdateHold(None, tmp_path / "deployer", sd, snap=False, timers=True)
    h.seen("RUNNING", 0.0)
    assert h.held and not sd.running
    sd.gone = {"man-db.timer"}  # apt removed it meanwhile
    h.seen("IDLE", 1.0)
    h.seen("IDLE", 1.0 + TIMER_IDLE_S)
    assert not h.held and sd.running == {"logrotate.timer"} and h.error is None
    h.seen("RUNNING", 9999.0)
    assert h.held and not sd.running


def test_timers_that_would_not_start_again_stay_noted(tmp_path: Path) -> None:
    """GAP-298: stop refused half-way and the start after it too: the note was dropped and
    the stopped timer never came back."""
    sd = Systemd("logrotate.timer")
    h = UpdateHold(None, tmp_path / "deployer", sd, snap=False, timers=True)
    h.seen("RUNNING", 0.0)
    sd.stuck = "start"
    h.seen("IDLE", 1.0)
    for i in range(3):  # tried once a minute, not every second
        h.seen("IDLE", 1.0 + TIMER_IDLE_S + i)
    assert h.held and sd.calls.count("start") == 1
    sd.stuck = ""
    h.seen("IDLE", 1.0 + TIMER_IDLE_S + RETRY_S)
    assert not h.held and sd.running == {"logrotate.timer"}

    def half(argv: list[str]) -> tuple[int, str]:
        rc, out = sd(argv)
        return (1, "Connection timed out") if argv[1] in ("stop", "start") else (rc, out)

    h = UpdateHold(None, tmp_path / "b", half, snap=False, timers=True)
    h.seen("RUNNING", 0.0)
    assert h.held  # noted: started again after the test


def test_a_snap_hold_that_was_not_lifted_is_lifted_later(tmp_path: Path) -> None:
    """GAP-298: snapd busy at the end of a test: snaps stayed held for 210 h."""
    apt, said = tmp_path / "apt", list[str]()
    apt.mkdir()
    busy = True

    def run(argv: list[str]) -> tuple[int, str]:
        said.append(argv[-1])
        return (1, "snapd is busy") if busy and argv[-1] == "--unhold" else (0, "")

    h = UpdateHold(apt, tmp_path / "deployer", run, snap=True, timers=False)
    h.seen("RUNNING", 0.0)
    h.seen("IDLE", 1.0)
    h.seen("IDLE", 1.0 + IDLE_S)
    assert not (apt / FILE).exists() and (tmp_path / "deployer" / SNAP_MARKER).exists()
    h.seen("IDLE", 2.0 + IDLE_S)
    tried = said.count("--unhold")
    h.seen("IDLE", 3.0 + IDLE_S)  # once a minute
    assert said.count("--unhold") == tried
    busy = False
    h.seen("IDLE", 3.0 + IDLE_S + RETRY_S)
    assert not (tmp_path / "deployer" / SNAP_MARKER).exists()


def test_the_snap_hold_stays_as_long_as_the_apt_hold(tmp_path: Path) -> None:
    """GAP-298: it was lifted at the first idle second, and a test started within the next
    ``IDLE_S`` had none: its updates were "held", so the hold was not made again."""
    apt, state = tmp_path / "apt", tmp_path / "deployer"
    apt.mkdir()
    h = UpdateHold(apt, state, lambda argv: (0, ""), snap=True, timers=False)
    h.seen("RUNNING", 0.0)
    h.seen("IDLE", 1.0)
    assert (state / SNAP_MARKER).exists()
    h.seen("STARTING", 2.0)
    h.seen("RUNNING", 60.0)
    assert (apt / FILE).exists() and (state / SNAP_MARKER).exists()
    h.seen("IDLE", 61.0)
    h.seen("IDLE", 61.0 + IDLE_S)
    assert not (apt / FILE).exists() and not (state / SNAP_MARKER).exists()


def test_a_systemctl_that_does_not_answer_is_not_no_timers(tmp_path: Path) -> None:
    """GAP-302: it timed out, and an empty list was noted: held, with every timer still on."""
    sd = Systemd("logrotate.timer")
    slow = True

    def run(argv: list[str]) -> tuple[int, str]:
        return (1, "timed out after 30 seconds") if slow else sd(argv)

    h = UpdateHold(None, tmp_path / "deployer", run, snap=False, timers=True)
    h.seen("RUNNING", 0.0)
    assert not h.held and "timed out" in str(h.error)
    slow = False
    h.seen("RUNNING", RETRY_S)
    assert h.held and not sd.running


def test_a_node_stopped_for_good_gives_the_timers_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-302: [Shut Down All] within 5 minutes of a test: the watch left a node stopped on
    purpose alone, and the PC's daily jobs and updates stayed off until the next boot."""
    monkeypatch.setattr(update_hold, "TIMER_IDLE_S", 0.2)
    sd = Systemd("logrotate.timer")
    agent: Any = FakeAgent()
    state: dict[str, Any] | None = {"state": "RUNNING"}
    monkeypatch.setattr(agent, "health", lambda timeout_s=2.0: state)
    layout = Layout(tmp_path / "data", tmp_path / "modules")
    d = Deployer(layout, agent, "127.0.0.1", 0, poll_s=0.02)
    d.update_hold = UpdateHold(None, layout.deployer, sd, snap=False, timers=True)
    d.start()
    try:
        assert _until(lambda: d.update_hold.held) and not sd.running
        (layout.deployer / NODE_STOPPED).write_text("{}", encoding="utf-8")
        state = None  # it never answers again
        assert _until(lambda: not d.update_hold.held) and sd.running == {"logrotate.timer"}
    finally:
        d.stop()


def test_a_refused_hold_is_told_to_the_user_once_and_taken_back(tmp_path: Path) -> None:
    """GAP-302 (CLAUDE.md: every exception is shown): it stood only in the Deployer's log."""
    layout = Layout(tmp_path / "data", tmp_path / "modules")
    agent: Any = FakeAgent()
    d = Deployer(layout, agent, "127.0.0.1", 0, watch=False)
    sd = Systemd("logrotate.timer")
    sd.stuck = "stop"
    d.update_hold = UpdateHold(None, layout.deployer, sd, snap=False, timers=True)
    d._seen = {"state": "RUNNING"}
    try:
        for _ in range(3):
            d._hold_updates()
        assert [(n["code"], n["level"]) for n in d._unsaid] == [("ZL-SYS-005", "warn")]
        told: list[dict[str, Any]] = []

        def tell(news: dict[str, Any]) -> bool:
            told.append(news)
            return True

        agent.tell = tell
        d._tell_node()  # the node answers now
        assert "Connection timed out" in told[0]["text"] and not d._unsaid
        sd.stuck, d.update_hold._timers_failed_at = "", None
        d._hold_updates()
        assert d.update_hold.held and told[-1]["clears"] == ["ZL-SYS-005"]
    finally:
        d._server.server_close()


def _until(ok: Callable[[], bool], limit_s: float = 10.0) -> bool:
    end = time.monotonic() + limit_s
    while not ok() and time.monotonic() < end:
        time.sleep(0.02)
    return ok()
