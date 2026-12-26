"""The wireless receivers' part of a report (11-ui 3 "RSSI" and "Wi-Fi channel", GAP-306):
2026-09-24 user: a wireless result is read from the signal first."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from controller.report import cell_whys, render_html, render_pdf, write_report
from controller.wifi_report import HISTORY_MAX, wifi_of_run

AP1, AP2 = "02:00:5e:00:00:01", "02:00:5e:00:00:02"
SPOT = ("t", "bssid", "band", "channel", "width_mhz", "rssi_dbm")


def _on(ch: int, band: str, ap: str | None, rssi: float, width: int | None = 80) -> dict[str, Any]:
    wifi = {"bssid": ap, "band": band, "channel": ch, "rssi_dbm": rssi, "width_mhz": width}
    return {"nic": "wlan0", "wifi": wifi}


def _move(at: float | None, before: Any, after: Any, **over: Any) -> dict[str, Any]:
    return {"code": "ZL-NET-016", "level": "warn", "device": "tab", "run_s": at,
            "ts_utc": "2026-10-30T13:33:44.357Z", "data": {"before": before, "after": after},
            **over}  # fmt: skip


OLD, NEW = _on(149, "5GHz", AP1, -35.0), _on(7, "2.4GHz", AP2, -23.0, None)
BOXES = [{"rssi_dbm_min": -48, "link_mbps_min": 1200, "band": "5GHz", "channel": 149,
          "width_mhz": 80, "bssid": AP1},
         {"rssi_dbm_min": -61, "link_mbps_min": 430, "band": "2.4GHz", "channel": 7,
          "width_mhz": None, "bssid": AP2}]  # fmt: skip


def _run(tmp: Path, events: list[dict[str, Any]], wifi: Any = BOXES) -> Path:
    d = tmp / "R20261030-220216"
    d.mkdir(parents=True)
    rows = [{"device": "tab", "ch": 1, "index": i, "start_elapsed_s": 300 * i, "duration_s": 300,
             "wifi": w} for i, w in enumerate(wifi)]  # fmt: skip
    rows.append({"device": "rx", "ch": 2, "index": 0, "start_elapsed_s": 0, "duration_s": 300})
    (d / "summaries.jsonl").write_text("\n".join(json.dumps(x) for x in rows), "utf-8")
    (d / "events.log").write_text("\n".join(json.dumps(x) for x in events), "utf-8")
    return d


def _history(w: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [tuple(h[k] for k in SPOT) for h in w["history"]]


def test_the_lowest_signal_and_every_move_of_a_wireless_receiver(tmp_path: Path) -> None:
    (tab,) = wifi_of_run(_run(tmp_path, [
        _move(317.5, OLD, NEW, code="ZL-NET-017"),
        _move(317.5, OLD, NEW),  # the same move, told twice
        # a card that is not in the test is only noted (GAP-253), the sender is no receiver
        _move(400.0, NEW, OLD, level="info"),
        _move(410.0, NEW, OLD, device="tx"),
        _move(None, NEW, OLD),  # before the test began
    ]))  # the wired receiver has no line  # fmt: skip
    assert (tab["device"], tab["rssi_min"], tab["mbps_min"]) == ("tab", -61, 430)
    assert _history(tab) == [(0.0, AP1, "5GHz", 149, 80, -48),  # its first box's lowest
                             (317.5, AP2, "2.4GHz", 7, None, -23.0)]  # fmt: skip


def test_a_move_in_the_first_box_does_not_hide_where_it_began(tmp_path: Path) -> None:
    """A box keeps where the receiver was last: the first box then says the new place."""
    (tab,) = wifi_of_run(_run(tmp_path, [_move(61.0, OLD, NEW)], BOXES[1:]))
    assert _history(tab)[0] == (0.0, AP1, "5GHz", 149, 80, -35.0)
    assert len(tab["history"]) == 2


def test_a_long_history_is_cut_and_says_so(tmp_path: Path) -> None:
    moves = [_move(10.0 * i, *((OLD, NEW) if i % 2 else (NEW, OLD))) for i in range(1, 200)]
    d = _run(tmp_path, moves)
    (tab,) = wifi_of_run(d)
    assert len(tab["history"]) == HISTORY_MAX and tab["more"] == 200 - HISTORY_MAX
    r = {"run_id": d.name, "verdict": "FAIL", "devices": [], "verdict_details": []}
    assert f"and {200 - HISTORY_MAX} more" in render_html(r, {}, None, [tab])


def test_no_wireless_receiver_no_part(tmp_path: Path) -> None:
    assert wifi_of_run(_run(tmp_path, [], [None])) == []
    assert wifi_of_run(tmp_path / "nothing") == []


def test_the_report_begins_with_the_signal(tmp_path: Path) -> None:
    d = _run(tmp_path, [_move(317.5, OLD, NEW)])
    devices = [{"device": x, "ch": n, "cells": [], "colors": {}, "loss_total": 0}
               for n, x in enumerate(("tab", "rx"), start=1)]  # fmt: skip
    r = {"run_id": d.name, "verdict": "FAIL", "devices": devices, "verdict_details": []}
    write_report(d, r, {})
    page = (d / "report.html").read_text("utf-8")
    at = page.index("Wi-Fi of the wireless receivers")
    assert page.index("measured") < at < page.index("Time range")  # 11-ui: before the results
    part = page[at : page.index("Time range")]
    assert "-61 dBm" in part and "430 Mbps" in part and AP2 in part and "5m 17s" in part
    table = page[page.index("<h2>Whole test") : page.index("<h2>Possible causes")]
    assert table.index("Lowest RSSI") < table.index("Lost packets")
    tab, rx = table.split("<tr>")[2:4]
    assert "-61 dBm" in tab and "dBm" not in rx  # nothing in a wired receiver's row
    none = render_html(r, {})  # nothing wireless known: no part, no column
    assert "Wi-Fi of the wireless receivers" not in none and "Lowest RSSI" not in none
    assert render_pdf(r, wifi_of_run(d)).startswith(b"%PDF")


def test_a_weak_signal_is_marked(tmp_path: Path) -> None:
    d = _run(tmp_path, [], [{**BOXES[0], "rssi_dbm_min": -74, "link_mbps_min": None}])
    r = {"run_id": d.name, "verdict": "PASS", "devices": [], "verdict_details": []}
    page = render_html(r, {}, None, wifi_of_run(d))
    assert "-74 dBm ⚠" in page and "below -70 dBm" in page


def test_why_a_box_is_not_green_says_its_signal_first() -> None:
    """The module marks the values that come before the reasons (``why``)."""

    def box(color: str, *values: dict[str, Any]) -> dict[str, Any]:
        return {"start_elapsed_s": 0, "duration_s": 300, "color": color,
                "reasons": ["network loss 3"], "values": list(values)}  # fmt: skip

    rssi = {"key": "rssi_min", "label": "RSSI min", "unit": "dBm", "value": -74, "why": True}
    lost = {"key": "lost", "label": "Lost", "unit": "", "value": 3}
    r = {"devices": [{"device": d, "ch": 1, "cells": [c]} for d, c in (
        ("red", box("red", rssi, lost)), ("yellow", box("yellow", rssi)),
        ("purple", box("purple", rssi)),  # the sender's or the receiver's own: not the air
        ("wired", box("red", lost)), ("unread", box("red", {**rssi, "value": None})))]}  # fmt: skip
    got = {x.split()[0]: x.split(": ", 1)[1] for x in cell_whys(r)}
    assert got == {"red": "RSSI min -74 dBm; network loss 3",
                   "yellow": "RSSI min -74 dBm; network loss 3", "purple": "network loss 3",
                   "wired": "network loss 3", "unread": "network loss 3"}  # fmt: skip
