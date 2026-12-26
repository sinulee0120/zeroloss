"""20 GAP-302: the broadcast that outlives a test (F18) and its sender's place in the device
list: a new address is followed, a sender taken off the list can still be stopped."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from controller.devices import DeviceList
from controller.run import RunController
from core.events.bus import EventBus
from core.protocol.envelope import ZlError

REPO = Path(__file__).resolve().parents[2]


class Pc:
    beats: ClassVar[list[str]] = []
    stops: ClassVar[list[str]] = []

    def __init__(self, host: str, port: int, boot: str, name: str = "") -> None:
        self.host = host

    def command(self, path: str, generation: int, *_: Any, **__: Any) -> None:
        self.stops.append(self.host)

    def close(self) -> None:
        pass


@pytest.fixture
def rc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    Pc.beats.clear()
    Pc.stops.clear()

    def beat(client: Any, **_: Any) -> dict[str, Any]:
        client.beats.append(client.host)
        return {"boot_id": "b"}

    monkeypatch.setattr("controller.run.NodeClient", Pc)
    monkeypatch.setattr("controller.run.get_heartbeat", beat)
    c: Any = RunController(DeviceList(tmp_path / "devices.json"), tmp_path, REPO / "modules",
                           EventBus())  # fmt: skip
    c.where = {"tx": "10.0.0.2"}

    def get(name: str) -> Any:
        if name not in c.where:
            raise ZlError("DSC-001", f"No device named {name}", "")
        return SimpleNamespace(name=name, host=c.where[name], port=1)

    c.devices = SimpleNamespace(get=get)
    step = SimpleNamespace(path="/stop", timeout_s=1.0, params={})
    c._bc = {"plan": None, "rules": SimpleNamespace(broadcast_stop_steps=lambda p: [[step]]),
             "at": ("10.0.0.2", 1), "sender": "tx", "channels": [1], "since_utc": "x"}  # fmt: skip
    c.lost_s = 1.5
    yield c
    c._bc = None
    c._closing.set()


def _until(ok: Any) -> bool:
    end = time.monotonic() + 10
    while not ok() and time.monotonic() < end:
        time.sleep(0.02)
    return bool(ok())


def test_the_keeper_follows_the_senders_new_address(rc: Any) -> None:
    threading.Thread(target=rc._keep_broadcast, daemon=True).start()
    assert _until(lambda: Pc.beats)
    rc.where["tx"] = "10.0.0.9"  # its address changed: the old one is no longer its
    assert _until(lambda: "10.0.0.9" in Pc.beats) and rc.broadcast_status()["on"]


def test_a_sender_off_the_list_is_no_broadcast_of_ours(rc: Any) -> None:
    """The heartbeats went on, so the sender sent for ever, and nothing could stop it."""
    threading.Thread(target=rc._keep_broadcast, daemon=True).start()
    assert _until(lambda: Pc.beats)
    rc.where.clear()
    assert _until(lambda: not rc.broadcast_status()["on"])
    n = len(Pc.beats)
    time.sleep(1.2)
    assert len(Pc.beats) == n  # it hears from us no more, and stops by itself (F11)


def test_stop_broadcast_reaches_a_sender_off_the_list(rc: Any) -> None:
    rc.where.clear()
    assert rc.stop_broadcast() == {"on": False, "stopped": [1]} and Pc.stops == ["10.0.0.2"]
