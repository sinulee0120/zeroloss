"""20 GAP-321: a stream that came in by another network card of the receiving PC than the one
under test. 2026-12-26: 97 of the T460's 102 "packets out of order", red and blamed on the
router (R-30), were packets that came over its cable and overtook the last ones on its
Wi-Fi, the record on which 2026-12-13 made them red among them (R20261213-002610 e440)."""

from __future__ import annotations

import socket
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

import pytest

from core.blocks.color_judge import Color
from core.blocks.udp_receiver import Packet, clock_ns
from core.events.bus import Event, EventBus
from core.lifecycle.state_flow import State
from modules.iptv import record_keys as k
from modules.iptv.analysis import analyze
from modules.iptv.receiver import session as sm
from modules.iptv.receiver.evidence import only_reordered, trouble
from modules.iptv.receiver.session import ReceiverConfig, ReceiverSession
from modules.iptv.rtp_synth import NS_PER_S, datagrams
from modules.iptv.run import (
    LIVE_COLUMNS,
    _second_color,
    cell_color,
    cell_trouble,
    logger_reasons,
    second_evidence,
)
from tests.iptv.test_analysis import rules, secs
from tests.iptv.test_receiver_session import records, wait_state

WIFI, CABLE = 3, 2  # the cards' numbers; the Wi-Fi card is under test
MOVED = {"e": 5, "rx": 3300, "lost": 0, "cc": 0, "p1": 0, "reo": 4, "jit": 2.0,
         "oc": 1700, "ocr": 4}  # fmt: skip


class TwoCards:
    """The socket of a primed receiver whose PC is on the router with two cards: from
    ``a`` to ``b`` s the stream comes by the cable, 40 ms faster than by Wi-Fi."""

    arrival_card = kernel_timestamps = True
    rcvbuf_short, group = False, None
    rcvbuf_applied = rcvbuf_requested = 1 << 24

    def __init__(self, seconds: float, a: float, b: float) -> None:
        def due(t: float) -> tuple[float, int]:
            return (t, CABLE) if a <= t < b else (t + 0.04, WIFI)

        rows = [(*due(t / NS_PER_S), data) for _, data, t in datagrams(seconds)]
        self.rows = deque(sorted(rows, key=lambda r: r[0]))
        self.t0 = time.monotonic()

    def receive(self, timeout_s: float) -> Packet | None:
        if not self.rows:
            time.sleep(timeout_s)
            return None
        at, card, data = self.rows[0]
        if (wait := self.t0 + at - time.monotonic()) > 0:
            time.sleep(min(wait, timeout_s))
            if wait > timeout_s:
                return None
        self.rows.popleft()
        return Packet(data, clock_ns(), 0, card, "192.0.2.13")

    def own_drops(self) -> int:
        return 0

    def close(self) -> None: ...


def test_the_receiver_tells_the_move_from_the_routers_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sm, "nic_of", lambda ip: "wifi0")
    monkeypatch.setattr(sm, "is_wireless", lambda nic: False)
    monkeypatch.setattr(sm, "OTHER_CARD_OVER_S", 1)
    monkeypatch.setattr(socket, "if_nametoindex", lambda nic: {"wifi0": WIFI}[nic])
    bus, said = EventBus(), list[Event]()
    bus.subscribe(said.append)
    cfg = ReceiverConfig("R1", "pc", 1, "239.255.78.1", 5004, cell_s=300)
    s = ReceiverSession(
        cfg, tmp_path, bus, receiver_factory=lambda c: TwoCards(12, 5.5, 7.5),  # type: ignore[arg-type,return-value]
        nic_reader=lambda nic: {}, udp_reader=lambda: {},
    )  # fmt: skip
    s.start()
    assert wait_state(s, State.RUNNING)
    time.sleep(7)
    s.stop()
    lines = [r for r in records(tmp_path) if r["type"] == "s"]
    assert lines[0]["oc"] == 0 and "ocr" not in lines[0]  # measured: 0 is written
    over = [r for r in lines if r["oc"]]
    assert 2 <= len(over) <= 3 and sum(r["oc"] for r in over) == 1000  # 2 s of 500 a second
    moved = [r for r in lines if r["reo"]]
    assert moved and all(r["ocr"] == r["reo"] for r in moved)  # the router reordered nothing
    assert sum(r["lost"] for r in lines) == 0
    told = [(e.code, e.level) for e in said if "stream comes in by" in e.text]
    assert told == [("ZL-RCV-025", "warn"), ("ZL-INFO", "info")]
    assert next(e for e in said if (e.data or {}).get("clears")).data == {
        "module": "iptv", "clears": ["ZL-RCV-025"]}  # fmt: skip
    (cell,) = s.take_summaries()
    assert cell["receiver"]["other_card_s"] == len(over)
    assert cell["receiver"]["other_card_reordered"] == cell["loss"]["reordered_recovered"] > 0
    color, why = cell_color(cell, 50.0)
    assert color is Color.PURPLE and "another network card of the receiving PC" in why[0]


