"""IPTV cause analysis (docs/modules/iptv.md 2, implementation rules 2.4, 20 GAP-85).

``analyze(data)`` (``run_entry.analysis``) turns the 5-minute summaries, the run's
events (``run_s``) and, once fetched, the receivers' 1-second records into cause
candidates. Rules never change a verdict or a color: they only suggest where to look
next. A rule whose data is missing is listed in ``missing`` with the reason, never
silently left out. ``notes`` are facts of the records that are no cause (R-33).

``data``: ``summaries`` {device: [5-min summary]}, ``events`` [event with ``run_s``],
``seconds`` {"device|ch": [1-second line]} or None (not fetched yet), ``offsets``
{"device|ch": run_s - e} (timeline.json).
"""

from __future__ import annotations

import bisect
import itertools
import math
import statistics
from dataclasses import dataclass, field
from typing import Any

from core.blocks.link_monitor import ADDRESS, NO_ADDRESS, about_wifi
from modules.iptv import record_keys as rk
from modules.iptv.cell_rules import PDV_WARN_MS, PDV_WARN_WIFI_MS
from modules.iptv.run import SENDER_TROUBLE

RANK = {"high": 0, "medium": 1, "low": 2}
IGMP_PERIODS_S = (125.0, 260.0, 270.0)  # 05 1.11 (RFC 2236, 9776)
NEAR_S = 5.0
DELAY_JUMP_MS = 10.0  # R-22: a cell's delay excursion that goes with Wi-Fi retries
HELD_QUIET = 0.1  # R-23: a second the card got under this share of the usual packets
HELD_BURST = 2.0  # R-23: ... then over this many times the usual, with the PC's own drops
HELD_WITHIN_S = 10
NOT_FETCHED = "1-second records not fetched yet"
SENDER_BEFORE_S = 2.0  # the Controller's sender trouble window around each event (05 5.3)
SENDER_AFTER_S = 4.0
OTHER_MIN_B = 125_000  # R-17: other apps' bytes in a second at least 1 Mbps ...
OTHER_TIMES = 3  # ... and this many times the tablet's usual
OTHER_LATE_S = 3  # the app counts traffic up to this late (OtherTraffic.WINDOW - 1)
HOLD_RARE_N = 2  # R-26: a receiver with this few other hold episodes has rare ones
HOLD_MS = 60.0  # R-26: a second's delay this far over its 10 s floor: the Wi-Fi held it
HOLD_WITHIN_S = 2  # ... and a loss counted this soon after (the 1 s reorder window)
BEACON_MS = 102.4  # 100 TU, the usual Wi-Fi beacon interval
HOLD_MAX_MS = 2.5 * BEACON_MS  # longer is a stall (a scan, a lost link), not power save
STALL_BEFORE_S = 5  # R-26: a second with no packets this soon before the loss: a stall
STALL_MIN_S = 1.0  # R-27: this much of the stream (s) lost at once while still on the Wi-Fi
STALL_SHARED_S = 30.0  # R-27: stalls on two receivers this close are one trouble
MOVE_NEAR_S = 10.0  # R-20: a loss this near (s) a Wi-Fi channel, width or AP change
DROP_EDGE_S = 3.0  # R-31: the link is read once a second and a gap's loss is counted when
#                    packets are back (after the 1 s reorder window)
STALL_PEER_TINY = 2  # R-27: another receiver losing this few then is its own (GAP-272)
ASK_BEFORE_S = 10.0  # R-27: the router's questions stop this soon before a stall at most:
#                      it goes on sending for some seconds after the first one (GAP-322)
BURST_MIN = 2  # R-28: packets lost in a row (one at a time is R-22's)
SHARED_SHARE = 0.5  # R-29: others rose at least this share of the held one's rise: shared
JUMP_DB = 2  # R-33: a signal this far from the second before has jumped; a receiver's signal
JUMP_N = 3  # keeps jumping when it did so this many times ...
JUMP_WITHIN_S = 60.0  # ... within this on either side
JUMP_RECEIVERS = 2  # on fewer receivers than this it may be the receiver that was moved
JUMP_CHANCE = 0.05  # said when chance would gather the trouble as much this often at most ...
JUMP_BAD_N = 3  # ... and it came at least this many times ...
JUMP_APART_S = 10  # ... that far apart: bad seconds closer than this are one trouble
# multicast-only causes (IGMP joins and queries, snooping, M2U, DTIM): a primed unicast run
# (iptv 4.5) has none of them, so they are not candidates there
MULTICAST_ONLY = ("R-02", "R-03", "R-06", "R-13", "R-14", "R-15", "R-21")
PRIMED = "primed unicast run: no IGMP, snooping or M2U on this path"
LATER = "later phase (needs two runs to compare)"
RECEIVER_START = "/receiver/start"


@dataclass(frozen=True)
class Loss:
    """One loss event: lost seconds in a row on one receiver (iptv 2.4)."""

    device: str
    ch: int
    start_s: float  # run_s of the first lost second
    end_s: float
    lost: int


@dataclass
class Out:
    findings: list[dict[str, Any]]
    missing: list[dict[str, str]]
    notes: list[dict[str, Any]] = field(default_factory=list)  # facts, not causes (R-33)

    def add(
        self,
        rule: str,
        category: str,
        confidence: str,
        text: str,
        devices: list[str],
        at_s: float | None = None,
    ) -> None:
        self.findings.append(
            {
                "rule": rule,
                "category": category,
                "confidence": confidence,
                "text": text,
                "devices": sorted(set(devices)),
                "at_s": None if at_s is None else round(at_s, 1),
            }
        )

    def lack(self, rule: str, why: str) -> None:
        self.missing.append({"rule": rule, "why": why})


# ---------------------------------------------------------------- inputs


