"""GAP-278: the user session's timers wait while a test runs (user: "사용자 타이머도 미루기").

2026-12-18 R20261218-173832: at 18:00:35 all three senders ran 4~7 ms late at once when the
user session's snap firmware-notifier timer started; the Deployer's hold (GAP-275) reaches
only the system's timers.
"""

from __future__ import annotations

from pathlib import Path

from agent.desktop.user_timers import IDLE_S, RETRY_S, UserTimerHold

LISTED = "snap.firmware-updater.firmware-notifier.timer loaded active waiting x\n" \
         "launchpadlib-cache-clean.timer loaded active waiting y\n"  # fmt: skip


class Systemd:
    def __init__(self, refuse: str = "", listed: str = LISTED) -> None:
        self.calls: list[list[str]] = []
        self.refuse = refuse
        self.listed = listed
        self.gone: set[str] = set()  # a start fails for these, as for a transient one

    def __call__(self, argv: list[str]) -> tuple[int, str]:
        self.calls.append(argv)
        if self.refuse and self.refuse in argv:
            return 1, "Failed to connect to bus"
        if "show" in argv:
            say = {t: ("yes" if t.startswith("run-") else "no") if "Transient" in argv
                   else "not-found" if t in self.gone else "loaded"
                   for t in argv if t.endswith(".timer")}  # fmt: skip
            prop = "Transient" if "Transient" in argv else "LoadState"
            return 0, "\n\n".join(f"Id={t}\n{prop}={v}" for t, v in say.items())
        if "start" in argv and self.gone & set(argv):
            return 5, "Unit not found."
        return 0, self.listed if "list-units" in argv else ""


def test_active_user_timers_stop_for_the_test_and_start_after(tmp_path: Path) -> None:
    sd, said = Systemd(), list[str]()
    h = UserTimerHold(tmp_path, sd, said.append)
    h.seen("RUNNING", now=0.0)
    timers = ["snap.firmware-updater.firmware-notifier.timer", "launchpadlib-cache-clean.timer"]
    assert sd.calls[-1] == ["systemctl", "--user", "stop", *timers] and h.held
    h.seen("RUNNING", now=10.0)  # held: nothing more
    assert len(sd.calls) == 3  # the list, which were made by hand, the stop
    h.seen("IDLE", now=20.0)
    h.seen("IDLE", now=20.0 + IDLE_S - 1)
    assert h.held  # a run soon after keeps them held
    h.seen("IDLE", now=20.0 + IDLE_S)
    assert sd.calls[-1] == ["systemctl", "--user", "start", *timers] and not h.held
    assert said == [f"ZL-SYS-005 user timers held for the test: {', '.join(timers)}",
                    "ZL-SYS-005 user timers back on"]  # fmt: skip


def test_a_crash_left_marker_gives_its_timers_back(tmp_path: Path) -> None:
    (tmp_path / "user-timers-held").write_text("a.timer\n", encoding="utf-8")
    sd = Systemd()
    h = UserTimerHold(tmp_path, sd, lambda _: None)
    h.clear_leftover()
    assert sd.calls == [["systemctl", "--user", "start", "a.timer"]] and not h.held


def test_a_refusal_is_said_and_tried_again_later(tmp_path: Path) -> None:
    sd, said = Systemd(refuse="stop"), list[str]()
    h = UserTimerHold(tmp_path, sd, said.append)
    h.seen("RUNNING", now=0.0)
    h.seen("RUNNING", now=2.0)  # not every check
    assert not h.held and len(said) == 1 and "not stopped" in said[0]
    sd.refuse = ""
    h.seen("RUNNING", now=RETRY_S)
    assert h.held


def test_not_known_keeps_it_as_it_is(tmp_path: Path) -> None:
    sd = Systemd()
    h = UserTimerHold(tmp_path, sd, lambda _: None)
    h.seen(None, now=0.0)
    assert sd.calls == [] and not h.held


def test_the_list_is_written_before_the_timers_stop(tmp_path: Path) -> None:
    """GAP-284: as the Deployer's hold."""
    (tmp_path / "file").write_text("in the way", encoding="utf-8")
    sd, said = Systemd(), list[str]()
    h = UserTimerHold(tmp_path / "file", sd, said.append)
    h.seen("RUNNING", now=0.0)
    assert not any("stop" in c for c in sd.calls) and len(said) == 1