def test_a_real_routers_order_stays_the_routers(tmp_path: Path) -> None:
    s = ReceiverSession(ReceiverConfig("R1", "pc", 1, "239.255.78.1", 5004), tmp_path, EventBus())
    assert s._by_card(3300, 0, 4) == {"oc": 0}  # out of order on the card under test
    assert s._by_card(3300, 5, 0) == {"oc": 5}
    assert s._by_card(3300, 0, 4) == {"oc": 0, "ocr": 4}  # the last of them, a second later
    assert s._by_card(3300, 0, 4) == {"oc": 0}
    assert k.router_reordered({"reo": 4, "ocr": 4}) == 0
    assert k.router_reordered({"reo": 4, "oc": 0}) == k.router_reordered({"reo": 4}) == 4


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="IP_PKTINFO is Linux's")
def test_a_primed_socket_says_the_card_and_a_sender_on_this_pc_is_no_other_card() -> None:
    cfg = ReceiverConfig("R1", "pc", 1, "239.255.78.1", 5004, interface_ip="127.0.0.1",
                         prime={"flows": [{"f": 0, "p": 1, "r": 0}]})  # fmt: skip
    sock = sm._open_receiver(cfg)
    try:
        assert sock._sock is not None and sock.arrival_card
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
            out.sendto(b"x", sock._sock.getsockname())
        p = sock.receive(1)
        assert p is not None and p.card_index == sm.LOOPBACK == socket.if_nametoindex("lo")
    finally:
        sock.close()


def test_no_place_blames_the_router_for_the_move() -> None:
    assert _second_color(MOVED, 50.0)[0] == "purple"
    assert _second_color({**MOVED, "reo": 5}, 50.0) == (
        "red", "1 packets out of order in the last second")  # fmt: skip
    said = " ".join(second_evidence(MOVED))
    assert "another network card of this PC" in said and "did not send them in order" not in said
    assert "1700 packet(s) came in by another" in " ".join(
        second_evidence({**MOVED, "reo": 0, "ocr": 0}))  # fmt: skip
    assert logger_reasons(MOVED, 100.0) == []  # the Router Logger is not started for it
    assert logger_reasons({**MOVED, "reo": 5}, 100.0) == ["1 packet(s) out of order"]
    assert trouble(MOVED) == ["reordered 4 (another network card of this PC)"]
    assert only_reordered(trouble(MOVED))
    (col,) = [c for c in LIVE_COLUMNS if c.get("router")]
    assert col["own"] == k.OTHER_CARD_REORDERED


def test_the_move_beside_a_senders_trouble_is_not_counted_twice() -> None:
    """9 out of order: 4 of the move inside the sender's window, 5 of the router after it."""
    at = {e: (float(e), {"e": e, "reo": 0}) for e in range(300)}
    at[50] = (50.0, {"e": 50, "reo": 4, "ocr": 4, "oc": 9})
    at[200] = (200.0, {"e": 200, "reo": 5, "oc": 0})
    cell: dict[str, Any] = {
        "start_elapsed_s": 0, "duration_s": 300, "bitrate_bps": {"avg": 35e6},
        "loss": {"lost": 0, "received": 990_000, "reordered_recovered": 9}, "jitter": {},
        "receiver": {"other_card_s": 1, "other_card_reordered": 4},
    }  # fmt: skip
    cell["trouble"] = cell_trouble(cell, at, {"sender": [(48.0, 54.0)]})
    assert cell["trouble"]["sender_reo"] == 0
    color, why = cell_color(cell, 50.0)
    assert color is Color.RED and why[0].startswith("packets out of order 5 ")


def test_the_report_names_the_pcs_other_card_and_not_the_router() -> None:
    lines = secs({}, pb="ok")
    for e in range(440, 475):
        lines[e] = {**lines[e], "oc": 3300}
    lines[440] = {**lines[440], "reo": 9, "ocr": 9, "pb": "drop"}
    data = {"summaries": {}, "events": [], "seconds": {"t460-rx|2": lines},
            "offsets": {"t460-rx|2": 0.0}}  # fmt: skip
    r = analyze(data)
    assert not {"R-08", "R-30"} & set(rules(r))
    (f,) = [x for x in r["findings"] if x["rule"] == "R-32"]
    assert (f["category"], f["at_s"], f["devices"]) == ("Receiver", 440, ["t460-rx"])
    assert "t460-rx for 35 s, 9 packet(s) out of order as it moved" in f["text"]
    lines[520] = {**lines[520], "reo": 4}  # and these are the router's
    (f,) = [x for x in analyze(data)["findings"] if x["rule"] == "R-30"]
    assert f["at_s"] == 520 and "4 packet(s)" in f["text"]
