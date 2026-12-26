"""02 12 ``/live``, "Likely side": the page's own script, run as a browser would (20 GAP-303)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication
from PySide6.QtQml import QJSEngine

from controller import live_page
from controller.devices import DeviceList
from controller.run import RunController
from core.events.bus import EventBus
from modules.iptv.run import LIVE_COLUMNS, second_records

REPO = Path(__file__).resolve().parents[2]


class Rules:
    live_view = staticmethod(lambda p: {"columns": LIVE_COLUMNS, "cell_s": 300})
    second_records = staticmethod(second_records)


def side(tmp_path: Path, second: dict[str, Any]) -> str:
    """Two receivers of one channel; ``second`` is what one of them had."""
    app = QCoreApplication.instance() or QCoreApplication([])
    rc: Any = RunController(DeviceList(tmp_path / "devices.json"), tmp_path, REPO / "modules",
                            EventBus())  # fmt: skip
    rc._rules, rc._plan, rc._run_t0 = Rules(), object(), 0.0
    for name, rec in (("tablet-1", second), ("tablet-2", {})):
        last = {"e": 100, "rx": 3300, "lost": 0, "jit": 2.0, "pb": "ok", **rec}
        rc._keep_seconds(name, {"receivers": [{"id": name, "ch": 1, "last_1s": last}]})
    d = json.loads(json.dumps(rc.live()))
    for r in d["receivers"]:
        r["e_shift"] = 0
    source = live_page.page().split("function together(", 1)[1].split("\nfunction ", 1)[0]
    engine = QJSEngine()
    said: Any = engine.evaluate(f"JSON.stringify((function together({source})({json.dumps(d)}))")
    (stretch,) = json.loads(said.toString())
    assert app is not None
    return str(stretch["side"])


def test_packets_out_of_order_at_one_receiver_are_the_routers(tmp_path: Path) -> None:
    """The page said "that receiver's side (its Wi-Fi, place or player)" beside a red cell and
    R-30, which both say the router; no receiver can change the order."""
    assert side(tmp_path, {"reo": 4}) == "The router: it sent packets out of order"
    assert side(tmp_path, {"reo": 4, "lost": 2}).startswith("The router")


def test_a_loss_at_one_receiver_is_still_that_receivers_side(tmp_path: Path) -> None:
    assert side(tmp_path, {"lost": 2}).startswith("Only tablet-1: that receiver's side")
