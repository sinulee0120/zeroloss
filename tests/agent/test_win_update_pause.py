"""Windows Update paused for a test (SYS-005 on Windows, 2026-11-28 "안만든거 다 만들어")."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent.deployer.update_hold import UpdateHold
from agent.deployer.win_update_pause import END, START, WindowsUpdatePause

NOW = datetime(2026, 11, 28, 1, 0, 0, tzinfo=UTC)


class Reg:
    """HKLM ...\\WindowsUpdate\\UX\\Settings as a dict."""

    def __init__(self, **values: str) -> None:
        self.values = dict(values)

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, values: dict[str, str]) -> None:
        self.values.update(values)

    def delete(self, names: tuple[str, ...]) -> None:
        for n in names:
            self.values.pop(n, None)


def hold(tmp_path: Path, reg: Reg) -> UpdateHold:
    pause = WindowsUpdatePause(tmp_path / "deployer", reg, now=lambda: NOW)
    return UpdateHold(None, None, snap=False, win_pause=pause)


def test_paused_for_the_test_and_back_after(tmp_path: Path) -> None:
    reg = Reg()
    h = hold(tmp_path, reg)
    h.seen("RUNNING", now=0.0)
    assert h.held and h.error is None
    assert reg.values[END[0]] == "2026-12-06T19:00:00Z"  # 210 h, bounded
    assert all(reg.values[n] == "2026-11-28T01:00:00Z" for n in START)
    h.seen("IDLE", now=1.0)
    assert h.held  # not at the first idle second
    h.seen("IDLE", now=7.0)
    assert not h.held and reg.values == {}


def test_a_pause_the_person_set_is_left_alone(tmp_path: Path) -> None:
    theirs = (NOW + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    reg = Reg(PauseUpdatesExpiryTime=theirs)
    h = hold(tmp_path, reg)
    h.seen("RUNNING", now=0.0)
    h.seen("IDLE", now=0.0)
    h.seen("IDLE", now=10.0)
    assert reg.values == {"PauseUpdatesExpiryTime": theirs}


def test_a_pause_changed_meanwhile_is_not_taken_off(tmp_path: Path) -> None:
    """The person lengthened it in Settings during the test: theirs now."""
    reg = Reg()
    h = hold(tmp_path, reg)
    h.seen("RUNNING", now=0.0)
    reg.values[END[0]] = "2027-01-01T00:00:00Z"
    h.seen("IDLE", now=0.0)
    h.seen("IDLE", now=10.0)
    assert not h.held and reg.values[END[0]] == "2027-01-01T00:00:00Z"


def test_a_registry_that_refuses_is_said(tmp_path: Path) -> None:
    class NoRights(Reg):
        def set(self, values: dict[str, str]) -> None:
            raise PermissionError("Access is denied")

    h = hold(tmp_path, NoRights())
    h.seen("RUNNING", now=0.0)
    assert not h.held and h.error is not None and "Access is denied" in h.error


def test_a_full_disk_pauses_nothing_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-298: the note was left empty: "held", with Windows Update running."""
    real, disk = Path.write_text, {"full": True}

    def write(self: Path, text: str, *a: Any, **k: Any) -> int:
        n = real(self, "" if disk["full"] else text, *a, **k)
        if disk["full"]:
            raise OSError(28, "No space left on device")
        return n

    monkeypatch.setattr(Path, "write_text", write)
    reg = Reg()
    h = hold(tmp_path, reg)
    h.seen("RUNNING", now=0.0)
    assert not h.held and reg.values == {} and "No space left" in str(h.error)
    disk["full"] = False
    h.seen("RUNNING", now=1.0)
    assert h.held and END[0] in reg.values


def test_a_registry_that_refuses_half_way_leaves_no_pause(tmp_path: Path) -> None:
    """GAP-298: the values set before the refusal looked like the person's own pause: left
    for good, and Windows Update stayed paused for 210 h."""

    class Half(Reg):
        def set(self, values: dict[str, str]) -> None:
            self.values[END[0]] = values[END[0]]
            raise PermissionError("Access is denied")

    reg = Half()
    h = hold(tmp_path, reg)
    h.seen("RUNNING", now=0.0)
    assert not h.held and reg.values == {}
