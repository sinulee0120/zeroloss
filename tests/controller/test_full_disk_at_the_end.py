"""20 GAP-289 (2026-12-25 audit): the Controller's disk is full when a test ends or a start is
rolled back. The run must not stay half-way (STOPPING): Start and Reset All are refused there.
GAP-292: and the test's own verdict and data are not lost by it."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from controller.devices import DeviceList
from controller.run import RunController, RunState, _append_lines
from core.events.bus import EventBus
from core.modules.registry import load_run_entry
from core.protocol.envelope import ZlError

REPO = Path(__file__).resolve().parents[2]
PLAN = {"schema_version": 1, "module": "iptv", "test_type": "pc",
        "devices": {"sender": "tx", "receivers": [{"device": "rx", "ch": 2}]},
        "quality": "HD", "duration_s": 600, "settings": {},
        "files": {"2": "/data/ch2.ts"}}  # fmt: skip


def cell(i: int) -> dict[str, Any]:
    """One clean 5 minutes of a receiver, as its node gives it."""
    return {"run_id": "", "device": "rx", "ch": 2, "index": i, "start_elapsed_s": 300 * i,
            "duration_s": 300, "partial": False, "join_segment": 0,
            "loss": {"received": 280000, "lost": 0, "reordered_recovered": 0},
            "bitrate_bps": {"avg": 10e6, "min": 9.9e6, "max": 10.1e6},
            "jitter": {"max_ms": 1.0}, "ts": {"p1_errors": 0}, "receiver": {},
            "playback": {}}  # fmt: skip


def full(*_: Any, **__: Any) -> None:
    raise OSError(28, "No space left on device")


class Disk:
    full = False


@pytest.fixture
def disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Disk:
    """This PC's disk: nothing is written while it is full."""
    d, real = Disk(), Path.open

    def opened(self: Path, mode: str = "r", *a: Any, **k: Any) -> Any:
        if d.full and mode[0] in "wa" and tmp_path in self.parents:
            full()
        return real(self, mode, *a, **k)

    monkeypatch.setattr(Path, "open", opened)
    return d


def controller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds: float) -> Any:
    bus = EventBus()
    events: list[Any] = []
    bus.subscribe(events.append)
    rc: Any = RunController(DeviceList(tmp_path / "devices.json"), tmp_path / "rep",
                            REPO / "modules", bus)  # fmt: skip
    rules = load_run_entry(REPO / "modules", "iptv")
    plan = SimpleNamespace(sender="tx", duration_s=seconds)

    def checks(cl: Any, raw: Any, run_id: str) -> None:
        rc._rules, rc._plan, rc.run_id = rules, plan, run_id
        if raw.get("module") == "iptv":  # a real one
            rc._plan, rc._raw_plan = rules.validate(raw), raw
        rc._opened = True

    for name in ("_prepare", "_look_up_router", "_wait_measuring", "_plan_auto_changes",
                 "_note_broadcast", "_auto_changes"):  # fmt: skip
        monkeypatch.setattr(rc, name, lambda: None)
    monkeypatch.setattr(rc, "_checks", checks)
    monkeypatch.setattr(rules, "start_steps", lambda p: [[], []])
    rc.stopped = []
    monkeypatch.setattr(rc, "_stop_devices", lambda keep_send=False: rc.stopped.append(1))
    return rc, events


def wait_for(rc: Any, state: RunState) -> None:
    end = time.monotonic() + 8
    while rc.state is not state and time.monotonic() < end:
        time.sleep(0.05)
    assert rc.state is state
    with rc._lock:  # the end of the test is over, not only its state
        pass


def clean_test(rc: Any) -> str:
    """A started 10-minute test that is at its planned end, its two clean cells just in."""
    run_id = str(rc.start(dict(PLAN)))
    now = time.monotonic()
    rc._pending = [(now, "rx", {**cell(i), "run_id": run_id, "seq": i + 1}) for i in (0, 1)]
    rc._measure_start -= PLAN["duration_s"]
    return run_id


def kept(rc: Any, run_id: str, name: str) -> Any:
    return json.loads((rc.reports_dir / run_id / name).read_text(encoding="utf-8"))


