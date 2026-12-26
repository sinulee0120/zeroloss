"""The wireless receivers' part of a report (11-ui 3 "RSSI" and "Wi-Fi channel", GAP-306).

2026-09-24 user: a wireless result is read from the signal first (far from the router the
rate falls and fewer packets get through), and a router moves its Wi-Fi channel by itself.
So the report says before its 5-minute results how low each wireless receiver's signal and
rate went, and every access point, channel and width it was on with the time it got there
(09 NET-016/017). A wired receiver has no line; without a wireless one there is no part.
The verdict is never touched.
"""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any

from controller.report_page import run_clock_zero
from controller.words import WEAK_RSSI_DBM, hms
from core.records.jsonl import read_jsonl

MOVES = ("ZL-NET-016", "ZL-NET-017")  # Wi-Fi channel, width or band; access point
SPOT = ("bssid", "band", "channel", "width_mhz")
HISTORY_MAX = 50  # rows per receiver; the rest are counted (events.log has them all)
RSSI_TIP = ("The reading right after the change. At the start: the lowest of its first "
            "5-minute box, or the last reading before a change in that box.")  # fmt: skip


def wifi_of_run(run_dir: Path) -> list[dict[str, Any]]:
    """Per wireless receiver: ``rssi_min``, ``mbps_min`` over the whole test and ``history``
    (``t`` run seconds, ``utc``, access point, band, channel, width, RSSI), the start first."""
    boxes: dict[str, list[dict[str, Any]]] = {}
    for s in read_jsonl(run_dir / "summaries.jsonl"):
        if isinstance(s.get("wifi"), dict):
            boxes.setdefault(str(s.get("device")), []).append(s)
    if not boxes:
        return []
    moves: dict[str, list[dict[str, Any]]] = {}
    for e in read_jsonl(run_dir / "events.log"):
        # info: a card that is not in the test, only noted (GAP-256)
        if (e.get("code") in MOVES and e.get("level") != "info"
                and isinstance(e.get("run_s"), int | float) and wifi_side(e, "after")):  # fmt: skip
            moves.setdefault(str(e.get("device")), []).append(e)
    zero = run_clock_zero(run_dir)
    out = []
    for device in sorted(boxes):
        mine = sorted(boxes[device], key=lambda s: float(s.get("start_elapsed_s") or 0))
        history = _history(mine[0], sorted(moves.get(device, []), key=lambda e: e["run_s"]), zero)
        out.append({
            "device": device, "rssi_min": _least(mine, "rssi_dbm_min"),
            "mbps_min": _least(mine, "link_mbps_min"), "history": history[:HISTORY_MAX],
            "more": max(0, len(history) - HISTORY_MAX),
        })  # fmt: skip
    return out


def wifi_side(event: dict[str, Any], side: str) -> dict[str, Any]:
    """The Wi-Fi ``before`` or ``after`` a move, as its event says it."""
    got = ((event.get("data") or {}).get(side) or {}).get("wifi")
    return got if isinstance(got, dict) else {}


def _least(boxes: list[dict[str, Any]], key: str) -> Any:
    return min((v for s in boxes if (v := s["wifi"].get(key)) is not None), default=None)


def _history(first: dict[str, Any], moves: list[dict[str, Any]],
             zero: str | None) -> list[dict[str, Any]]:  # fmt: skip
    """Where it was, from the start on. A box says where the receiver was last, so a move
    inside the first box is undone by that move's own reading before it."""
    box, before = first["wifi"], wifi_side(moves[0], "before") if moves else {}
    ends = float(first.get("start_elapsed_s") or 0) + float(first.get("duration_s") or 0)
    if moves and moves[0]["run_s"] <= ends:
        start = {**{x: before.get(x) for x in SPOT}, "rssi_dbm": before.get("rssi_dbm")}
    else:
        start = {x: before.get(x) if box.get(x) is None else box[x] for x in SPOT}
        start["rssi_dbm"] = box.get("rssi_dbm_min")
    out = [{"t": 0.0, "utc": zero, **start}]
    for e in moves:
        now, last = wifi_side(e, "after"), out[-1]
        if all(now.get(x) in (None, last[x]) for x in SPOT):
            continue  # NET-016 and NET-017 tell one move each in its own words
        out.append({"t": float(e["run_s"]), "utc": e.get("ts_utc"),
                    **{x: now.get(x) for x in SPOT}, "rssi_dbm": now.get("rssi_dbm")})  # fmt: skip
    return out


