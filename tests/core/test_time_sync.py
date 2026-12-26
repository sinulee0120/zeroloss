"""Automatic time sync held during a test and put back after (SYS-012, 2026-10-22).

Eight yellow cells of a 100 h run were the receiving PC's NTP slews read as delay variation.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.blocks.time_sync import TimeSyncGuard


class Timedate:
    def __init__(self, ntp: bool = True, allowed: bool = True) -> None:
        self.ntp, self.allowed = ntp, allowed
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> tuple[int, str]:
        self.calls.append(argv)
        if argv[1] == "show":
            return 0, "yes" if self.ntp else "no"
        if not self.allowed:
            return 1, "Access denied"
        self.ntp = argv[-1] == "true"
        return 0, ""


@pytest.fixture(autouse=True)
def timedatectl_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZEROLOSS_KEEP_PC_SETTINGS", raising=False)  # this guard is tested
    monkeypatch.setattr("core.blocks.time_sync.shutil.which", lambda name: "/usr/bin/" + name)


def guard(tmp_path: Path, t: Timedate) -> TimeSyncGuard:
    return TimeSyncGuard(tmp_path / "held.json", t, platform="linux")


def test_held_during_the_test_and_back_after(tmp_path: Path) -> None:
    t = Timedate()
    g = guard(tmp_path, t)
    assert g.hold() is None and t.ntp is False and g.status()["state"] == "held"
    assert g.release()["ok"] and t.ntp is True and not (tmp_path / "held.json").exists()


def test_off_before_stays_off(tmp_path: Path) -> None:
    t = Timedate(ntp=False)
    g = guard(tmp_path, t)
    assert g.hold() is None and g.release()["why"] == "nothing was changed" and t.ntp is False


def test_after_a_crash_it_goes_back_on(tmp_path: Path) -> None:
    t = Timedate()
    guard(tmp_path, t).hold()
    assert t.ntp is False
    assert guard(tmp_path, t).release()["ok"] and t.ntp is True  # a new node reads the file


def test_not_allowed_is_a_reason_not_a_failure(tmp_path: Path) -> None:
    t = Timedate(allowed=False)
    g = guard(tmp_path, t)
    why = g.hold()
    assert why and "Access denied" in why and t.ntp is True and g.status()["state"] == "not held"


def test_the_screens_button_turns_time_sync_on_between_tests(tmp_path: Path) -> None:
    """2026-10-31 user ("명령어로 나한테 시키지 말고 앱에 반영할수있나?"): the T460 had its time
    sync off and ran 10 s fast; the heartbeat says so and the button turns it on."""
    t = Timedate(ntp=False)
    g = guard(tmp_path, t)
    assert g.status()["ntp"] is False  # read for the heartbeat
    assert g.turn_on()["ok"] and t.ntp is True and g.status()["ntp"] is True
    assert g.turn_on()["why"] == "time sync was on already"
    assert not (tmp_path / "held.json").exists()  # not this guard's: a test still puts back
    refused = Timedate(ntp=False, allowed=False)
    assert not guard(tmp_path, refused).turn_on()["ok"]


def test_written_down_before_it_is_turned_off(tmp_path: Path) -> None:
    """GAP-257 (2026-12-12): the T460's NTP was found off with no record, so no release
    would ever turn it on. The record comes first; a refusal takes it away again."""
    t = Timedate()
    g = guard(tmp_path, t)
    seen: list[bool] = []

    def run(argv: list[str]) -> tuple[int, str]:
        if argv[1] == "set-ntp" and argv[-1] == "false":
            seen.append((tmp_path / "held.json").exists())
        return t(argv)

    g.run = run
    assert g.hold() is None and seen == [True] and not t.ntp
    assert g.release()["ok"] and t.ntp and not (tmp_path / "held.json").exists()
    refused = guard(tmp_path, Timedate(allowed=False))
    assert refused.hold() and not (tmp_path / "held.json").exists()


def test_without_a_record_it_is_not_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GAP-298: a full disk left an empty record: the next test's hold said "held"."""

    def full(self: Path, text: str, *a: object, **k: object) -> int:
        self.touch()
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", full)
    t = Timedate()
    g = guard(tmp_path, t)
    for _ in range(2):
        assert "cannot keep the record" in str(g.hold()) and t.ntp


def test_a_slow_turn_off_that_did_happen_is_still_held(tmp_path: Path) -> None:
    """GAP-257: set-ntp false ran past the time limit (rc 1) on a busy PC while timedated
    still turned NTP off; the record stays, so release turns it on again."""
    t = Timedate()

    def slow(argv: list[str]) -> tuple[int, str]:
        got = t(argv)
        return (1, "timed out") if argv[1] == "set-ntp" and argv[-1] == "false" else got

    g = TimeSyncGuard(tmp_path / "held.json", slow, platform="linux")
    assert g.hold() is None and not t.ntp and (tmp_path / "held.json").exists()
    assert g.release()["ok"] and t.ntp