def test_a_disk_full_at_the_end_costs_no_verdict_and_no_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk: Disk
) -> None:
    """GAP-292: after [Retry report] a test that ran its whole time with every cell clean
    was INCOMPLETE "controller_restarted", its button had been closed at once, and the
    screen showed the test before."""
    rc, events = controller(tmp_path, monkeypatch, 0)
    cleared: list[int] = []
    rc._on_finished = lambda: cleared.append(len(events))  # the Problems board is cleared
    rc.on_change = lambda old, new: setattr(disk, "full", disk.full or new is RunState.STOPPING)
    run_id = clean_test(rc)
    wait_for(rc, RunState.IDLE)
    assert (rc.result["run_id"], rc.result["verdict"]) == (run_id, "PASS")
    said = [i for i, x in enumerate(events) if x.code == "ZL-CTL-007"]
    assert len(said) == 1 and said[0] >= cleared[0]
    assert events[said[0]].data["choices"][0]["id"] == run_id
    with pytest.raises(ZlError):  # still full: refused, and it takes nothing of that test away
        rc.start(dict(PLAN))
    with pytest.raises(ZlError) as e:
        rc.retry_report(run_id)
    assert e.value.code == "ZL-CTL-007" and "disk space" in e.value.fix
    disk.full = False
    assert rc.retry_report(run_id) == "made"
    got = kept(rc, run_id, "summary.json")
    assert (got["verdict"], got["verdict_reason"]) == ("PASS", "planned_time_reached")
    lines = (rc.reports_dir / run_id / "summaries.jsonl").read_text(encoding="utf-8")
    assert [json.loads(x)["index"] for x in lines.splitlines()] == [0, 1]
    assert (rc.reports_dir / run_id / "timeline.json").is_file()
    assert kept(rc, run_id, "run-state.json")["status"] == "finished"


def test_a_disk_that_fills_during_the_test_gives_the_button_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk: Disk
) -> None:
    """GAP-292: this end had no [Retry report], and the test counted as finished."""
    rc, events = controller(tmp_path, monkeypatch, 0)
    run_id = rc.start(dict(PLAN))
    disk.full = True
    wait_for(rc, RunState.FAULT)
    assert [x.code for x in events if x.level == "error"] == ["ZL-CTL-010", "ZL-CTL-007"]
    disk.full = False
    assert rc.retry_report(run_id) == "made"
    got = kept(rc, run_id, "summary.json")
    assert (got["verdict"], got["verdict_reason"]) == ("FAIL", "internal_error: OSError")
    rc.state = RunState.IDLE
    assert rc.recover_unfinished() == []  # it has its report


def test_a_stop_with_a_full_disk_ends_the_test_and_offers_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk: Disk
) -> None:
    rc, events = controller(tmp_path, monkeypatch, 0)
    run_id = rc.start(dict(PLAN))
    disk.full = True
    assert rc.stop()["verdict_reason"] == "stopped_by_user"
    assert rc.state is RunState.IDLE and rc.stopped
    retry = [x for x in events if x.code == "ZL-CTL-007"]
    assert len(retry) == 1 and retry[0].data["choices"][0]["id"] == run_id


def test_an_end_that_breaks_is_said_and_never_left_half_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, events = controller(tmp_path, monkeypatch, 0.1)
    monkeypatch.setattr(rc, "_pull_summaries", lambda: None)
    monkeypatch.setattr(rc, "_judge_pending", full)
    rc.start({"settings": {}})
    end = time.monotonic() + 8
    while rc.state is not RunState.FAULT and time.monotonic() < end:
        time.sleep(0.05)
    assert rc.state is RunState.FAULT and rc.stopped
    assert [x.code for x in events if x.level == "error"] == ["ZL-CTL-007"]