def _unit(value: Any, unit: str) -> str:
    return "—" if value is None else f"{value:g} {unit}"


def rssi_text(value: Any) -> str:
    return _unit(value, "dBm") + (" ⚠" if value is not None and value < WEAK_RSSI_DBM else "")


def rssi_html(value: Any) -> str:
    """The lowest signal; a weak one is marked and says so (11-ui 3, iptv R-04's limit)."""
    weak = value is not None and value < WEAK_RSSI_DBM
    tip = f" title='Weak Wi-Fi signal (below {WEAK_RSSI_DBM} dBm)'" if weak else ""
    return f"<span{tip}>{rssi_text(value)}</span>"


def rate_text(value: Any) -> str:
    return _unit(value, "Mbps")


def _clock(utc: Any) -> str:
    """The date and time on this PC's clock, "" when not known."""
    try:
        return f"{datetime.fromisoformat(str(utc)).astimezone():%Y-%m-%d %H:%M:%S}"
    except ValueError:
        return ""


def section(wifi: list[dict[str, Any]]) -> str:
    """④ of 11-ui's order: after what changed, before the 5-minute results."""
    if not wifi:
        return ""
    e, rows = html.escape, []
    for w in wifi:
        for i, h in enumerate(w["history"]):
            who = "<td></td>" * 3
            if i == 0:
                who = (f"<td>{e(str(w['device']))}</td><td>{rssi_html(w['rssi_min'])}</td>"
                       f"<td>{rate_text(w['mbps_min'])}</td>")  # fmt: skip
            rows.append(
                f"<tr>{who}<td>{hms(h['t'])}</td><td>{e(_clock(h['utc']))}</td>"
                f"<td>{e(str(h['bssid'] or '—'))}</td><td>{e(str(h['band'] or '—'))}</td>"
                f"<td>{e(str(h['channel'] or '—'))}</td><td>{_unit(h['width_mhz'], 'MHz')}</td>"
                f"<td>{_unit(h['rssi_dbm'], 'dBm')}</td></tr>"
            )
        if w.get("more"):
            rows.append(f"<tr><td></td><td colspan='9'>… and {w['more']} more changes "
                        "(events.log has them all)</td></tr>")  # fmt: skip
    return (
        "<h2>Wi-Fi of the wireless receivers</h2>"
        "<p>Read this first for a wireless result: packets get lost when the signal is weak, "
        "the rate is low or the router moves its Wi-Fi channel.</p>"
        "<div class='wide'><table><tr><th>Device</th><th>Lowest RSSI</th>"
        "<th>Lowest Wi-Fi rate</th><th>From (run time)</th><th>From (clock)</th>"
        "<th>Access point</th><th>Band</th><th>Wi-Fi channel</th><th>Width</th>"
        f"<th title='{e(RSSI_TIP)}'>RSSI then</th></tr>{''.join(rows)}</table></div>"
    )


def pdf_lines(wifi: list[dict[str, Any]]) -> list[str]:
    """The same, one line each for the PDF."""
    out = []
    for w in wifi:
        out.append(f"{w['device']}: lowest RSSI {rssi_text(w['rssi_min'])}, lowest Wi-Fi rate "
                   f"{rate_text(w['mbps_min'])}")  # fmt: skip
        out += [
            f"  - from {hms(h['t'])}: {h['band'] or '—'} Wi-Fi channel {h['channel'] or '—'}, "
            f"{_unit(h['width_mhz'], 'MHz')}, access point {h['bssid'] or '—'}, "
            f"RSSI {_unit(h['rssi_dbm'], 'dBm')}"
            for h in w["history"]
        ]
        if w.get("more"):
            out.append(f"  - and {w['more']} more changes (events.log)")
    return out