def _cells(summaries: dict[str, list[dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    return [(dev, s) for dev, rows in summaries.items() for s in rows]


def _wireless(summaries: dict[str, list[dict[str, Any]]]) -> dict[str, bool]:
    """A receiver is wireless when its summaries carry Wi-Fi values (02 6 ``wifi``)."""
    return {dev: any(s.get("wifi") for s in rows) for dev, rows in summaries.items()}


def _lost(s: dict[str, Any]) -> int:
    return int((s.get("loss") or {}).get("lost") or 0)


def _rssi_min(cells: list[dict[str, Any]]) -> int | None:
    values = [int(v) for s in cells if (v := (s.get("wifi") or {}).get("rssi_dbm_min")) is not None]
    return min(values, default=None)


def losses(seconds: dict[str, list[dict[str, Any]]], offsets: dict[str, float]) -> list[Loss]:
    """Loss events on the run clock. A receiver without an offset is left out."""
    out: list[Loss] = []
    for key, lines in seconds.items():
        if key not in offsets:
            continue
        device, _, ch = key.rpartition("|")
        rows = sorted((x for x in lines if x.get("type") == "s"), key=lambda x: x["e"])
        by_e = {int(x["e"]): x for x in rows}
        rates = sorted(int(x["rx"]) for x in rows if isinstance(x.get("rx"), int))
        short = 0.9 * rates[len(rates) // 2] if rates else 0.0
        run: list[dict[str, Any]] = []
        for line in rows:
            if int(line.get("lost") or 0) <= 0:
                continue
            if run and int(line["e"]) - int(run[-1]["e"]) > 1:
                out.append(_loss(device, ch, run, offsets[key], by_e, short))
                run = []
            run.append(line)
        if run:
            out.append(_loss(device, ch, run, offsets[key], by_e, short))
    return sorted(out, key=lambda x: x.start_s)


def _outage_start(by_e: dict[int, dict[str, Any]], e: int, short: float) -> int:
    """Where an outage began whose loss is counted at ``e``: a gap's loss is counted
    when packets come back (after the 1 s reorder window), so after 14 s of nothing it
    stood at the gap's end and two tablets that went silent in the same second were not
    "together" (R20261205-041321: R-05 missed). Back over the seconds with no or few
    packets, when at least one had none; else ``e``."""

    def rx(k: int) -> int | None:
        v = (by_e.get(k) or {}).get("rx")
        return v if isinstance(v, int) else None

    k = e
    if rx(e - 2) == 0:  # the second packets came back in may be full already
        k = e - 1
    start, silent = k, False
    while (v := rx(start - 1)) is not None and v < short:
        start -= 1
        silent = silent or v == 0
    return start if silent else e


def _loss(
    device: str, ch: str, run: list[dict[str, Any]], offset: float,
    by_e: dict[int, dict[str, Any]], short: float,
) -> Loss:  # fmt: skip
    first = int(run[0]["e"])
    return Loss(
        device,
        int(ch or 0),
        float(min(first, _outage_start(by_e, first, short))) + offset,
        float(run[-1]["e"]) + offset,
        sum(int(x.get("lost") or 0) for x in run),
    )


def _joins(events: list[dict[str, Any]]) -> list[tuple[str, int, float]]:
    """(device, ch, run_s) of every receiver start the Controller finished (2.4)."""
    out = []
    for e in events:
        d = e.get("data") or {}
        if str(d.get("step", "")).endswith(RECEIVER_START) and e.get("run_s") is not None:
            out.append((str(e.get("device", "")), int(d.get("ch") or 0), float(e["run_s"])))
    return out


def _at(events: list[dict[str, Any]], *codes: str) -> list[tuple[str, float]]:
    return [
        (str(e.get("device", "")), float(e["run_s"]))
        for e in events
        if e.get("code") in codes and e.get("run_s") is not None
    ]


def _test_links(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Events but the ones only noted: a card not in the test (the T460's home Wi-Fi, the
    sender's Wi-Fi the test turns off, GAP-253) changing is info (2026-12-04, GAP-256)."""
    return [e for e in events if e.get("level") != "info"]


def _near_period(x: float) -> bool:
    return any(abs(x - p) <= NEAR_S for p in IGMP_PERIODS_S) or (
        x > 0 and abs(x - 125.0 * round(x / 125.0)) <= NEAR_S and round(x / 125.0) >= 1
    )


# ---------------------------------------------------------------- rules


def _from_summaries(
    out: Out,
    summaries: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    clips: list[dict[str, Any]] | None = None,
) -> None:
    wifi = _wireless(summaries)
    wired = [d for d, w in wifi.items() if not w]
    wireless = [d for d, w in wifi.items() if w]
    cells = _cells(summaries)
    # R-07: the receiver's own drops explain the loss (purple, 05 5.3)
    own = [
        d
        for d, s in cells
        if _lost(s) and int((s.get("loss") or {}).get("host_drop_loss") or 0) >= _lost(s)
    ]
    if own:
        out.add(
            "R-07",
            "Receiver",
            "high",
            "Receiver dropped the packets itself: its own drops cover the loss "
            f"({', '.join(sorted(set(own)))}). Not the router (purple). Next: check the "
            "receiver's CPU and other programs.",
            own,
        )
    # R-09: loss that falls inside the sender's trouble windows (05 5.3 split)
    sender = [d for d, s in cells if int((s.get("trouble") or {}).get("sender_lost") or 0) > 0]
    if sender:
        n = sum(int((s.get("trouble") or {}).get("sender_lost") or 0) for _, s in cells)
        out.add(
            "R-09",
            "Sender",
            "high",
            f"{n} lost packets fell while the sender was unstable. Sender-side cause "
            "(purple). Next: check the sender PC's CPU and disk records.",
            sender,
        )
    # R-16: the same sequence number arrived twice or more
    dup = [d for d, s in cells if int((s.get("loss") or {}).get("duplicates") or 0) > 0]
    if dup:
        n = sum(int((s.get("loss") or {}).get("duplicates") or 0) for _, s in cells)
        out.add(
            "R-16",
            "Router",
            "medium",
            f"{n} duplicate packets arrived. The router may send both the multicast and "
            "its M2U copy. Next: check the M2U setting.",
            dup,
        )
    _single_air_losses(out, cells, wifi, offsets, clips or [])
    if not wireless:
        for rule in ("R-03", "R-04", "R-12", "R-13"):
            out.lack(rule, "no wireless receiver in this run")
        return
    lost_by = {d: sum(_lost(s) for dd, s in cells if dd == d) for d in wifi}
    rssi: dict[str, int | None] = {d: _rssi_min([s for dd, s in cells if dd == d])
                                   for d in wireless}  # fmt: skip
    if not wired:
        out.lack("R-03", "no wired receiver to compare with")
        out.lack("R-12", "no wired receiver to compare with")
    else:
        strong = [d for d in wireless if lost_by[d] > 0 and (rssi[d] or -999) >= -65]
        if strong and all(lost_by[d] == 0 for d in wired):
            out.add(
                "R-03",
                "Router",
                "high",
                "Only wireless receivers lost packets while the signal was good "
                "(RSSI at least -65 dBm) and the wired ones lost none. Router wireless multicast "
                "(M2U) suspected. Next: check M2U.",
                strong,
            )
        late = {
            d: sum(
                int((s.get("loss") or {}).get(k) or 0)
                for dd, s in cells
                if dd == d
                for k in ("reordered_recovered", "late_discarded")
            )
            for d in wifi
        }
        slow = [d for d in wireless if late[d] > 0]
        if slow and all(late[d] == 0 for d in wired):
            out.add(
                "R-12",
                "Router/Environment",
                "medium",
                "Wireless receivers got late or out-of-order packets and the wired ones did "
                "not: Wi-Fi retries or batching delay them.",
                slow,
            )
    weak = [
        d
        for d, s in cells
        if d in wireless
        and _lost(s)
        and (s.get("wifi") or {}).get("rssi_dbm_min") is not None
        and int((s.get("wifi") or {})["rssi_dbm_min"]) < -70
    ]
    if weak:
        out.add(
            "R-04",
            "Environment",
            "medium",
            "Loss came with a weak Wi-Fi signal (below -70 dBm). Distance or interference "
            "matters here; the red stays red. Next: test closer to the router.",
            weak,
        )
    jumpy = [
        d
        for d, s in cells
        if d in wireless
        and lost_by[d] == 0
        and float((s.get("jitter") or {}).get("max_ms") or 0) > 50
    ]
    if jumpy:
        out.add(
            "R-13",
            "Router",
            "medium",
            "No loss, but wireless jitter went over 50 ms: the router may hold multicast "
            "for power save (DTIM). Next: check whether M2U is used.",
            jumpy,
        )


def _delay_variation(jit: dict[str, Any]) -> float | None:
    """The cell's delay variation (iptv 2.1 R-22), as its color uses it: the largest
    10-second window, else (older summaries) high - low. 2026-11-27 R20261127-011120: it
    was the larger of |high| and |low|, the delay from the first packet: ~17 ms on a PC
    and ~90 ms on a tablet with nothing moving, so the rule's condition always held and
    its "delay jump of 30~71 ms" was no jump (the windows were 16~17 ms)."""
    w = jit.get("pdv_window_ms")
    if isinstance(w, int | float):
        return float(w)
    hi, lo = jit.get("delay_high_ms"), jit.get("delay_low_ms")
    if isinstance(hi, int | float) and isinstance(lo, int | float):
        return float(hi) - float(lo)
    return None


def _single_air_losses(
    out: Out,
    cells: list[tuple[str, dict[str, Any]]],
    wifi: dict[str, bool],
    offsets: dict[str, float],
    clips: list[dict[str, Any]] | None = None,
) -> None:
    """R-22 (2026-10-15 GAP-156, the 100 h runs of 10-10/11: "loss now and then, no cause
    found"): a Wi-Fi receiver loses one packet at a time, it dropped none itself, its
    Wi-Fi did not change (channel, AP) and the cell's delay jumped — the frame was lost
    over the air or in the router's Wi-Fi queue after its retries. From the 5-minute
    summaries alone, so it is found even when the 1-second records were not fetched."""
    hits: list[tuple[str, dict[str, Any]]] = []
    for d, s in cells:
        loss, w, jit = s.get("loss") or {}, s.get("wifi") or {}, s.get("jitter") or {}
        lost = _lost(s)
        if not lost or not wifi.get(d):
            continue
        single = int(loss.get("max_burst") or 0) <= 1 and int(loss.get("loss_events") or 0) == lost
        clean = int(loss.get("host_drop_loss") or 0) == 0
        steady = not (w.get("channel_changes") or w.get("bssid_changes"))
        jump = _delay_variation(jit)
        if single and clean and steady and jump is not None and jump >= DELAY_JUMP_MS:
            hits.append((d, s))
    if not hits:
        return
    n = sum(_lost(s) for _, s in hits)
    jumps = [_delay_variation(s.get("jitter") or {}) or 0.0 for _, s in hits]
    rssi = _rssi_min([s for _, s in hits])
    sig = f", signal {rssi} dBm" if rssi is not None else ""
    lo, hi = f"{min(jumps):.0f}", f"{max(jumps):.0f}"
    span = lo if lo == hi else f"{lo}~{hi}"  # 2026-12-05: "21~21 ms" in R20261205-144516
    # 2026-12-11 user ("R-22 바꿔"): it said "Router Wi-Fi", but the packets cannot tell the
    # router giving up from the receiver's Wi-Fi card missing them (the T460's USB card lost
    # 37 single packets in 5.7 h where the tablets on the same router and channel lost 3
    # and 1, and its drop counters do not see what a USB card loses inside)
    who = sorted({d for d, _ in hits})
    several = (f" More than one receiver ({', '.join(who)}) lost packets this way: the "
               "router's side is the likelier." if len(who) > 1 else "")  # fmt: skip
    let_go = _let_go(clips or [], set(who))
    out.add(
        "R-22",
        "Wi-Fi link",
        "medium",
        f"{n} packet(s) lost one at a time in {len(hits)} box(es), each with a delay jump "
        f"of {span} ms; the receiver dropped none and its Wi-Fi did "
        f"not change{sig}. The frames were lost on the Wi-Fi between the router and this "
        "receiver: the router gave up after its retries (or dropped them from its Wi-Fi "
        "queue), or the receiver's Wi-Fi card missed them; the packets cannot tell which."
        f"{let_go}{several} Next: run again with another Wi-Fi card in that receiver, compare a "
        "wired receiver at the same time, and check the router's Wi-Fi retry counters.",
        sorted({d for d, _ in hits}),
        min(_run_s(d, s, offsets) for d, s in hits),
    )


def _let_go(clips: list[dict[str, Any]], devices: set[str]) -> str:
    """2026-12-11 (R20261211-200116, user "패턴만 알림"): the packet clips that show the
    stream held, then the pause's worth let go at once (evidence ``released``). An air
    capture found the T460's card holding it while the router sent on; the clip alone
    cannot tell the card from the router holding it, so it is said, not judged."""
    seen = [m for c in clips if str(c.get("device")) in devices
            for m in c.get("missing") or []
            if isinstance(m, dict) and int(m.get("count") or 1) == 1]  # one at a time  # fmt: skip
    held = [m for m in seen if m.get("released")]
    if not held:
        return ""
    gaps = [float(m.get("gap_ms") or 0) for m in held]
    came = [int(m.get("after") or 0) for m in held]

    def span(lo: float, hi: float) -> str:
        return f"{lo:.0f}" if f"{lo:.0f}" == f"{hi:.0f}" else f"{lo:.0f}~{hi:.0f}"

    return (f" In {len(held)} of {len(seen)} packet clip(s) nothing came for "
            f"{span(min(gaps), max(gaps))} ms, then {span(min(came), max(came))} packets "
            "within 2 ms, the pause's worth at once: the stream was held and let go short. "
            "The receiver's Wi-Fi card or the router held it; an air capture tells which "
            "(the router sending on meanwhile: the card).")  # fmt: skip


def _run_s(device: str, cell: dict[str, Any], offsets: dict[str, float]) -> float:
    """A box's start on the run clock, as the report page places it (its own start plus
    its receiver's offset). 2026-12-11 review: R-22 said the receiver's own start, ~30 s
    early, so a range picked around its box left the finding out."""
    key = f"{device}|{cell.get('ch')}"
    off = offsets.get(key)
    if off is None:  # a box with no channel: the receiver's only offset, if one
        mine = [v for k, v in offsets.items() if k.rpartition("|")[0] == device]
        off = mine[0] if len(mine) == 1 else 0.0
    return float(cell.get("start_elapsed_s") or 0) + off


# 09 RCV-019 / TAB-015: the player never showed a picture, and what R-18 says of it
NO_PLAYER = {
    "ZL-RCV-019": "{names}: the player never started ({why}): the receiver PC's Agent "
                  "Desktop, not the network. Next: the Desktop's window and desktop.log on "
                  "that PC (an update that finished after it started is read again now).",
    "ZL-TAB-015": "{names}: no picture on the tablet ({why}): its player or its screen, not "
                  "the network. Next: unlock it, close other video apps on it and keep the "
                  "ZeroLoss app in front.",
}  # fmt: skip


def _from_events(out: Out, events: list[dict[str, Any]], got: set[str] | None = None) -> None:
    """``got``: receivers whose cells counted packets (R-01 is "no receiver" only if none)."""
    no_player_why = {str(e.get("device", "")): (str(e.get("code")), str(e.get("text", "")))
                     for e in events if e.get("code") in NO_PLAYER}  # fmt: skip
    no_player = set(no_player_why)
    for rule, codes, text in (
        (
            "R-01",
            ("ZL-NET-003",),
            "No receiver got the test stream: multicast does not pass "
            "WAN → LAN. Next: IGMP proxy (NAT) or snooping (Bridge), the sender address and TTL.",
        ),
        (
            "R-14",
            ("ZL-NET-005",),
            "The old group kept coming after a channel change: IGMP "
            "leave is not handled. Next: check fast leave on the router.",
        ),
        (
            "R-15",
            ("ZL-NET-006",),
            "A group nobody joined arrived: snooping looks off and multicast floods every port.",
        ),
        (
            "R-18",
            ("ZL-RUN-009", *NO_PLAYER),
            "A receiver never became steady at the start. Next: see "
            "which step stopped (first packet, PAT, picture) in the start-up record.",
        ),
    ):
        hits = _at(events, *codes)
        if rule == "R-01":
            # 2026-12-10 (R20261210-205154): tablet-1 was on no Wi-Fi at all and R-01 said
            # multicast does not reach Wi-Fi receivers; a receiver off the network is not
            # the router's (its TAB-005 says so)
            off = {str(e.get("device", "")) for e in events if e.get("code") == "ZL-TAB-005"
                   and "not connected to any Wi-Fi" in str(e.get("text", ""))}  # fmt: skip
            hits = [(d, t) for d, t in hits if d not in off and d not in no_player]
        if rule == "R-18" and hits and no_player & {d for d, _ in hits}:
            # GAP-266 (R20261212-175251): t460-rx's Agent Desktop had no iptv player (RCV-019);
            # R-01 blamed multicast and R-18 named no step
            # GAP-304: a tablet's too (TAB-015), each kind with its own next step
            text = " ".join(
                NO_PLAYER[code].format(
                    names=", ".join(sorted(set(who))), why=no_player_why[who[0]][1]
                )
                for code in NO_PLAYER
                if (who := [d for d, _ in hits if no_player_why.get(d, ("",))[0] == code])
            )
        others = sorted((got or set()) - {d for d, _ in hits})
        if rule == "R-01" and hits and others:
            # 2026-12-04 (R20261204-193702): the wired PC got the stream, the Wi-Fi tablets
            # nothing, and it said "No receiver got the test stream"
            names = ", ".join(sorted({d for d, _ in hits}))
            text = (f"{names} got no stream while {', '.join(others)} did: multicast reaches "
                    "some receivers and not these (often Wi-Fi ones: no IGMP proxy or M2U "
                    "towards Wi-Fi). Next: compare their links; S-18 Auto starts again "
                    "primed when only tablets miss it.")  # fmt: skip
        if hits:
            conf = "high"
            out.add(
                rule,
                "Router" if rule != "R-18" else "Start-up",
                conf,
                text,
                [d for d, _ in hits],
                min(t for _, t in hits),
            )


def _from_seconds(out: Out, data: dict[str, Any]) -> None:
    seconds, offsets = data.get("seconds"), data.get("offsets") or {}
    rules = ("R-02", "R-05", "R-05a", "R-06", "R-08", "R-10", "R-17", "R-19", "R-20", "R-21",
             "R-24", "R-26", "R-27", "R-28", "R-29", "R-30", "R-31", "R-32",
             "R-33")  # fmt: skip
    if seconds is None:
        for rule in rules:
            out.lack(rule, NOT_FETCHED)
        return
    events = data.get("events") or []
    # 2026-12-12 (R20261212-093722: the sender's Wi-Fi card reset for 17 s and every pacer
    # fell behind; the boxes were rightly purple and R-09 said so, but R-05 named the
    # router's shared path, R-28 the T460's Wi-Fi, R-26 power save and R-29 "the sender PC
    # (it reported no trouble)"): the seconds in the sender's trouble windows are R-09's
    trouble = _sender_windows(events)
    data = {**data, "sender_windows": trouble}
    lost = [x for x in losses(seconds, offsets)
            if not _in_sender(trouble, x.device, x.ch, x.start_s)]  # fmt: skip
    joins = _joins(events)
    receivers = {k.rpartition("|")[0] for k in seconds}
    # GAP-313: losses a rule here takes for the router's or the link's; R-24 ("not the
    # router") leaves them out: it stood next to R-20 "the router moved its channel" for the
    # same loss. ``likely`` ones (R-02, R-05, R-06, by their time only) give way to a scan
    named: set[Loss] = set()
    likely: set[Loss] = set()
    # R-02: loss starts about one membership interval after the join
    if not joins:
        out.lack("R-02", "no receiver join time in the run events")
    else:
        hit = []
        for x in lost:
            last = max((t for d, ch, t in joins if d == x.device and t <= x.start_s), default=None)
            if last is not None and (
                250 <= x.start_s - last <= 275 or _near_period(x.start_s - last)
            ):
                hit.append((x, x.start_s - last))
        likely |= {x for x, _ in hit}
        if hit:
            x, gap = hit[0]
            out.add(
                "R-02",
                "Router",
                "high",
                f"Loss began {gap:.0f} s after the join ({x.device}), about one IGMP "
                "membership interval (260-270 s) or a query period. Next: check that the "
                "router sends IGMP queries (capture).",
                [h.device for h, _ in hit],
                x.start_s,
            )
    # R-05 / R-05a: two or more receivers start losing within ±1 s
    if len(receivers) < 2:
        out.lack("R-05", "only one receiver")
        out.lack("R-05a", "only one receiver")
        out.lack("R-06", "only one receiver")
    else:
        together = _together(lost, 1.0)
        if together:
            devs, t = together
            out.add(
                "R-05",
                "Router",
                "high",
                f"{len(devs)} receivers started losing within 1 s of each other at "
                f"{t:.0f} s: a problem in the router's shared path.",
                sorted(devs),
                t,
            )
            down = {d for d, tt in _at(_test_links(events), "ZL-NET-015") if abs(tt - t) <= NEAR_S}
            if down and down >= devs:
                out.add(
                    "R-05a",
                    "Router",
                    "high",
                    "All links dropped at the same time as the loss: the router restarted? "
                    "Next: check its log and uptime.",
                    sorted(down),
                    t,
                )
        likely |= _at_once(lost, 1.0)
        near = [x for x in lost for d, _, t in joins if d != x.device and abs(x.start_s - t) <= 2]
        likely |= set(near)
        if near:
            out.add(
                "R-06",
                "Router",
                "medium",
                "Loss began when another receiver joined or changed channel: the router's "
                "snooping table update affects others.",
                [x.device for x in near],
                near[0].start_s,
            )
    named |= _stall_alone(out, data, lost, seconds, offsets)
    waited = (set() if data.get("multicast_path") == "primed"  # no IGMP there: R-31's
              else _igmp_wait(out, lost, seconds, offsets, events))  # fmt: skip
    drops, moves = _wifi_drops(events), _at(_test_links(events), "ZL-NET-016", "ZL-NET-017")
    _wifi_lost(out, lost, seconds, offsets, [x for x in drops if (x[0], x[1]) not in waited],
               moves, _stop_at(events))  # fmt: skip
    named |= {x for x in lost for d, a, b in drops if d == x.device and _in_drop(x, a, b)}
    named |= {x for x in lost for d, t in moves if d == x.device and _around(x, t, MOVE_NEAR_S)}
    _alone(out, lost, seconds, offsets, named, likely)
    _held_and_released(out, seconds, offsets, events)
    _power_save_hold(out, data, seconds, offsets)
    _bursts_alone(out, data, seconds, offsets)  # after R-26: its held seconds are its own
    _delay_hold(out, data, seconds, offsets)
    _other_traffic(out, seconds, offsets)
    wifi = _wireless(dict(data.get("summaries") or {}))
    clean = _playback(out, seconds, offsets, _stop_at(events), wifi)
    _out_of_order(out, seconds, offsets, _stop_at(events), trouble)
    _other_card(out, seconds, offsets, _stop_at(events))
    _signal_note(out, seconds, offsets, trouble, _stop_at(events))
    _periodic(out, lost, clean)
    for rule, codes, window, text in (
        (
            "R-19",
            ("ZL-NET-013", "ZL-NET-015"),
            None,
            "Loss began after a link speed drop or "
            "link loss. Next: change the cable or port and test again (it may be the router port).",
        ),
        (
            "R-20",
            ("ZL-NET-016", "ZL-NET-017"),
            MOVE_NEAR_S,
            "Wireless loss came around a Wi-Fi channel, "
            "width or access point change. Next: fix the router's Wi-Fi channel and compare.",
        ),
    ):
        # 2026-12-04 (R20261204-181557): the T460's home Wi-Fi card, not in the test, went
        # down and up ~40 times; noted as info, it still made R-19 "high" for Wi-Fi losses
        linked = _test_links(events)
        if rule == "R-19":  # a Wi-Fi card's is R-20/R-21/R-31's, not a cable's
            linked = [e for e in linked if not about_wifi(e.get("data") or {})]
        marks = _at(linked, *codes)
        # 2026-11-26 review: a receiver's own link explains only its own loss; another
        # receiver's cable or Wi-Fi did not (the sender's, or any other PC's, may: all)
        hits = [
            x
            for x in lost
            for d, t in marks
            if (d == x.device or d not in receivers)
            and ((window is None and 0 <= x.start_s - t <= 300)
                 or (window is not None and _around(x, t, window)))
        ]  # fmt: skip
        if hits:
            out.add(
                rule,
                "Link" if rule == "R-19" else "Router Wi-Fi",
                "high",
                text,
                [x.device for x in hits],
                hits[0].start_s,
            )


def _sender_windows(events: list[dict[str, Any]]) -> list[tuple[float, float, int | None]]:
    """(start, end, channel or None for all) on the run clock of the sender's trouble, as
    the Controller splits the boxes (05 5.3): each event's second, 2 s before to 4 s after;
    a dead sender (SND-005) until an event clears it."""
    out: list[tuple[float, float, int | None]] = []
    for i, e in enumerate(events):
        code, t = e.get("code"), e.get("run_s")
        if code not in SENDER_TROUBLE or not isinstance(t, int | float):
            continue
        data = e.get("data") or {}
        ch = data.get("ch") if isinstance(data.get("ch"), int) else None
        end = float(t) + SENDER_AFTER_S
        if code == "ZL-SND-005":
            back = [float(x["run_s"]) for x in events[i + 1 :]
                    if code in ((x.get("data") or {}).get("clears") or [])
                    and isinstance(x.get("run_s"), int | float)]  # fmt: skip
            end = back[0] + SENDER_AFTER_S if back else math.inf
        out.append((float(t) - SENDER_BEFORE_S, end, ch))
    return out


def _in_sender(
    windows: list[tuple[float, float, int | None]], device: str, ch: str | int | None, t: float
) -> bool:
    """Is run time ``t`` of this receiver's channel in a sender trouble window (one with no
    channel is every receiver's)? ``device`` is for the callers' reading only."""
    c = int(ch) if isinstance(ch, int) or (isinstance(ch, str) and ch.isdigit()) else None
    return any(a <= t <= b for a, b, w in windows if w is None or c is None or w == c)


def _alone(out: Out, lost: list[Loss], seconds: dict[str, list[dict[str, Any]]],
           offsets: dict[str, float], named: set[Loss], likely: set[Loss]) -> None:  # fmt: skip
    """R-24 (2026-10-24 user: "공유기 문제가 아닌데 공유기 문제로 돌리지 않게"): a receiver
    lost packets while another receiver on the same channel got every one -> the cause is
    on that receiver's side (its Wi-Fi, the device), not the router or the sender. A
    tablet that scanned for Wi-Fi in those seconds (``wsc``, TAB-018) is named. A loss that
    has a cause of its own does not clear the router (GAP-313): one in ``named`` (the router
    moved its Wi-Fi, the link was lost, a stall) never, one in ``likely`` (two receivers at
    once, about an IGMP interval after the join) unless the tablet scanned then."""
    # on the run clock: each receiver's seconds start at its own fraction (offsets like
    # 28.032 and 28.422), so a peer's seconds are the ones that overlap the loss, never
    # the same keys (2026-11-26: R-24 never fired on a real run, R20261122-223747)
    by_key = {
        k: sorted(((int(x["e"]) + offsets[k], x) for x in v if x.get("type") == "s"),
                  key=lambda tx: tx[0])
        for k, v in seconds.items() if k in offsets
    }  # fmt: skip
    hits: list[tuple[Loss, list[str], bool]] = []
    for x in lost:
        if x in named:
            continue
        peers = []
        for key, at in by_key.items():
            dev, _, ch = key.rpartition("|")
            if dev == x.device or int(ch or 0) != x.ch:
                continue
            window = _overlapping(at, x.start_s, x.end_s)
            whole = len(window) >= round(x.end_s - x.start_s) + 1  # no second missing
            if whole and all(int(r.get("lost") or 0) == 0 and int(r.get("rx") or 0) > 0
                             for r in window):  # fmt: skip
                peers.append(dev)
        if peers:
            mine = by_key.get(f"{x.device}|{x.ch}", [])
            scanned = any(int(r.get("wsc") or 0) > 0
                          for r in _overlapping(mine, x.start_s - 1, x.end_s + 1))  # fmt: skip
            if scanned or x not in likely:
                hits.append((x, peers, scanned))
    if not lost:
        out.lack("R-24", "no loss")
        return
    if not hits:
        out.lack(
            "R-24",
            "no loss while another receiver on the same channel got everything"
            + (" (but those with a cause of their own)" if named or likely else ""),
        )
        return
    devices = sorted({x.device for x, _, _ in hits})
    scans = sum(1 for _, _, s in hits if s)
    x, peers, _ = hits[0]
    why = (f" {scans} of them in seconds the tablet scanned for Wi-Fi: its radio left the "
           "channel (TAB-018).") if scans else ""  # fmt: skip
    if len(devices) == 1:
        where = (f"{len(hits)} loss burst(s) on {devices[0]} only, while {', '.join(peers)} "
                 "on the same channel got every packet")  # fmt: skip
    else:  # each burst on one receiver, at different times (R20261122-223747)
        count = {d: sum(1 for y, _, _ in hits if y.device == d) for d in devices}
        each = ", ".join(f"{d} {n}" for d, n in sorted(count.items(), key=lambda kv: -kv[1]))
        where = (f"{len(hits)} loss burst(s), each on one receiver only while the others on "
                 f"its channel got every packet ({each})")  # fmt: skip
    out.add(
        "R-24",
        "Receiver",
        "high",
        f"{where}: the cause is on that receiver's side (its Wi-Fi or the device), not the "
        f"router or the sender.{why} Next: check that receiver (its Wi-Fi scans, power "
        "saving, place).",
        devices,
        x.start_s,
    )


def _rate(lines: list[dict[str, Any]]) -> float:
    """The receiver's usual packets per second (the median second)."""
    rates = sorted(
        int(x["rx"]) for x in lines if x.get("type") == "s" and isinstance(x.get("rx"), int)
    )
    return float(rates[len(rates) // 2]) if rates else 0.0


def _stall_alone(
    out: Out,
    data: dict[str, Any],
    lost: list[Loss],
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
) -> set[Loss]:
    """R-27 (2026-12-05, R20261205-102044: tablet-1 got nothing for 8 s and lost 28,825,
    a red cell with no candidate at all: the other receivers were on other channels, so
    R-24 had no peer, and R-26 rightly leaves stalls out). A wireless receiver lost
    ``STALL_MIN_S`` or more of its stream at once while its Wi-Fi stayed connected (the
    seconds still carry its signal, no scan), and every other receiver got every packet
    then. Measured by the packets lost, not by seconds with none: R20261205-113841
    tablet-2 lost 1.6 s of its stream inside two thin seconds (425 and 1,042 packets) and
    R-26 called it a 75 ms beacon hold. Whether the router stopped sending to it or its
    Wi-Fi stopped taking them, the packets cannot tell: the tablet's evidence log has its
    radio's own counts. Returns the losses it named."""
    wifi = _wireless(dict(data.get("summaries") or {}))
    by_key = {
        k: sorted(((int(x["e"]) + offsets[k], x) for x in v if x.get("type") == "s"),
                  key=lambda tx: tx[0])
        for k, v in seconds.items() if k in offsets
    }  # fmt: skip
    # (loss, stream lost s, start run_s, seconds with none, lowest signal)
    stalls: list[tuple[Loss, float, float, int, int | None]] = []
    for x in lost:
        key = f"{x.device}|{x.ch}"
        rate = _rate(seconds.get(key, []))
        if not wifi.get(x.device) or rate <= 0 or x.lost / rate < STALL_MIN_S:
            continue
        gap = x.lost / rate
        start = min(x.start_s, x.end_s - math.ceil(gap))
        mine = _overlapping(by_key.get(key, []), start, x.end_s)
        if any(int(r.get("wsc") or 0) for r in mine):
            continue
        thin = [r for r in mine if int(r.get("rx") or 0) < 0.5 * rate]
        signal = [int(r["rssi"]) for r in thin if isinstance(r.get("rssi"), int)]
        if not thin or len(signal) < len(thin):
            continue  # it left the Wi-Fi (or the app was not reporting): not this
        none = sum(1 for r in thin if r.get("rx") == 0)
        stalls.append((x, gap, start, none, min(signal)))

    def near(a: tuple[Loss, float, float, int, int | None],
             b: tuple[Loss, float, float, int, int | None]) -> bool:  # fmt: skip
        """Two stalls on different receivers that overlap or follow within STALL_SHARED_S."""
        return (a[0].device != b[0].device and b[2] - a[0].end_s <= STALL_SHARED_S
                and a[2] - b[0].end_s <= STALL_SHARED_S)  # fmt: skip

    # 2026-12-05 review: two tablets whose stalls overlapped but began more than 1 s apart
    # were neither "together" (R-05) nor alone: no candidate. Another receiver stalling
    # near it does not take a stall away; any other loss then does (a shared-path loss)
    hits: list[tuple[Loss, float, float, int, int | None, list[str]]] = []
    for s in stalls:
        x, gap, start, none, rssi = s
        peers, all_fine = [], True
        for other, at in by_key.items():
            dev = other.rpartition("|")[0]
            if dev == x.device:
                continue
            window = _overlapping(at, start, x.end_s)
            whole = len(window) >= round(x.end_s - start) + 1
            if whole and all(int(r.get("lost") or 0) == 0 and int(r.get("rx") or 0) > 0
                             for r in window):  # fmt: skip
                peers.append(dev)
            elif whole and all(int(r.get("rx") or 0) > 0 for r in window) and sum(
                    int(r.get("lost") or 0) for r in window) <= STALL_PEER_TINY:  # fmt: skip
                # GAP-272 (R20261213-005845: tablet-2 lost 9,231 in a 2.8 s stall while
                # t460-rx lost one packet, its own R-22; the red box had no candidate): a
                # packet or two elsewhere is no shared-path loss
                continue
            elif not any(o[0].device == dev and near(s, o) for o in stalls):
                all_fine = False
        if all_fine:
            hits.append((x, gap, start, none, rssi, sorted(set(peers))))
    if not hits:
        return set()
    asked = _asked_in_vain(list(data.get("events") or []))

    def unanswered(h: tuple[Loss, float, float, int, int | None, list[str]]
                   ) -> tuple[str, float, float, int] | None:  # fmt: skip
        """GAP-322: the router's questions for this receiver that go with its stall."""
        return next((a for a in asked if a[0] == h[0].device and a[1] <= h[0].end_s
                     and a[2] >= h[2] - ASK_BEFORE_S), None)  # fmt: skip

    known = [h for h in hits if unanswered(h)]
    lead = (known or hits)[0]
    x, gap, start, none, rssi, peers = lead
    # GAP-263 (R20261212-170111): "tablet-2 ... (4 such stalls in the run)" read as
    # tablet-2's four; they were two on each tablet
    each: dict[str, int] = {}
    for h in hits:
        each[h[0].device] = each.get(h[0].device, 0) + 1
    per = ", ".join(f"{d} {n}" for d, n in sorted(each.items()))
    more = (f" ({len(hits)} such stalls in the run" + (f": {per})" if len(each) > 1 else ")")
            if len(hits) > 1 else "")  # fmt: skip
    empty = f", {none} s with no packet at all" if none else ""
    got = f"; {', '.join(peers)} got every packet then" if peers else ""
    # 2026-12-05 (R20261205-125746: tablet-1 stalled 1898-1910 s, tablet-2 1913-1920 s):
    # stalls on different receivers this close are one trouble, not each tablet's own
    ordered = sorted(hits, key=lambda h: h[2])
    pairs = [(a, b) for i, a in enumerate(ordered) for b in ordered[i + 1 :]
             if near(a[:5], b[:5])]  # fmt: skip
    shared = ""
    if pairs:
        a, b = pairs[0]
        how = ("at the same time" if b[2] < a[0].end_s
               else f"one after the other, {b[2] - a[0].end_s:.0f} s apart")  # fmt: skip
        # GAP-263: the second time they stalled together was not said
        starts = sorted(p[0][2] for p in pairs)  # pairs within 30 s are one episode
        times = 1 + sum(1 for u, v in itertools.pairwise(starts) if v - u > 30)
        again = f", {times} times in this run" if times > 1 else ""
        shared = (f" {a[0].device} and {b[0].device} stalled {how} ({a[2]:.0f} s and "
                  f"{b[2]:.0f} s{again}): a cause they share, the router's Wi-Fi, is likelier "
                  "than each receiver's own.")  # fmt: skip
    why = ("The router stopped sending to it, or its Wi-Fi stopped taking them: the packets "
           "cannot tell. Next: the tablet's evidence log (.txt) has its radio's own counts "
           "(on-time, tx, rx) for those seconds.")  # fmt: skip
    if row := unanswered(lead):
        # 2026-12-26 (R20261226-163211, GAP-322): 16 questions for tablet-1, none reached it
        share = f" So it was in {len(known)} of these {len(hits)} stalls." if len(hits) > 1 else ""
        why = (f"The router asked for its address {row[3]} times in a row from {row[1]:.0f} s "
               "and got no answer, so it stopped sending to it until the receiver itself spoke: "
               f"the router's Wi-Fi broadcasts do not reach it.{share} Next: a tablet's "
               "evidence log (.txt) names under PacketTracker the ones it heard.")  # fmt: skip
    out.add(
        "R-27",
        "Router Wi-Fi" if known else "Wi-Fi stall",
        "high" if known else "medium",
        f"{x.device} lost {gap:.1f} s of its stream at once at {start:.0f} s ({x.lost:,} "
        f"packets{empty}) while it stayed on the Wi-Fi (signal {rssi} dBm, no scan){got}"
        f"{more}. {why}{shared}",
        sorted({h[0].device for h in hits}),
        start,
    )
    return {h[0] for h in hits}


def _hold_times(rows: list[tuple[float, dict[str, Any]]]) -> list[float]:
    """Run times of the seconds whose delay rose a beacon-long hold over their 10 s floor
    (R-26's ``HOLD_MS`` .. ``HOLD_MAX_MS``)."""
    timed = [(t, r) for t, r in rows if isinstance(r.get("dlo"), int | float)
             and isinstance(r.get("dhi"), int | float)]  # fmt: skip
    out = []
    for i, (t, r) in enumerate(timed):
        floor = min(float(y["dlo"]) for _, y in timed[max(0, i - 10) : i + 1])
        if HOLD_MS <= float(r["dhi"]) - floor <= HOLD_MAX_MS:
            out.append(t)
    return out


def _bursts_alone(
    out: Out,
    data: dict[str, Any],
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
) -> None:
    """R-28 (2026-12-10, R20261205-231659: t460-rx lost 972 packets in 9 seconds, in runs
    of 14 to 438 at once, 9 red cells and no candidate at all: R-22 is one packet at a time,
    R-27 a second of the stream or more, and R-24 wants a receiver on the same channel). A
    wireless receiver lost short runs of packets (``BURST_MIN`` or more in a row, less than
    ``STALL_MIN_S`` of its stream) while it stayed on the Wi-Fi (signal, no scan), dropped
    none itself, and every other receiver got every packet then. Its own Wi-Fi link lost
    them: the router's Wi-Fi sending to it, or its Wi-Fi card (2026-12-05 the T460 on the
    same router and channel: its USB card lost one packet at a time, its internal card runs
    of up to 438); the packets cannot tell which."""
    wifi = _wireless(dict(data.get("summaries") or {}))
    by_key = {
        k: sorted(((int(x["e"]) + offsets[k], x) for x in v if x.get("type") == "s"),
                  key=lambda tx: tx[0])
        for k, v in seconds.items() if k in offsets
    }  # fmt: skip
    # device -> (run_s, lost, longest run, signal)
    hits: dict[str, list[tuple[float, int, int, int]]] = {}
    peers: dict[str, set[str]] = {}
    held_by = {d for f in out.findings if f["rule"] == "R-26" for d in f["devices"]}
    for key, rows in by_key.items():
        device = key.rpartition("|")[0]
        rate = _rate(seconds.get(key, []))
        if not wifi.get(device) or rate <= 0:
            continue
        holds = _hold_times(rows) if device in held_by else []
        for t, r in rows:
            lost, run = int(r.get("lost") or 0), int(r.get("mb") or 0)
            if run < BURST_MIN or lost / rate >= STALL_MIN_S or int(r.get("rx") or 0) <= 0:
                continue
            if (
                int(r.get("hd") or 0)
                or int(r.get("wsc") or 0)
                or not isinstance(r.get("rssi"), int | float)
            ):
                continue  # its own drop, its own scan, or off the Wi-Fi: not this
            if _in_sender(data.get("sender_windows") or [], device, key.rpartition("|")[2], t):
                continue  # the sender's trouble (R-09), 2026-12-12
            if any(0 <= t - h <= HOLD_WITHIN_S for h in holds):
                continue  # right after a beacon-long hold on a receiver R-26 named: its
            fine, got = True, set()
            for other, at in by_key.items():
                if other.rpartition("|")[0] == device:
                    continue
                window = _overlapping(at, t, t)
                if window and all(int(o.get("lost") or 0) == 0 and int(o.get("rx") or 0) > 0
                                  for o in window):  # fmt: skip
                    got.add(other.rpartition("|")[0])
                elif window:
                    fine = False  # another receiver lost then too: a shared path
            if fine and got:
                hits.setdefault(device, []).append((t, lost, run, int(r["rssi"])))
                peers.setdefault(device, set()).update(got)
    if not hits:
        return
    device = min(hits, key=lambda d: min(t for t, *_ in hits[d]))
    mine = hits[device]
    n = sum(lost for _, lost, _, _ in mine)
    runs = [run for _, _, run, _ in mine]
    # the receiver's busiest channel: its first one may have had no packets (a channel
    # change), and 0 here ended the whole analysis (2026-12-11 review)
    rate = max(_rate(seconds.get(k, [])) for k in by_key if k.rpartition("|")[0] == device)
    lo, hi = min(runs), max(runs)
    span = f"{lo}" if lo == hi else f"{lo}~{hi}"
    others = f" ({', '.join(sorted(set(hits) - {device}))} too)" if len(hits) > 1 else ""
    out.add(
        "R-28",
        "Wi-Fi link",
        "medium",
        f"{device} lost {n:,} packets in {len(mine)} second(s), in runs of {span} at once "
        f"(at most {hi / rate * 1000:.0f} ms of its stream){others}, while it stayed on the "
        f"Wi-Fi (signal {min(s for *_, s in mine)} dBm, no scan) and dropped none itself; "
        f"{', '.join(sorted(peers[device]))} got every packet then. Its own Wi-Fi link lost "
        "them: the router's Wi-Fi sending to it, or its Wi-Fi card; the packets cannot tell. "
        "Next: run again with another Wi-Fi card in that receiver, and check the router's "
        "retry counters for it.",
        sorted(hits),
        min(t for t, *_ in mine),  # the earliest, whichever channel (2026-12-11 review)
    )


def _rises(rows: list[tuple[float, dict[str, Any]]]) -> list[tuple[float, float]]:
    """(run time, how far the second's highest delay rose over its 10 s floor) per second."""
    timed = [(t, r) for t, r in rows if isinstance(r.get("dlo"), int | float)
             and isinstance(r.get("dhi"), int | float)]  # fmt: skip
    return [(t, float(r["dhi"]) - min(float(y["dlo"]) for _, y in timed[max(0, i - 10) : i + 1]))
            for i, (t, r) in enumerate(timed)]  # fmt: skip


def _said(rises: list[tuple[str, float]]) -> str:
    return ", ".join(f"{d} +{o:.0f} ms" for d, o in rises)


def _delay_hold(
    out: Out,
    data: dict[str, Any],
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
) -> None:
    """R-29 (2026-12-11 user "노란 칸 규칙 추가해"; R20261205-165529: tablet-1's box at
    15-20 min was yellow for a delay variation of 151 ms, no loss, and no candidate said
    why). A box yellow for its delay variation alone (over the Wi-Fi or DVB warning, no
    loss): the second whose delay rose most over its floor, and how far the other
    receivers rose then (over their own usual rise). Only it: its own Wi-Fi link held the
    packets (that one was 151 ms on tablet-1, the others +17 ms). All of them: the path
    they share (the sender PC, its cable or the router before its Wi-Fi)."""
    summaries = dict(data.get("summaries") or {})
    wifi = _wireless(summaries)
    by_key = {
        k: sorted(((int(x["e"]) + offsets[k], x) for x in v if x.get("type") == "s"
                   and isinstance(x.get("e"), int)), key=lambda tx: tx[0])
        for k, v in seconds.items() if k in offsets
    }  # fmt: skip
    rises = {k: _rises(v) for k, v in by_key.items()}
    usual = {k: statistics.median(h for _, h in v) for k, v in rises.items() if v}
    # (device, the second's run_s, its rise over usual, others' rises over usual)
    hits: list[tuple[str, float, float, dict[str, float]]] = []
    for device, cells in summaries.items():
        limit = PDV_WARN_WIFI_MS if wifi.get(device) else PDV_WARN_MS
        keys = [k for k in rises if k.rpartition("|")[0] == device]
        for c in cells:
            pdv = _delay_variation(c.get("jitter") or {})
            if pdv is None or pdv <= limit or _lost(c) or not keys:
                continue
            if int((c.get("trouble") or {}).get("sender_s") or 0):
                continue  # its variation came with the sender's trouble: purple, R-09's
            key = keys[0]
            start = float(c.get("start_elapsed_s") or 0) + offsets[key]
            mine = [(t, h) for t, h in rises[key]
                    if start <= t < start + float(c.get("duration_s") or 300)]  # fmt: skip
            if not mine:
                continue
            t, h = max(mine, key=lambda th: th[1])
            if _in_sender(data.get("sender_windows") or [], device, key.rpartition("|")[2], t):
                continue  # its biggest jump came with the sender's trouble (R-09)
            others = {}
            for k, v in rises.items():
                near = [x for u, x in v if abs(u - t) <= 1]
                if k.rpartition("|")[0] != device and near:
                    others[k.rpartition("|")[0]] = max(near) - usual[k]
            hits.append((device, t, h - usual[key], others))
    # one finding per receiver held alone, per set of receivers held together, and one
    # for all (2026-12-11 review, R20261205-231659: t460-rx's and tablet-1's boxes, each
    # held alone, made one finding worded from t460-rx's numbers only)
    groups: dict[tuple[str, ...], list[tuple[str, float, float, dict[str, float]]]] = {}
    for x in hits:
        device, _, over, others = x
        with_it = sorted(d for d, o in others.items() if o >= SHARED_SHARE * over)
        group: tuple[str, ...] = (("all",) if others and len(with_it) == len(others)
               else ("some", *sorted({device, *with_it})) if with_it
               else ("alone", device))  # fmt: skip
        groups.setdefault(group, []).append(x)
    order = {"alone": 0, "some": 1, "all": 2}
    for gkey in sorted(groups, key=lambda g: (order[g[0]], g)):
        kind = gkey[0]
        device, t, over, others = max(groups[gkey], key=lambda x: x[2])
        n = len(groups[gkey])
        who = sorted({d for d, *_ in groups[gkey]})
        names = f": {', '.join(who)}" if len(who) > 1 else ""
        boxes = f" ({n} such boxes{names})" if n > 1 else ""
        rose = sorted((d, o) for d, o in others.items() if o >= SHARED_SHARE * over)
        calm = sorted((d, o) for d, o in others.items() if o < SHARED_SHARE * over)
        head = (f"No loss, but the delay of {device} rose {over:.0f} ms over its usual in "
                "one second")  # fmt: skip
        if kind == "all":
            out.add("R-29", "Shared path", "medium",
                    f"{head}, and every other receiver rose with it ({_said(rose)}){boxes}. "
                    "The packets were held on the path they all share: the sender PC (it "
                    "reported no trouble), its cable, or the router itself. Next: compare "
                    "a wired receiver, and look at the router's load then.",
                    who, t)  # fmt: skip
        elif kind == "some":
            both = [device, *(d for d, _ in rose)]
            all_wifi = all(wifi.get(d) for d in both)
            out.add("R-29", "Router Wi-Fi" if all_wifi else "Shared path", "medium",
                    f"{head}, {_said(rose)} rose with it, {_said(calm)} much less{boxes}. "
                    + ("The router's Wi-Fi held the packets for those receivers together "
                       "(e.g. its power save buffering, or a busy channel); the sender "
                       "and the router's wired side were fine. Next: look at the router's "
                       "Wi-Fi power save and DTIM, and the channel's load then."
                       if all_wifi else "Something those receivers share held the "
                       "packets, not the sender. Next: look at what they share (a switch, "
                       "the router's Wi-Fi).")
                    + "", sorted({*who, *both}), t)  # fmt: skip
        else:
            rest = (f", while the others rose much less ({_said(calm)})" if others
                    else "; no other receiver to compare with")  # fmt: skip
            out.add("R-29", "Wi-Fi link" if wifi.get(device) else "Receiver link",
                    "medium" if others else "low",
                    f"{head}{rest}{boxes}. Its own link held the packets "
                    + ("(the router holding its frames, e.g. for power save, or its Wi-Fi "
                       "card); " if wifi.get(device) else "(its cable or network card); ")
                    + "not the sender or the shared path. Next: check that receiver's "
                    "power saving; if it comes back, run again with another card.",
                    who, t)  # fmt: skip


def _overlapping(at: list[tuple[float, dict[str, Any]]], start_s: float,
                 end_s: float) -> list[dict[str, Any]]:  # fmt: skip
    """The 1-second lines (run time of their start, line) that overlap [start_s, end_s + 1)."""
    return [r for t, r in at if start_s - 1 < t < end_s + 1]


def _power_save_hold(
    out: Out,
    data: dict[str, Any],
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
) -> None:
    """R-26 (2026-11-27, R20261122-223747: tablet-1 lost 37 packets in 11 seconds, no
    cause named). Every loss second came within 2 s of a second whose delay rose ~100 ms
    over its floor, about one beacon interval: the Wi-Fi held the stream for power save
    (the router buffering multicast to its DTIM beacon, or the receiver's own Wi-Fi power
    save). R-13 cannot see it: it wants no loss and the RFC 3550 jitter (1.2 ms there)."""
    wifi = _wireless(dict(data.get("summaries") or {}))
    hits: list[tuple[str, float, int, int, list[float]]] = []
    for key, lines in seconds.items():
        device = key.rpartition("|")[0]
        if not wifi.get(device):
            continue
        rows = sorted(
            (x for x in lines if x.get("type") == "s" and isinstance(x.get("e"), int)
             and isinstance(x.get("dlo"), int | float) and isinstance(x.get("dhi"), int | float)),
            key=lambda x: x["e"],
        )  # fmt: skip
        if len(rows) < 30:
            continue
        holds: dict[int, float] = {}
        for i, x in enumerate(rows):
            floor = min(float(y["dlo"]) for y in rows[max(0, i - 10) : i + 1])
            if HOLD_MS <= float(x["dhi"]) - floor <= HOLD_MAX_MS:
                holds[int(x["e"])] = float(x["dhi"]) - floor
        # 2026-12-04 (R20261204-223004: tablet-2 got nothing for 5 s, then lost 18,578,
        # named "held 83 ms, power save"): seconds with no packets carry no delay, so a
        # stall looked like the small hold in the second it ended. A loss that soon after a
        # second with no packets is the stall's, not a beacon's
        stalls = {int(x["e"]) for x in lines if x.get("type") == "s"
                  and isinstance(x.get("e"), int) and x.get("rx") == 0}  # fmt: skip
        # a second the tablet scanned for Wi-Fi is R-25's (its own choice), not this
        # 2026-12-05 (R20261205-113841: tablet-2 lost 5,187, 1.6 s of its stream, named
        # "held 75 ms"): a hold of at most HOLD_MAX_MS cannot lose more than that much of
        # the stream; a bigger loss is a stall (R-27), even without a second of nothing
        most = _rate(lines) * HOLD_MAX_MS / 1000 or math.inf  # no rate known: no bound
        trouble = data.get("sender_windows") or []
        ch = key.rpartition("|")[2]
        lost = [x for x in rows if 0 < int(x.get("lost") or 0) <= most
                and not int(x.get("wsc") or 0)
                and not _in_sender(trouble, device, ch, x["e"] + offsets.get(key, 0.0))
                and not any(x["e"] - STALL_BEFORE_S <= e < x["e"] for e in stalls)]  # fmt: skip
        held = [(x, h) for x in lost
                for h in [max((v for e, v in holds.items() if 0 <= x["e"] - e <= HOLD_WITHIN_S),
                              default=None)] if h is not None]  # fmt: skip
        # 2026-12-03 (R20261203-203518: tablet-1's only loss second came right after a lone
        # 230 ms hold; its other holds were one run of seconds at e76-81): one hold is
        # enough when holds are rare. Holds in a row are one episode
        episodes = sum(1 for e in holds if e - 1 not in holds and e - 2 not in holds)
        one = len(held) == 1 == len(lost) and episodes - 1 <= HOLD_RARE_N
        if (len(held) >= 2 and 2 * len(held) >= len(lost)) or one:
            at = float(held[0][0]["e"]) + offsets.get(key, 0.0)
            hits.append((device, at, len(held), len(lost), [h for _, h in held]))
    if not hits:
        return
    heights = [h for *_, hs in hits for h in hs]
    lo, hi = round(min(heights)), round(max(heights))
    span = f"{lo}" if lo == hi else f"{lo}~{hi}"
    who = ", ".join(f"{d} {n} of {m}" for d, _, n, m, _ in hits)
    # GAP-262 (R20261212-160502): a 217 ms hold read "about one beacon interval"
    b_lo, b_hi = (max(1, round(h / BEACON_MS)) for h in (min(heights), max(heights)))
    beacons = ("one beacon interval" if b_hi == 1 else
               f"{b_hi if b_lo == b_hi else f'{b_lo}~{b_hi}'} beacon intervals")  # fmt: skip
    unicast = data.get("multicast_path") == "primed"
    why = ("the receiver's own Wi-Fi power save (the router keeps its frames until it wakes)"
           if unicast else "the router holding multicast for its DTIM beacon, or the "
           "receiver's own Wi-Fi power save")  # fmt: skip
    check = ("the receiver's Wi-Fi power saving" if unicast else "M2U (multicast to "
             "unicast) and the DTIM period on the router, and the receiver's Wi-Fi power "
             "saving")  # fmt: skip
    out.add(
        "R-26",
        "Wi-Fi power save",
        "medium" if any(n >= 2 for _, _, n, _, _ in hits) else "low",
        f"Loss seconds right after the Wi-Fi held the stream for {span} ms, about "
        f"{beacons} ({BEACON_MS:g} ms each) ({who}): power "
        f"save, {why}. Next: check {check}.",
        sorted({d for d, *_ in hits}),
        min(t for _, t, *_ in hits),
    )


COMPARE_MIN_S = 600  # R-11: an earlier run counts when it measured at least 10 minutes


def _more_receivers(out: Out, data: dict[str, Any]) -> None:
    """R-11 (2026-11-28, "안만든거 다 만들어"; it was "later phase"): this run lost packets on
    its wireless receivers, and a run before it (``earlier``, the Controller's list: the
    last week) with fewer wireless receivers at the same quality and path lost none. The
    router's Wi-Fi airtime, or its multicast-to-unicast copying, runs out as receivers
    are added."""
    summaries = dict(data.get("summaries") or {})
    wifi = [d for d, w in _wireless(summaries).items() if w]
    if len(wifi) < 2:
        out.lack("R-11", "fewer than two wireless receivers in this run")
        return
    lost = sum(_lost(s) for d in wifi for s in summaries.get(d) or [])
    if not lost:
        return
    path = data.get("multicast_path")
    quality = data.get("quality")
    fewer = [r for r in data.get("earlier") or []
             if 1 <= len(r.get("wireless") or []) < len(wifi) and not int(r.get("lost") or 0)
             and float(r.get("measured_s") or 0) >= COMPARE_MIN_S
             and r.get("multicast_path") == path
             and (quality is None or r.get("quality") == quality)]  # fmt: skip
    if not fewer:
        out.lack("R-11", "no earlier run this week with fewer wireless receivers and no loss "
                         "at this quality")  # fmt: skip
        return
    best = min(fewer, key=lambda r: len(r["wireless"]))  # the fewest receivers, newest first
    n, m = len(wifi), len(best["wireless"])
    why = (
        "the router's Wi-Fi airtime for one stream per receiver"
        if path == "primed"
        else "the router's Wi-Fi airtime or its multicast-to-unicast (M2U) copying"
    )
    out.add(
        "R-11",
        "Router",
        "medium",
        f"With {n} wireless receivers {lost} packets were lost; run {best['run_id']} with "
        f"{m} lost none at the same quality: {why} may run out as receivers are added. "
        f"Next: run again with {m} and with {n} receivers to confirm, and check the router's "
        "Wi-Fi channel width and its multicast settings.",
        sorted(wifi),
        None,
    )


def _other_traffic(
    out: Out, seconds: dict[str, list[dict[str, Any]]], offsets: dict[str, float]
) -> None:
    """R-17 (2026-11-28, user "안만든거 다 만들어"; it was "later phase"): a tablet's loss
    seconds while its other apps received far more than usual (a Play Store update, a
    cloud sync) share the tablet's Wi-Fi with the stream. The app counts them each second
    (02 7 ``orx``, from 1207's app); the window is the loss second, the 2 before it (a loss
    is booked when the stream comes back) and the OTHER_LATE_S after it (the app counts
    traffic only once it stayed, so a per-app counter that lags is not taken for traffic,
    R20261128-121753)."""
    hits: list[tuple[str, float, int, int, int]] = []
    counted = False
    for key, lines in seconds.items():
        device = key.rpartition("|")[0]
        rows = sorted((x for x in lines if x.get("type") == "s" and isinstance(x.get("e"), int)
                       and isinstance(x.get("orx"), int)), key=lambda x: x["e"])  # fmt: skip
        if len(rows) < 30:
            continue
        counted = True
        calm = sorted(int(x["orx"]) for x in rows if not int(x.get("lost") or 0))
        usual = calm[len(calm) // 2] if calm else 0
        bar = max(OTHER_MIN_B, OTHER_TIMES * usual)
        by_e = {int(x["e"]): int(x["orx"]) for x in rows}
        lost = [x for x in rows if int(x.get("lost") or 0) > 0]
        busy = [(x, top) for x in lost
                for top in [max(by_e.get(int(x["e"]) + d, 0) for d in range(-2, OTHER_LATE_S + 1))]
                if top >= bar]  # fmt: skip
        if busy:
            at = float(busy[0][0]["e"]) + offsets.get(key, 0.0)
            hits.append((device, at, len(busy), len(lost), max(t for _, t in busy)))
    if not counted:
        out.lack("R-17", "no tablet counted its other traffic (an app before build 1207)")
        return
    if not hits:
        return
    who = ", ".join(f"{d} {n} of {m}" for d, _, n, m, _ in hits)
    top = max(t for *_, t in hits) * 8 / 1e6
    out.add(
        "R-17",
        "Environment",
        "low",
        f"Loss seconds while other apps on the tablet received up to {top:.1f} Mbps, far "
        f"more than usual ({who}): the tablet's own background work (an app update, a "
        "sync) may have taken its Wi-Fi time. Next: turn off automatic app updates and "
        "sync on the tablet for tests, then run again.",
        sorted({d for d, *_ in hits}),
        min(t for _, t, *_ in hits),
    )


def _held_and_released(
    out: Out,
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    events: list[dict[str, Any]] | None = None,
) -> None:
    """R-23 (2026-10-16 wireless night run, receiverPC's reading of the seconds): the
    Wi-Fi card got almost nothing for seconds, then the held packets came at ~6x the
    stream and overflowed the receiver's buffer. The PC's own drops were the symptom;
    the cause is before the PC (the router's Wi-Fi, or the card's driver)."""
    for key, lines in seconds.items():
        rows = sorted((x for x in lines if x.get("type") == "s" and x.get("np") is not None),
                      key=lambda x: x["e"])  # fmt: skip
        if len(rows) < 30:
            continue
        usual = sorted(int(x["np"]) for x in rows)[len(rows) // 2]
        if usual <= 0:
            continue
        # 2026-12-04 (R20261204-181557): the card's counter read 1~34/s for 12 s while the
        # socket got all ~3,300/s -- a counter that stalled, not a card that held
        quiet = [int(x["e"]) for x in rows if int(x["np"]) < usual * HELD_QUIET
                 and (x.get("rx") is None or int(x["rx"]) < usual * 0.5)]  # fmt: skip
        burst = [x for x in rows if int(x["np"]) > usual * HELD_BURST and int(x.get("hd") or 0)
                 and any(0 < int(x["e"]) - q <= HELD_WITHIN_S for q in quiet)]  # fmt: skip
        if not burst:
            continue
        device = key.rpartition("|")[0]
        at = float(burst[0]["e"]) + offsets.get(key, 0.0)
        # 2026-10-17 (night run): the receiver PC itself was at 100 % CPU (its own
        # evidence pictures); its 1-second sampling was starved too, which looks the
        # same. Then it is the PC's own drop (R-07), not the router's Wi-Fi.
        busy = [t for d, t in _at(events or [], "ZL-RCV-016", "ZL-SYS-003")
                if d == device and -120.0 <= at - t <= 120.0]  # fmt: skip
        if busy:
            continue
        peak = max(int(x["np"]) for x in burst) / usual
        drops = sum(int(x.get("hd") or 0) for x in burst)
        held = [q for q in quiet if any(0 < int(x["e"]) - q <= HELD_WITHIN_S for x in burst)]
        # 2026-10-17 user ("이미 검증되서 양산한 제품", SKB-certified): a hold seen only
        # from the receiving card cannot tell the router from the card's own driver (a USB
        # card stalls the same way). Not "the router" -- both, and the card first when it
        # dropped packets itself (nd).
        card_drops = sum(int(x.get("nd") or 0) for x in rows
                         if any(0 <= int(x["e"]) - q <= HELD_WITHIN_S for q in held))  # fmt: skip
        whose = ("the receiving Wi-Fi card or its driver (it dropped "
                 f"{card_drops} packets itself), or the router's Wi-Fi" if card_drops else
                 "the router's Wi-Fi or the receiving Wi-Fi card's driver")  # fmt: skip
        out.add(
            "R-23",
            "Receiver Wi-Fi card" if card_drops else "Wi-Fi link",
            "medium",
            f"The Wi-Fi card got almost nothing for {len(held)} s, then the held packets came "
            f"at up to {peak:.0f}x the stream and overflowed the receiver's buffer ({drops} "
            f"packets). Held by {whose}. Next: measure again with another Wi-Fi card (a "
            "built-in one, or the USB card on a USB 3 port); if it stays clean, the card "
            "was the cause.",
            [device],
            at,
        )


def _around(x: Loss, t: float, near: float) -> bool:
    """Is run time ``t`` within ``near`` s of this loss (anywhere in it: a move after a 12 s
    drop is seen 12 s after the loss began)?"""
    return x.start_s - near <= t <= x.end_s + near


def _in_drop(x: Loss, down: float, up: float | None) -> bool:
    """Is this loss what a Wi-Fi drop (``up`` None: it never came back) cost?"""
    return (x.end_s >= down - DROP_EDGE_S
            and x.start_s <= (math.inf if up is None else up + DROP_EDGE_S))  # fmt: skip


def _device_rows(
    seconds: dict[str, list[dict[str, Any]]], offsets: dict[str, float], device: str
) -> list[tuple[float, dict[str, Any]]]:
    """A receiver's 1-second lines with a packet count on the run clock, all its channels."""
    return sorted(
        ((int(x["e"]) + offsets[k], x) for k, v in seconds.items()
         if k in offsets and k.rpartition("|")[0] == device
         for x in v if x.get("type") == "s" and isinstance(x.get("rx"), int)),
        key=lambda tx: tx[0],
    )  # fmt: skip


def _stream_back(rows: list[tuple[float, dict[str, Any]]], up: float) -> float | None:
    """The first second with packets once the link was back at ``up`` (read once a second)."""
    return next((t for t, r in rows if t > up - 1 and r["rx"] > 0), None)


def _asked_in_vain(events: list[dict[str, Any]]) -> list[tuple[str, float, float, int]]:
    """(receiver, run_s of the first and of the last question, how many) of each row of the
    router's questions for a receiver's address that got no answer (NET-027 and the info that
    clears it, GAP-322). One the test's end cut has only its beginning."""
    rows: list[tuple[str, float, float, int]] = []
    going_on: dict[str, tuple[str, float, float, int]] = {}
    for e in sorted((x for x in events if x.get("run_s") is not None), key=lambda x: x["run_s"]):
        d, device = e.get("data") or {}, str(e.get("device", ""))
        over = "ZL-NET-027" in (d.get("clears") or [])
        times, first, last = (d.get(k) for k in ("asked", "first_ago_s", "last_ago_s"))
        if not (over or e.get("code") == "ZL-NET-027") or not isinstance(times, int):
            continue
        at = float(e["run_s"])
        going_on[device] = (device, at - float(first or 0), at - float(last or 0), times)
        if over:
            rows.append(going_on.pop(device))
    return sorted([*rows, *going_on.values()], key=lambda r: r[1])


def _wifi_drops(events: list[dict[str, Any]]) -> list[tuple[str, float, float | None]]:
    """(device, run_s down, run_s up or None: not back in this run) of each Wi-Fi drop
    (NET-015 of a Wi-Fi card or tablet, then the ``clears`` info), earliest first. One that
    was off and on again within a reading (``flap``) has no such info. Only what the card
    was read to do: not a receiver's word on its address (GAP-317). Wired: R-19's."""
    out: list[tuple[str, float, float | None]] = []
    down: dict[tuple[str, str], float] = {}
    for e in sorted((x for x in events if x.get("run_s") is not None), key=lambda x: x["run_s"]):
        d, key = (
            e.get("data") or {},
            (str(e.get("device", "")), str((e.get("data") or {}).get("nic"))),
        )
        if d.get("kind") in (NO_ADDRESS, ADDRESS):
            continue
        if e.get("code") == "ZL-NET-015" and e.get("level") != "info" and about_wifi(d):
            if d.get("kind") == "flap" and key not in down:
                out.append((key[0], float(e["run_s"]), float(e["run_s"])))
            else:
                down.setdefault(key, float(e["run_s"]))
        elif "ZL-NET-015" in (d.get("clears") or []) and key in down:
            out.append((key[0], down.pop(key), float(e["run_s"])))
    out += [(device, t, None) for (device, _), t in down.items()]
    return sorted(out, key=lambda x: x[1])


def _address_back(
    events: list[dict[str, Any]], device: str, down: float, back: float | None
) -> float:
    """When the receiver's card had its address again, if the receiver said that it had none
    in this outage (it began at ``down``, the packets are back at ``back``). 0: it did not
    say so; inf: the address never came back."""
    ends, out = math.inf if back is None else back, 0.0
    for e in sorted((x for x in events if x.get("run_s") is not None), key=lambda x: x["run_s"]):
        t, kind = float(e["run_s"]), (e.get("data") or {}).get("kind")
        if e.get("device") != device or t < down:
            continue
        if kind == NO_ADDRESS and t <= ends:
            out = math.inf
        elif kind == ADDRESS and out == math.inf:
            out = t
    return out


def _igmp_wait(
    out: Out,
    lost: list[Loss],
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    events: list[dict[str, Any]],
) -> set[tuple[str, float]]:
    """R-21 (2026-10-09 first wireless run, GAP-134): the router kicked the Wi-Fi client
    to change channel; the card was back in 9.5 s but the stream 39 s later. The kernel
    sends no IGMP report on a reassociation, so the stream waits for the router's next
    query. The outage is split, the receiver is left as a real set-top box would be.
    Measured to the first second with packets (GAP-313: since 2026-12-05 a loss begins where
    its outage began, so none "began after the link was back" and this never spoke), and
    from when the card had its address again if it had lost that too (GAP-317: a wait for
    the address is no missing IGMP query). Returns the drops it explained: (device, down)."""
    stop, done = _stop_at(events), set()
    for device, t_down, t_up in _wifi_drops(events):
        rows = _device_rows(seconds, offsets, device)
        if t_up is None or not rows:
            continue
        back = _stream_back(rows, t_up)
        ready = max(t_up, _address_back(events, device, t_down, back))
        after = "the link" if ready == t_up else "the card had its address again"
        wait = (min(rows[-1][0], math.inf if stop is None else stop) if back is None
                else back) - ready  # fmt: skip
        if wait < 3 or (back is not None and wait > 300):
            continue  # came back with the link: nothing to wait for (or too long for a query)
        n = sum(x.lost for x in lost if x.device == device and _in_drop(x, t_down, back))
        all_lost = f" ({n:,} packets lost in all)" if n else ""
        said = (f"then the stream came back {wait:.0f} s after {after}{all_lost}: the router "
                "forgot this receiver's channel when it left and only asked again at its next "
                "IGMP query." if back is not None else
                f"and the stream had not come back when the test ended, {wait:.0f} s after "
                f"{after}{all_lost}: the router forgot this receiver's channel when it left and "
                "never sent it again (no IGMP query, or it ignored the answer).")  # fmt: skip
        out.add(
            "R-21",
            "Router",
            "high",
            f"Wi-Fi was off {t_up - t_down:.0f} s, {said} "
            "Next: check the router's IGMP snooping (keep or re-ask members that reconnect).",
            [device],
            t_up,
        )
        done.add((device, t_down))
    return done


def _wifi_lost(
    out: Out,
    lost: list[Loss],
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    drops: list[tuple[str, float, float | None]],
    moves: list[tuple[str, float]],
    stop: float | None,
) -> None:
    """R-31 (GAP-313, 2026-12-26 audit): a receiver's Wi-Fi link itself was lost. A tablet
    off for 2 s lost 7,000 packets, and the report had no cause for the red box or said "not
    the router". That the link was lost is read from the receiver; who let go is not in the
    packets, except when several receivers dropped together. A drop the router's channel or
    access point move explains (R-20) and one that waited for an IGMP query (R-21) have
    their own words."""
    hits: list[tuple[str, float, float | None, int, int | None, float | None]] = []
    for device, a, b in drops:
        rows = _device_rows(seconds, offsets, device)
        if not rows or (stop is not None and a >= stop - 1):
            continue  # not a receiver of this test, or the test was ending
        end = math.inf if b is None else b + MOVE_NEAR_S
        if any(d == device and a - DROP_EDGE_S <= t <= end for d, t in moves):
            continue
        n = sum(x.lost for x in lost if x.device == device and _in_drop(x, a, b))
        back = None if b is None else _stream_back(rows, b)
        if back is not None and not n:
            continue  # it cost nothing: nothing to explain
        signal = next((int(r["rssi"]) for t, r in reversed(rows)
                       if t < a and isinstance(r.get("rssi"), int | float)), None)  # fmt: skip
        hits.append((device, a, b, n, signal, back))
    if not hits:
        return
    device, a, b, n, signal, back = hits[0]
    each: dict[str, int] = {}
    for h in hits:
        each[h[0]] = each.get(h[0], 0) + 1
    per = ", ".join(f"{d} {k}" for d, k in sorted(each.items()))
    more = f" ({len(hits)} such drops in the run: {per})" if len(hits) > 1 else ""
    off = "" if b is None else f" for {b - a:.0f} s" if b - a >= 1 else " for less than 1 s"
    how = f"{off} at {a:.0f} s"
    was = f" (signal {signal} dBm just before)" if signal is not None else ""
    cost = f", and {n:,} packets with it" if n else ""
    gone = "" if b is not None else " and did not come back in this test"
    late = (
        ""
        if b is None
        else "; no packet came after the link was back"
        if back is None
        else (f"; the stream came back {back - b:.0f} s after the link" if back - b >= 3 else "")
    )
    pair = next(((x, y) for x, y in itertools.pairwise(hits)
                 if x[0] != y[0] and y[1] - x[1] <= NEAR_S), None)  # fmt: skip
    shared = (f" {pair[0][0]} and {pair[1][0]} dropped {pair[1][1] - pair[0][1]:.0f} s apart: a "
              "cause they share, the router's Wi-Fi, is likelier than each receiver's own."
              if pair else "")  # fmt: skip
    out.add(
        "R-31",
        "Wi-Fi link",
        "high",
        f"{device}'s Wi-Fi link was lost{how}{was}{gone}{cost}{late}{more}. The router put it off "
        "its Wi-Fi, or the receiver's own Wi-Fi let go: the packets cannot tell. Next: read "
        "the router's Wi-Fi log at that time (why the client left), then run again with this "
        f"receiver on another router.{shared}",
        sorted(each),
        a,
    )


def _at_once(lost: list[Loss], within: float) -> set[Loss]:
    """Losses that began within ``within`` s of another receiver's (``lost`` in time order)."""
    out: set[Loss] = set()
    for i, x in enumerate(lost):
        for j in range(i + 1, len(lost)):
            if lost[j].start_s - x.start_s > within:
                break
            if lost[j].device != x.device:
                out |= {x, lost[j]}
    return out


def _together(lost: list[Loss], within: float) -> tuple[set[str], float] | None:
    for x in lost:
        devs = {y.device for y in lost if abs(y.start_s - x.start_s) <= within}
        if len(devs) >= 2:
            return devs, x.start_s
    return None


def _stop_at(events: list[dict[str, Any]]) -> float | None:
    """Run time the run began to stop (``run: RUNNING -> STOPPING``), None if it did not."""
    return min((float(e["run_s"]) for e in events
                if "RUNNING -> STOPPING" in str(e.get("text") or "")
                and isinstance(e.get("run_s"), int | float)), default=None)  # fmt: skip


def _playback(
    out: Out,
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    stop_at: float | None = None,
    wifi: dict[str, bool] | None = None,
) -> list[tuple[str, float]]:
    """R-08: a playback problem while the packets around it (±2 s) were clean. Returns
    those seconds (device, run time) for R-10. A second that reaches into the stop is
    the boundary's (CLAUDE.md: the stop's normal effects are no error; receivers stop
    first, so a player ending gave R20261205-125746 tablet-2 an "audio_gap" 0.7 s after
    STOPPING with clean packets, R-08 high). Packets that came later than the delay warning
    of their link are not clean either (GAP-323, R20261226-213249 t460-rx e1049: its Wi-Fi
    held them for 313 ms, the picture froze a second later): R-26, R-28 and R-29 tell those."""
    seen_pb = False
    hits: list[tuple[str, float]] = []
    for key, lines in seconds.items():
        by_e = {int(x["e"]): x for x in lines if x.get("type") == "s"}
        limit = PDV_WARN_WIFI_MS if (wifi or {}).get(key.rpartition("|")[0]) else PDV_WARN_MS
        timed = [(float(e), by_e[e]) for e in sorted(by_e)]
        late = {int(e) for e, rise in _rises(timed) if rise > limit}
        for e, x in by_e.items():
            pb = x.get("pb")
            if pb is None:
                continue
            seen_pb = True
            if pb == "ok":
                continue
            if stop_at is not None and e + offsets.get(key, 0.0) + 1 > stop_at:
                continue
            # trouble that began within 5 s after (or 2 s before) a second with no packets is
            # that outage's tail: after 25 s of nothing the player stayed frozen and restarted
            # 4 s after the packets came back (R20261204-230451 tablet-2; a freeze 3 s after a
            # 14 s outage, R20261205-041321, as R-26 STALL_BEFORE_S). Only no-packet seconds
            # there: a CC error 2 s before the Desktop was killed hid a 7-minute player
            # outage (R20261204-232451)
            first = e
            while (by_e.get(first - 1) or {}).get("pb") not in (None, "ok"):
                first -= 1
            if any(
                (by_e.get(d) or {}).get("rx") == 0 for d in range(first - STALL_BEFORE_S, first + 3)
            ):
                continue
            if any(e + d in late for d in range(-2, 3)):
                continue
            around = [by_e.get(e + d) or {} for d in range(-2, 3)]
            # 2026-12-04 (R20261204-230451: both tablets got nothing for 10-25 s; their
            # frozen seconds were "packets clean", R-08 high): a second with no packets
            # counts no loss yet (the gap is counted when it ends), so it is not clean
            # GAP-271 (R20261213-002610 t460-rx e440: 9 packets out of order, none lost,
            # mpv "Packet corrupt"): the player takes them as they come, as a set-top box
            # does; that is R-30's (the router), not the receiver's
            if all(not int(y.get("lost") or 0) and not int(y.get("cc") or 0)
                   and y.get("rx") != 0 for y in around) and not any(
                       int(y.get("reo") or 0) for y in around[1:4]):  # fmt: skip
                hits.append((key.rpartition("|")[0], e + offsets.get(key, 0.0)))
    if not seen_pb:
        out.lack("R-08", "playback was off or not reported")
    elif hits:
        out.add(
            "R-08",
            "Receiver",
            "high",
            f"{len(hits)} playback problem second(s) while the packets were clean: the "
            "receiver side (player or device). Next: run a baseline test (05 4.6.3).",
            [d for d, _ in hits],
            min(t for _, t in hits),  # the earliest, whichever receiver (2026-12-11 review)
        )
    return hits


def _out_of_order(
    out: Out,
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    stop_at: float | None = None,
    sender: list[tuple[float, float, int | None]] | None = None,
) -> None:
    """R-30 (2026-12-13 user, GAP-271): packets that came out of order. The analysis puts
    them back in order within its window and loses none, but a carrier set-top box takes
    them as they arrive, so its picture breaks ("실제 에러니까"): red, the router's.
    R20261213-002610 t460-rx e440: 9 out of order, none lost, the PC's player dropped 3
    frames; each "Packet corrupt" of R20261212-224228 with no loss was such a second. Those
    in the sender's trouble windows are R-09's, as with a loss (GAP-303)."""
    count: dict[str, int] = {}
    secs: dict[str, int] = {}
    broke = 0
    first: float | None = None
    for key, lines in seconds.items():
        if key not in offsets:
            continue
        dev, _, ch = key.rpartition("|")
        by_e = {int(x["e"]): x for x in lines if x.get("type") == "s"}
        for e, x in by_e.items():
            n = rk.router_reordered(x)  # without the receiving PC's own (R-32)
            at = e + offsets[key]
            if n <= 0 or (stop_at is not None and at + 1 > stop_at):
                continue
            if _in_sender(sender or [], dev, ch, at):
                continue
            count[dev] = count.get(dev, 0) + n
            secs[dev] = secs.get(dev, 0) + 1
            first = at if first is None else min(first, at)
            near = [by_e.get(e + d) or {} for d in (-1, 0, 1)]
            if any(y.get("pb") not in (None, "ok") for y in near):
                broke += 1
    if not count:
        return
    total, n_s = sum(count.values()), sum(secs.values())
    per = ", ".join(f"{d} {count[d]:,} in {secs[d]} s" for d in sorted(count))
    seen = (f"; the player here showed damage, dropped or froze in {broke} of those "
            "seconds" if broke else "")  # fmt: skip
    out.add(
        "R-30",
        "Router",
        "high",
        f"The router did not deliver the stream in order: {total:,} packet(s) came out of "
        f"order in {n_s} second(s) ({per}). A carrier set-top box takes packets as they "
        "arrive and does not put them back, so its picture breaks (a glitch until the next "
        f"clean frame){seen}. The reordered packets were not lost, but this is a router error. "
        "Next: an air capture of those seconds shows which frames the router swapped.",
        sorted(count),
        first,
    )


def _other_card(
    out: Out,
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    stop_at: float | None = None,
) -> None:
    """R-32 (GAP-321, 2026-12-26): packets came in by another network card of the receiving
    PC than the one under test. The T460 was on the router by cable and by Wi-Fi; at 65 of 66
    renewals of its Wi-Fi address the router sent the stream to the cable for up to 52 s, and
    R-30 called the 97 seconds in which it overtook the Wi-Fi's packets the router's error."""
    by, own, first = dict[str, int](), dict[str, int](), None
    for key, lines in seconds.items():
        if key not in offsets:
            continue
        dev = key.rpartition("|")[0]
        for x in lines:
            n, reo = int(x.get(rk.OTHER_CARD) or 0), int(x.get(rk.OTHER_CARD_REORDERED) or 0)
            if x.get("type") != "s" or not (n or reo):
                continue
            at = int(x["e"]) + offsets[key]
            if stop_at is not None and at + 1 > stop_at:
                continue
            by[dev], own[dev] = by.get(dev, 0) + (n > 0), own.get(dev, 0) + reo
            first = at if first is None else min(first, at)
    if not by:
        return
    per = ", ".join(f"{d} for {by[d]} s" + (f", {own[d]} packet(s) out of order as it moved"
                                            if own[d] else "") for d in sorted(by))  # fmt: skip
    out.add(
        "R-32",
        "Receiver",
        "high",
        f"The stream came in by another network card of the PC, not the one under test: {per}. "
        "This PC is on the router with two cards and the router had the other one under the "
        "test card's address, so those seconds measured the other card's path and their "
        "packets out of order are not the router's error. Next: leave only the card under "
        "test on this router, or put the other card on another network.",
        sorted(by),
        first,
    )


def _jumping(jumps: list[list[float]], first: float, last: float) -> list[tuple[float, float]]:
    """The parts of the test in which the signals of JUMP_RECEIVERS receivers or more kept
    jumping. ``jumps``: per receiver, the times its signal jumped."""
    edges: list[tuple[float, int]] = []
    for at in jumps:
        parts: list[list[float]] = []
        for a, b in zip(at, at[JUMP_N - 1 :], strict=False):
            if b - a > 2 * JUMP_WITHIN_S:
                continue
            start, end = max(first, b - JUMP_WITHIN_S), min(last, a + JUMP_WITHIN_S)
            if parts and start <= parts[-1][1]:
                parts[-1][1] = max(parts[-1][1], end)
            else:
                parts.append([start, end])
        edges += [e for start, end in parts for e in ((start, 1), (end, -1))]
    out, n, since = list[tuple[float, float]](), 0, first
    for t, d in sorted(edges, key=lambda e: (e[0], -e[1])):
        n += d
        if d > 0 and n == JUMP_RECEIVERS:
            since = t
        elif d < 0 and n == JUMP_RECEIVERS - 1 and t > since:
            out.append((since, t))
    return out


def _bad_seconds(
    rows: list[dict[str, Any]], at: float, key: str, windows: list[tuple[float, float, int | None]]
) -> set[int]:
    """Run seconds in which a receiver's packets came late or were lost in a row, without a
    cause of their own: a stall and what follows it (R-27), the sender's trouble (R-09), another
    card (R-32), the receiver's own drops and scans. ``rows``: its 1-second lines in order."""
    device, _, ch = key.rpartition("|")
    rose = dict(_rises([(float(x["e"]), x) for x in rows]))
    silent = {x["e"] for x in rows if x.get("rx") == 0}
    out: set[int] = set()
    for x in rows:
        e = x["e"]
        if int(x.get("lost") or 0) < BURST_MIN and rose.get(float(e), 0.0) <= HOLD_MS:
            continue
        if x.get("hd") or x.get("wsc") or x.get(rk.OTHER_CARD):
            continue
        if silent and any(e - q in silent for q in range(STALL_BEFORE_S + 1)):
            continue
        if not _in_sender(windows, device, ch, e + at):
            out.add(int(e + at))
    return out


def _signal_note(
    out: Out,
    seconds: dict[str, list[dict[str, Any]]],
    offsets: dict[str, float],
    windows: list[tuple[float, float, int | None]],
    stop_at: float | None = None,
) -> None:
    """R-33 (GAP-324, 2026-12-26 user), a fact and not a cause: the receivers' bad seconds
    gathered in the time their Wi-Fi signals kept jumping (R20261226-213249: 52 of t460-rx's 55
    in 10 of the 60 minutes). In the kept runs a jumping signal goes with only 1 to 2 times as
    much trouble, compared inside each run: too little to name a cause, or to clear the router.
    Said only when it stands out in this very run: the same bad seconds, moved round the test,
    would gather there as much in 1 of 20 places at most."""
    jumps, bad = dict[str, list[float]](), dict[str, set[int]]()
    first, last = math.inf, -math.inf
    for key in sorted(seconds):
        if key not in offsets:
            continue
        at = offsets[key]
        rows = sorted((x for x in seconds[key] if x.get("type") == "s"
                       and isinstance(x.get("e"), int)
                       and (stop_at is None or x["e"] + at + 1 <= stop_at)),
                      key=lambda x: int(x["e"]))  # fmt: skip
        signal = [(x["e"] + at, float(x["rssi"])) for x in rows
                  if isinstance(x.get("rssi"), int | float)]  # fmt: skip
        if len(signal) < 2:
            continue  # on the cable
        first, last = min(first, signal[0][0]), max(last, signal[-1][0])
        device = key.rpartition("|")[0]
        jumps.setdefault(device, [t for (_, a), (t, b) in itertools.pairwise(signal)
                                  if abs(b - a) >= JUMP_DB])  # fmt: skip
        bad.setdefault(device, set()).update(_bad_seconds(rows, at, key, windows))
    if len(jumps) < JUMP_RECEIVERS:
        out.lack("R-33", "needs the Wi-Fi signal of two receivers")
        return
    parts = _jumping(list(jumps.values()), first, last)
    total, jumping = last - first + 1, sum(b - a for a, b in parts)
    if not parts or jumping > total / 2:
        return

    def within(t: float) -> bool:
        i = bisect.bisect_right(parts, (t, math.inf)) - 1
        return i >= 0 and t <= parts[i][1]

    begun: list[int] = []  # when each trouble began: seconds close together are one, and so
    before = -math.inf  # is a moment that hit several receivers
    for t in sorted(set[int]().union(*bad.values())):
        if t - before > JUMP_APART_S:
            begun.append(t)
        before = t
    here = sum(within(t) for t in begun)
    places = min(720, int(total / 5))
    by_chance = sum(
        sum(within(first + (t - first + k * total / places) % total) for t in begun) >= here
        for k in range(places)
    )
    if here < JUMP_BAD_N or by_chance > JUMP_CHANCE * places:
        return
    who = [d for d, at in sorted(jumps.items()) if sum(within(t) for t in at) >= JUMP_N]
    n = sum(len(ts) for ts in bad.values())
    per = ", ".join(f"{d} {sum(within(t) for t in ts)} of its {len(ts)}"
                    for d, ts in sorted(bad.items()) if ts)  # fmt: skip
    long = f"{jumping / 60:.0f}" if jumping >= 120 else f"{jumping / 60:.1f}"
    when = ", ".join(f"{a:.0f}~{b:.0f} s" for a, b in parts[:3]) + (
        f" and {len(parts) - 3} more" if len(parts) > 3 else "")  # fmt: skip
    out.notes.append(
        {
            "rule": "R-33",
            "devices": who,
            "at_s": round(parts[0][0], 1),
            "text": f"The Wi-Fi signal of {', '.join(who)} kept going up and down by {JUMP_DB} dB "
            f"or more in {long} of the {total / 60:.0f} minutes ({when}), and the bad seconds "
            f"gathered there: {per}. By chance it would be about {n * jumping / total:.0f} of "
            f"the {n}. A bad second is one whose packets came over {HOLD_MS:.0f} ms late, or that "
            f"lost {BURST_MIN} or more. This is what was measured, not a cause: it does not say "
            "why the signals changed, and it does not clear the router.",
        }
    )


def _steady(times: list[float]) -> float | None:
    """The interval when 3+ events come at a steady one (spread < 10 %), not an IGMP
    period; else None."""
    if len(times) < 3:
        return None
    gaps = [b - a for a, b in itertools.pairwise(sorted(times))]
    mean = statistics.fmean(gaps)
    if mean > 0 and statistics.pstdev(gaps) < 0.1 * mean and not _near_period(mean):
        return mean
    return None


def _periodic(out: Out, lost: list[Loss], clean_playback: list[tuple[str, float]]) -> None:
    """R-10: the same kind of event at a steady interval that is not an IGMP period.
    Loss: a periodic router job. Playback trouble with clean packets: the receiver side
    (the player correcting its clock, GAP-105 2), like R-08."""
    kinds: list[tuple[str, str, dict[str, list[float]]]] = [
        ("Loss", "Router", {}), ("Playback trouble (packets clean)", "Receiver", {}),
    ]  # fmt: skip
    for x in lost:
        kinds[0][2].setdefault(x.device, []).append(x.start_s)
    # 2026-12-05 (R20261205-102044: Agent Desktop killed, the player gone 7 s in a row was
    # "every 1 s (7 times)"): seconds in a row are one episode, counted at its first
    last: dict[str, float] = {}
    for dev, t in sorted(clean_playback, key=lambda dt: dt[1]):
        if dev not in last or t - last[dev] > 1.5:
            kinds[1][2].setdefault(dev, []).append(t)
        last[dev] = t
    for what, where, by_dev in kinds:
        for dev, times in by_dev.items():
            mean = _steady(times)
            if mean is None:
                continue
            why = ("a periodic router job (Wi-Fi scan, statistics) suspected"
                   if where == "Router" else "the receiver side suspected (the player "
                   "correcting its clock against the sender's); run a baseline test")  # fmt: skip
            out.add("R-10", where, "medium",
                    f"{what} came every {mean:.0f} s on {dev} ({len(times)} times): {why}.",
                    [dev], min(times))  # fmt: skip
            break


def analyze(data: dict[str, Any]) -> dict[str, Any]:
    """``run_entry.analysis`` (12 2): findings strongest first, earliest first."""
    out = Out([], [])
    _from_summaries(out, dict(data.get("summaries") or {}), dict(data.get("offsets") or {}),
                    list(data.get("clips") or []))  # fmt: skip
    got = {d for d, cells in (data.get("summaries") or {}).items()
           if any(int((c.get("loss") or {}).get("received") or c.get("received") or 0)
                  for c in cells)}  # fmt: skip
    _from_events(out, list(data.get("events") or []), got)
    _from_seconds(out, data)
    held = {d for f in out.findings if f["rule"] == "R-23" for d in f["devices"]}
    if held:  # R-23 names the cause of the PC's own drops: not the PC (2026-10-16)
        out.findings = [f for f in out.findings
                        if not (f["rule"] == "R-07" and set(f["devices"]) <= held)]  # fmt: skip
    _more_receivers(out, data)
    if data.get("multicast_path") == "primed":  # 2026-11-26 (R20261127-011120: R-02 said
        # "check that the router sends IGMP queries" on a primed unicast run)
        out.findings = [f for f in out.findings if f["rule"] not in MULTICAST_ONLY]
        out.missing = [m for m in out.missing if m["rule"] not in MULTICAST_ONLY]
        for rule in MULTICAST_ONLY:
            out.lack(rule, PRIMED)
        # 2026-12-03 (R20261203-203518: "the router may send both the multicast and its M2U
        # copy" on a primed run, where neither exists): on a unicast flow a duplicate is a
        # frame sent again whose acknowledgement was lost (802.11), or a copy on the way
        for f in out.findings:
            if f["rule"] == "R-01":  # GAP-267: it named IGMP proxy, snooping and M2U here
                names = ", ".join(f["devices"])
                f["text"] = (f"The primed unicast stream did not reach {names}: the "
                             "receiver's prime (its packet out to the sender) or the NAT "
                             "entry it opens did not hold. Next: the sender's SND-021 (no "
                             "prime) says whether the prime arrived; then that receiver's "
                             "link and the router's NAT.")  # fmt: skip
            if f["rule"] == "R-16":
                n = f["text"].split(" ", 1)[0]
                f["confidence"] = "low"
                f["text"] = (f"{n} duplicate packets arrived on a unicast flow (primed: no "
                             "multicast or M2U on this path): Wi-Fi frames sent again after "
                             "a lost acknowledgement, or a copy on the way. Harmless by "
                             "itself. Next: if they come with loss, look at that receiver's "
                             "Wi-Fi signal and retries.")  # fmt: skip
    out.findings.sort(
        key=lambda f: (
            RANK[f["confidence"]],
            f["at_s"] if f["at_s"] is not None else float("inf"),
            f["rule"],
        )
    )
    return {"findings": out.findings, "missing": out.missing, "notes": out.notes}
