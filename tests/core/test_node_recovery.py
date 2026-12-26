"""F12 (20 GAP-47): a node restarted after a crash closes the record files left open,
and its 5-minute summaries survive the restart with the same seq numbers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.node import Node
from core.protocol.client import NodeClient

REPO = Path(__file__).resolve().parents[2]


def node(tmp: Path) -> Node:
    return Node(tmp, "agent", host="127.0.0.1", port=0, local_port=0, modules_dir=REPO / "modules")


def test_open_record_files_are_closed_on_start(tmp_path: Path) -> None:
    raw = tmp_path / "runs" / "R1" / "raw" / "pc"
    raw.mkdir(parents=True)
    f = raw / "R1_h000.jsonl"
    lines = [{"type": "header", "run_id": "R1"}, {"type": "s", "e": 0}, {"type": "s", "e": 1}]
    f.write_text("\n".join(json.dumps(x) for x in lines) + '\n{"type":"s","e":2,"rx', "utf-8")
    n = node(tmp_path)
    n.start()
    n.stop()
    got = [json.loads(x) for x in f.read_text("utf-8").splitlines()]
    assert got[-1]["type"] == "footer" and got[-1]["end_reason"] == "recovered"
    assert got[-1]["lines"] == 2 and len(got) == 4  # the cut line is gone


def test_summaries_survive_a_restart(tmp_path: Path) -> None:
    pending: list[dict[str, Any]] = [{"device": "pc", "index": 0}, {"device": "pc", "index": 1}]

    def source() -> list[dict[str, Any]]:
        out, pending[:] = list(pending), []
        return out

    n = node(tmp_path)
    n.summary_sources.append(source)
    n.start()
    c = NodeClient("127.0.0.1", n.api.port, "boot-1", "n")
    first = c.get("/v1/summaries", after=0)
    c.close()
    n.stop()
    assert [s["seq"] for s in first["summaries"]] == [1, 2]
    n2 = node(tmp_path)  # restarted: nothing in memory any more
    pending.append({"device": "pc", "index": 2})
    n2.summary_sources.append(source)
    n2.start()
    c = NodeClient("127.0.0.1", n2.api.port, "boot-2", "n")
    again = c.get("/v1/summaries", after=1)
    c.close()
    n2.stop()
    assert [(s["seq"], s["index"]) for s in again["summaries"]] == [(2, 1), (3, 2)]
    assert again["last_seq"] == 3


def test_disk_low_warns_then_stops_the_node(tmp_path: Path) -> None:
    """09 RCV-008: below 1 GB a warning (cleared when it grows again), below 200 MB the
    node stops itself safely, even with no Controller."""
    from core.events.bus import Event
    from core.lifecycle.state_flow import State

    free = {"mb": 5000}
    n = node(tmp_path)
    n.disk_free_mb = lambda: free["mb"]
    n.disk_check_s = 0.1
    events: list[Event] = []
    n.bus.subscribe(events.append)
    n.start()
    try:
        n.flow.move(State.STARTING, reason="test")
        n.flow.move(State.RUNNING, reason="test")

        def wait(pred: Any) -> bool:
            import time

            end = time.monotonic() + 5
            while time.monotonic() < end:
                if pred():
                    return True
                time.sleep(0.05)
            return False

        free["mb"] = 800
        assert wait(lambda: any(e.code == "ZL-RCV-008" and e.level == "warn" for e in events))
        free["mb"] = 3000
        assert wait(lambda: any((e.data or {}).get("clears") == ["ZL-RCV-008"] for e in events))
        free["mb"] = 150
        assert wait(lambda: n.flow.state is State.IDLE)
        assert any(e.code == "ZL-RCV-008" and e.level == "error" for e in events)
    finally:
        n.stop()


def _testing_node(tmp_path: Path) -> tuple[Any, list[Any]]:
    """A started node in a test, watching ten times a second; what it said."""
    from core.lifecycle.state_flow import State

    n = node(tmp_path)
    n.disk_check_s = 0.1  # the watch loop's step
    events: list[Any] = []
    n.bus.subscribe(events.append)
    n.start()
    n.flow.move(State.STARTING, reason="test")
    n.flow.move(State.RUNNING, reason="test")
    return n, events


def _soon(pred: Any, limit_s: float = 5.0) -> bool:
    import time

    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_memory_low_warns_then_stops_the_node(tmp_path: Path, monkeypatch: Any) -> None:
    """09 SYS-001 (GAP-318): below 15% free a warning with the programs using the most
    (cleared when it is back), below 5% the node stops itself safely."""
    from core.lifecycle.state_flow import State

    monkeypatch.setattr("core.node.top_memory", lambda: [{"name": "firefox", "mb": 3600},
                                                         {"name": "mpv", "mb": 800}])  # fmt: skip
    n, events = _testing_node(tmp_path)
    free = {"pct": 40.0}
    n.mem_free_pct = lambda: free["pct"]
    n.memory_watch.every_s = 0.3

    def mine(level: str) -> list[Any]:
        return [e for e in events if e.code == "ZL-SYS-001" and e.level == level]

    try:
        free["pct"] = 12.0
        assert _soon(lambda: mine("warn"))
        (warn,) = mine("warn")
        assert "12% free" in warn.text and "firefox 3.5 GB, mpv 800 MB" in warn.text
        assert warn.data["free_pct"] == 12.0 and warn.data["top"][0]["name"] == "firefox"
        free["pct"] = 30.0
        assert _soon(lambda: any((e.data or {}).get("clears") == ["ZL-SYS-001"] for e in events))
        assert str(n.flow.state) == "RUNNING"  # a warning only
        free["pct"] = 3.0
        assert _soon(lambda: n.flow.state is State.IDLE)
        (stop,) = mine("error")
        assert "3% free" in stop.text and "firefox" in stop.text
    finally:
        n.stop()


def test_a_capture_program_is_said_while_a_test_runs(tmp_path: Path) -> None:
    """09 RCV-013 (GAP-318): Wireshark on a test PC is a warning; closed or the test over:
    cleared. Nothing is looked for between tests."""
    from core.blocks.capture_watch import CaptureWatch
    from core.lifecycle.state_flow import State

    have = {"wireshark", "bash"}
    looks: list[int] = []

    def names() -> set[str]:
        looks.append(1)
        return set(have)

    n, events = _testing_node(tmp_path)

    def said() -> list[Any]:
        return [e for e in events if e.code == "ZL-RCV-013"]

    def cleared() -> list[Any]:
        return [e for e in events if (e.data or {}).get("clears") == ["ZL-RCV-013"]]

    try:
        n.capture_watch = CaptureWatch(names, every_s=0.2)
        assert _soon(said)
        (warn,) = said()
        assert warn.level == "warn" and warn.data["programs"] == ["wireshark"]
        assert warn.text == "External capture tool running: wireshark — it can load this PC"
        have.discard("wireshark")
        assert _soon(cleared) and len(said()) == 1
        have.add("dumpcap")
        assert _soon(lambda: len(said()) == 2)
        n.flow.move(State.STOPPING, reason="test")
        n.flow.move(State.IDLE, reason="test")
        assert _soon(lambda: len(cleared()) == 2)
        import time

        time.sleep(0.3)
        before = len(looks)
        time.sleep(0.5)
        assert len(looks) == before  # no test: no looking
    finally:
        n.stop()
