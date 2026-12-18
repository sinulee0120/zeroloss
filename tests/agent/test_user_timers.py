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
    def __init__(self, refuse: str = "") -> None:
        self.calls: list[list[str]] = []
        self.refuse = refuse

    def __call__(self, argv: list[str]) -> tuple[int, str]:
        self.calls.append(argv)
        if self.refuse and self.refuse in argv:
            return 1, "Failed to connect to bus"
        return 0, LISTED if "list-units" in argv else ""


def test_active_user_timers_stop_for_the_test_and_start_after(tmp_path: Path) -> None:
    sd, said = Systemd(), list[str]()
    h = UserTimerHold(tmp_path, sd, said.append)
    h.seen("RUNNING", now=0.0)
    timers = ["snap.firmware-updater.firmware-notifier.timer", "launchpadlib-cache-clean.timer"]
    assert sd.calls[-1] == ["systemctl", "--user", "stop", *timers] and h.held
    h.seen("RUNNING", now=10.0)  # held: nothing more
    assert len(sd.calls) == 2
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
