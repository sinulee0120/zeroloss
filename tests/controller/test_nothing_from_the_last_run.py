"""20 GAP-288 (2026-12-25 audit), G-13: a node's event of the last test, read after it (at its
end, by an idle check or by the next Start's checks), must not touch the next test."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from controller.devices import DeviceList
from controller.run import RunController, RunState
from core.events.bus import EventBus

REPO = Path(__file__).resolve().parents[2]
FULL = {"code": "ZL-RCV-008", "level": "error", "text": "Disk full", "data": {}}
NO_PLAYER = {"code": "ZL-RCV-019", "level": "warn", "text": "The player did not start", "data": {}}


def controller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: list[Any]) -> RunController:
    rc = RunController(DeviceList(tmp_path / "devices.json"), tmp_path / "rep",
                       REPO / "modules", EventBus())  # fmt: skip
    node: Any = SimpleNamespace(device=SimpleNamespace(name="rx"), links=[], last_error="")
    rules = SimpleNamespace(start_steps=lambda p: [["step"], []])
    plan = SimpleNamespace(sender="tx", duration_s=600)

    def checks(cl: Any, raw: Any, run_id: str) -> None:
        rc._rules, rc._plan, rc.run_id = rules, plan, run_id
        rc._forward_events(node, [FULL, NO_PLAYER])  # left over: nothing was started yet

    for name in ("_prepare", "_look_up_router", "_wait_measuring", "_plan_auto_changes",
                 "_note_broadcast", "_pull_summaries", "_auto_changes"):  # fmt: skip
        monkeypatch.setattr(rc, name, lambda: None)
    monkeypatch.setattr(rc, "_checks", checks)
    monkeypatch.setattr(rc, "_write_state", lambda status: None)
    monkeypatch.setattr(rc, "_send", lambda step: rc._forward_events(node, during))
    monkeypatch.setattr(rc, "_step_done", lambda step: None)
    monkeypatch.setattr(rc, "_finish", lambda safe: {})
    return rc


def test_the_last_tests_full_disk_does_not_end_this_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc = controller(tmp_path, monkeypatch, [])
    rc.start({"settings": {}})
    try:
        time.sleep(1.5)  # the first round is after 1 s
        assert rc.state is RunState.RUNNING and rc._stop_asked == ""
        assert rc._no_player == {}  # nor "the player does not start" (GAP-268)
    finally:
        rc._halt.set()


def test_a_full_disk_while_this_test_starts_still_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc = controller(tmp_path, monkeypatch, [FULL])
    rc.start({"settings": {}})
    try:
        end = time.monotonic() + 5
        while not rc._stop_reason and time.monotonic() < end:
            time.sleep(0.05)
        assert rc.state is RunState.STOPPING and rc._stop_reason == "disk_low: rx"
    finally:
        rc._halt.set()


def test_the_last_reset_alls_rows_go_with_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-302: the fault screen of a later test showed "Clean" for a PC that had just gone
    silent: the rows of a Reset All from before that test."""
    rc = controller(tmp_path, monkeypatch, [])
    rc.reset_result = {"clean": True, "devices": [{"device": "rx", "clean": True}]}
    rc.start({"settings": {}})
    rc._halt.set()
    assert rc.status()["reset"] is None


class Pc:
    """A node with news from before this start."""

    asked: ClassVar[list[str]] = []

    def __init__(self, host: str, port: int, boot: str, name: str = "") -> None:
        self.name = name

    def get(self, path: str, **_: Any) -> dict[str, Any]:
        return {"boot_id": "b", "modules": [{"id": "iptv", "enabled": True}]}

    def close(self) -> None:
        pass


def _heartbeat(client: Any, **_: Any) -> dict[str, Any]:
    client.asked.append(client.name)
    return {"events": [FULL] if client.name == "rx" else []}


def test_what_a_pc_tells_from_before_this_start_is_shown_but_not_filed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-302: a receiver's last words of the test before (its disk was full) were read by the
    first heartbeat of the next test: they stood in that test's report and events.log."""
    bus, said = EventBus(), list[Any]()
    rc: Any = RunController(DeviceList(tmp_path / "devices.json"), tmp_path, REPO / "modules", bus)
    bus.subscribe(said.append)
    monkeypatch.setattr("controller.run.NodeClient", Pc)
    monkeypatch.setattr("controller.run.get_heartbeat", _heartbeat)
    monkeypatch.setattr("controller.run._same_node", lambda *_: None)
    monkeypatch.setattr(rc, "_catch_up_generation", lambda *_: None)
    monkeypatch.setattr(rc, "_nodes", lambda: ["rx"])
    monkeypatch.setattr(rc, "_device", lambda name: SimpleNamespace(
        name=name, host="h", port=1, device_id="d"))  # fmt: skip
    rc._plan, rc._raw_plan = SimpleNamespace(sender="tx"), {"module": "iptv"}
    rc._rules, rc._run_t0, rc.run_id = SimpleNamespace(), time.monotonic(), "R2"
    rc._open_devices()
    assert [(e.code, e.device, e.data["run_id"]) for e in said] == [("ZL-RCV-008", "rx", "")]
    assert rc._run_events == [] and rc._stop_asked == ""


def test_every_pcs_last_words_are_read_when_the_test_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-302: only the sender's were, so a tablet's "last seconds not kept" (RCV-018) was in
    no report, or in the next test's."""
    rc: Any = controller(tmp_path, monkeypatch, [])
    monkeypatch.undo()
    monkeypatch.setattr("controller.run.get_heartbeat", _heartbeat)
    Pc.asked.clear()
    rc._rules, rc._plan, rc._watch = SimpleNamespace(), SimpleNamespace(sender="tx"), {}
    for name in ("rx", "tx"):
        w = SimpleNamespace(device=SimpleNamespace(name=name), client=Pc("h", 1, "b", name),
                            links=[], last_error="")  # fmt: skip
        rc._watch[name] = w
    said: list[Any] = []
    rc.bus.subscribe(said.append)
    monkeypatch.setattr(rc, "_stop_devices", lambda keep_send=False: None)
    monkeypatch.setattr(rc, "_pull_summaries", lambda: (_ for _ in ()).throw(Stop))
    rc.run_id = "R1"
    with rc._lock, pytest.raises(Stop):
        rc._finish(False)
    assert sorted(Pc.asked) == ["rx", "tx"]
    assert [(e.code, e.data["run_id"]) for e in said] == [("ZL-RCV-008", "R1")]


class Stop(Exception):
    """Far enough."""