def test_lines_are_added_whole_or_not_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "x.jsonl"
    f.write_bytes(b'{"a": 1}\n{"b": ')  # a crash cut the last one
    _append_lines(f, ['{"c": 3}\n'])
    before = b'{"a": 1}\n{"b": \n{"c": 3}\n'
    assert f.read_bytes() == before
    real = Path.open

    def filling(self: Path, mode: str = "r", *a: Any, **k: Any) -> Any:
        out = real(self, mode, *a, **k)
        if "a" not in mode:
            return out

        class Half:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *_: Any) -> None:
                out.close()

            def write(self, data: bytes) -> None:
                out.write(data[: len(data) // 2])
                full()

        return Half()

    monkeypatch.setattr(Path, "open", filling)
    with pytest.raises(OSError, match="No space"):
        _append_lines(f, ['{"d": 4}\n'])
    assert f.read_bytes() == before


def test_a_start_refused_before_its_pcs_leaves_the_last_tests_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-292: after a test of the other module a refused Start told that test's PCs to
    stop by this module's rules (KeyError) and stayed STOPPING until a restart."""
    rc, _ = controller(tmp_path, monkeypatch, 600)
    rc.start(dict(PLAN))
    rc.stop()
    rc.stopped.clear()

    def refused(cl: Any, raw: Any, run_id: str) -> None:
        raise ZlError("RUN-013", "No receiver is chosen")

    monkeypatch.setattr(rc, "_checks", refused)
    with pytest.raises(ZlError):
        rc.start({"settings": {}})
    assert rc.state is RunState.IDLE and not rc.stopped


@pytest.mark.parametrize("where", ["the stop of the roll back", "the last part of Start"])
def test_a_start_that_breaks_anywhere_is_idle_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    rc, events = controller(tmp_path, monkeypatch, 600)

    def broken(*_: Any, **__: Any) -> None:
        raise ConnectionResetError("reset by peer")

    if where == "the last part of Start":
        monkeypatch.setattr(rc, "_plan_auto_changes", broken)
    else:
        monkeypatch.setattr(rc, "_wait_measuring", broken)
        monkeypatch.setattr(rc, "_stop_devices", broken)
    with pytest.raises(ZlError):
        rc.start({"settings": {}})
    assert rc.state is RunState.IDLE and "ZL-SYS-008" in {x.code for x in events}
    assert rc.stopped or where != "the last part of Start"


def test_a_reset_that_breaks_can_be_pressed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk: Disk
) -> None:
    """GAP-292: a full disk (the command count) left it RESETTING until a restart."""
    rc, events = controller(tmp_path, monkeypatch, 600)
    disk.full = True
    with pytest.raises(ZlError) as e:
        rc.reset()
    assert e.value.code == "ZL-SYS-008" and "disk space" in e.value.fix
    assert rc.state is RunState.FAULT and "ZL-SYS-008" in {x.code for x in events}
    disk.full = False
    assert rc.reset()["ok"] and rc.fault is None
    assert rc.status()["state"] == "IDLE"


def test_a_pc_taken_off_the_list_during_reset_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, _ = controller(tmp_path, monkeypatch, 600)
    rc.revive = lambda name: "started"
    row = {"device": "gone", "answered": False, "clean": False, "checks": [], "fix": ""}
    monkeypatch.setattr(rc, "_reset_one", lambda dev: dict(row))
    assert "Reset All again" in rc._reset_revive(SimpleNamespace(name="gone"))["fix"]


def test_a_start_rolled_back_with_a_full_disk_is_idle_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, _ = controller(tmp_path, monkeypatch, 600)
    monkeypatch.setattr(rc, "_write_state", full)
    with pytest.raises(ZlError):
        rc.start({"settings": {}})
    assert rc.state is RunState.IDLE


def test_a_failed_end_does_not_stop_the_service_from_closing() -> None:
    from controller.service import ControllerService

    done: list[str] = []

    def stop(reason: str) -> None:
        raise ZlError("CTL-007", "Report could not be made")

    svc: Any = SimpleNamespace(
        run=SimpleNamespace(state=RunState.RUNNING, stop=stop, close=lambda: done.append("run")),
        _closing=SimpleNamespace(set=lambda: done.append("closing")),
        _watch_thread=None, _records_thread=None, web=None,
        node=SimpleNamespace(stop=lambda: done.append("node")),
        experience=SimpleNamespace(close=lambda: done.append("experience")),
    )  # fmt: skip
    ControllerService.stop(svc)
    assert done == ["run", "closing", "node", "experience"]