def test_the_watch_works_off_the_screen_thread_and_gives_back_at_quit(tmp_path: Path) -> None:
    """GAP-284: systemctl may take 10 s; Agent Desktop's screen thread never waits for it."""
    import threading
    import time

    from agent.desktop.user_timers import TimerWatch

    on: list[str] = []

    class Slow(Systemd):
        def __call__(self, argv: list[str]) -> tuple[int, str]:
            on.append(threading.current_thread().name)
            return super().__call__(argv)

    sd = Slow()
    w = TimerWatch(UserTimerHold(tmp_path, sd, lambda _: None), lambda: "RUNNING", every_s=0.01)
    w.start()
    end = time.monotonic() + 5
    while not w.hold.held and time.monotonic() < end:
        time.sleep(0.01)
    assert w.hold.held and set(on) == {"user-timers"}
    w.stop()
    assert not w.hold.held and "start" in sd.calls[-1]


def test_a_timer_made_by_hand_is_left_running(tmp_path: Path) -> None:
    """GAP-298: ``systemd-run --user --on-active=1h ...`` is gone with its job once it is
    stopped; its start then failed for ever and no later test held any timer."""
    sd, said = Systemd(listed=LISTED + "run-u77.timer loaded active waiting z\n"), list[str]()
    h = UserTimerHold(tmp_path, sd, said.append)
    h.seen("RUNNING", now=0.0)
    assert h.held and "run-u77.timer" not in sd.calls[-1]
    assert "run-u77.timer" in said[0] and "left running" in said[0]


def test_a_timer_that_went_never_keeps_the_others(tmp_path: Path) -> None:
    sd = Systemd()
    h = UserTimerHold(tmp_path, sd, lambda _: None)
    h.seen("RUNNING", now=0.0)
    sd.gone = {"launchpadlib-cache-clean.timer"}
    h.seen("IDLE", now=1.0)
    h.seen("IDLE", now=1.0 + IDLE_S)
    assert not h.held
    assert sd.calls[-1][-1] == "snap.firmware-updater.firmware-notifier.timer"


def test_timers_that_would_not_start_again_stay_noted(tmp_path: Path) -> None:
    class Stuck(Systemd):
        def __call__(self, argv: list[str]) -> tuple[int, str]:
            rc, out = super().__call__(argv)
            return (1, "Connection timed out") if {"stop", "start"} & set(argv) else (rc, out)

    h = UserTimerHold(tmp_path, Stuck(), lambda _: None)
    h.seen("RUNNING", now=0.0)
    assert h.held  # some may have stopped: started again after the test


def test_a_node_that_never_answers_again_gives_the_timers_back(tmp_path: Path) -> None:
    """GAP-302: [Shut Down All] soon after a test: the state stayed "not known", and the
    user's timers stayed off until the Desktop was quit or the PC restarted."""
    sd = Systemd()
    h = UserTimerHold(tmp_path, sd, lambda _: None)
    h.seen("RUNNING", now=0.0)
    h.seen(None, now=10.0)
    h.seen(None, now=10.0 + IDLE_S - 1)
    assert h.held  # a node that is only restarted answers long before this
    h.seen(None, now=10.0 + IDLE_S)
    assert not h.held and "start" in sd.calls[-1]
    h.seen("RUNNING", now=400.0)  # and the next test holds them again
    assert h.held


def test_a_refusal_reaches_the_user_once_and_is_taken_back(tmp_path: Path) -> None:
    """GAP-302 (CLAUDE.md: every exception is shown): it stood only in the Desktop's log."""
    sd, told = Systemd(refuse="stop"), list[tuple[str, str, list[str]]]()
    node_up = False

    def tell(code: str, level: str, text: str, clears: list[str]) -> bool:
        if node_up:
            told.append((code, level, clears))
        return node_up

    h = UserTimerHold(tmp_path, sd, lambda _: None, tell)
    h.seen("RUNNING", now=0.0)  # nobody took it: said again at the next try
    node_up = True
    h.seen("RUNNING", now=RETRY_S)
    h.seen("RUNNING", now=2 * RETRY_S)
    assert told == [("ZL-SYS-005", "warn", [])] and not h.held
    sd.refuse = ""
    h.seen("RUNNING", now=3 * RETRY_S)
    assert h.held and told[-1] == ("ZL-INFO", "info", ["ZL-SYS-005"]) and len(told) == 2
