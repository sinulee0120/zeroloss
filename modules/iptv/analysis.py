"""IPTV cause analysis (docs/modules/iptv.md 2, implementation rules 2.4, 20 GAP-85).

``analyze(data)`` (``run_entry.analysis``) turns the 5-minute summaries, the run's
events (``run_s``) and, once fetched, the receivers' 1-second records into cause
candidates. Rules never change a verdict or a color: they only suggest where to look
next. A rule whose data is missing is listed in ``missing`` with the reason, never
silently left out.

``data``: ``summaries`` {device: [5-min summary]}, ``events`` [event with ``run_s``],
``seconds`` {"device|ch": [1-second line]} or None (not fetched yet), ``offsets``
{"device|ch": run_s - e} (timeline.json).
"""

from __future__ import annotations

import itertools
import math
import statistics
from dataclasses import dataclass
from typing import Any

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
STALL_PEER_TINY = 2  # R-27: another receiver losing this few then is its own (GAP-272)
BURST_MIN = 2  # R-28: packets lost in a row (one at a time is R-22's)
SHARED_SHARE = 0.5  # R-29: others rose at least this share of the held one's rise: shared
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


def _from_events(out: Out, events: list[dict[str, Any]], got: set[str] | None = None) -> None:
    """``got``: receivers whose cells counted packets (R-01 is "no receiver" only if none)."""
    no_player_why = {str(e.get("device", "")): str(e.get("text", "")) for e in events
                     if e.get("code") == "ZL-RCV-019"}  # fmt: skip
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
            ("ZL-RUN-009",),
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
            names = ", ".join(sorted(no_player & {d for d, _ in hits}))
            why = next(iter(no_player_why.values()))
            text = (
                f"{names}: the player never started ({why}): the receiver PC's Agent "
                "Desktop, not the network. Next: the Desktop's window and desktop.log on "
                "that PC (an update that finished after it started is read again now)."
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
             "R-24", "R-26", "R-27", "R-28", "R-29", "R-30")  # fmt: skip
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
        near = [x for x in lost for d, _, t in joins if d != x.device and abs(x.start_s - t) <= 2]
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
    _alone(out, lost, seconds, offsets)
    _stall_alone(out, data, lost, seconds, offsets)
    _igmp_wait(out, lost, events)
    _held_and_released(out, seconds, offsets, events)
    _power_save_hold(out, data, seconds, offsets)
    _bursts_alone(out, data, seconds, offsets)  # after R-26: its held seconds are its own
    _delay_hold(out, data, seconds, offsets)
    _other_traffic(out, seconds, offsets)
    clean = _playback(out, seconds, offsets, _stop_at(events))
    _out_of_order(out, seconds, offsets, _stop_at(events))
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
            10.0,
            "Wireless loss came around a Wi-Fi channel, "
            "width or access point change. Next: fix the router's Wi-Fi channel and compare.",
        ),
    ):
        # 2026-12-04 (R20261204-181557): the T460's home Wi-Fi card, not in the test, went
        # down and up ~40 times; noted as info, it still made R-19 "high" for Wi-Fi losses
        marks = _at(_test_links(events), *codes)
        if rule == "R-19":  # a Wi-Fi drop is R-20/R-21's, not a cable's
            marks = [m for m in marks if m not in {(d, t) for d, t, _ in _wifi_back(events)}]
        # 2026-11-26 review: a receiver's own link explains only its own loss; another
        # receiver's cable or Wi-Fi did not (the sender's, or any other PC's, may: all)
        hits = [
            x
            for x in lost
            for d, t in marks
            if (d == x.device or d not in receivers)
            and ((window is None and 0 <= x.start_s - t <= 300)
                 or (window is not None and abs(x.start_s - t) <= window))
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
           offsets: dict[str, float]) -> None:  # fmt: skip
    """R-24 (2026-10-24 user: "공유기 문제가 아닌데 공유기 문제로 돌리지 않게"): a receiver
    lost packets while another receiver on the same channel got every one -> the cause is
    on that receiver's side (its Wi-Fi, the device), not the router or the sender. A
    tablet that scanned for Wi-Fi in those seconds (``wsc``, TAB-018) is named."""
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
            hits.append((x, peers, scanned))
    if not lost:
        out.lack("R-24", "no loss")
        return
    if not hits:
        out.lack("R-24", "no loss while another receiver on the same channel got everything")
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
) -> None:
    """R-27 (2026-12-05, R20261205-102044: tablet-1 got nothing for 8 s and lost 28,825,
    a red cell with no candidate at all: the other receivers were on other channels, so
    R-24 had no peer, and R-26 rightly leaves stalls out). A wireless receiver lost
    ``STALL_MIN_S`` or more of its stream at once while its Wi-Fi stayed connected (the
    seconds still carry its signal, no scan), and every other receiver got every packet
    then. Measured by the packets lost, not by seconds with none: R20261205-113841
    tablet-2 lost 1.6 s of its stream inside two thin seconds (425 and 1,042 packets) and
    R-26 called it a 75 ms beacon hold. Whether the router stopped sending to it or its
    Wi-Fi stopped taking them, the packets cannot tell: the tablet's evidence log has its
    radio's own counts."""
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
        return
    x, gap, start, none, rssi, peers = hits[0]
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
    out.add(
        "R-27",
        "Wi-Fi stall",
        "medium",
        f"{x.device} lost {gap:.1f} s of its stream at once at {start:.0f} s ({x.lost:,} "
        f"packets{empty}) while it stayed on the Wi-Fi (signal {rssi} dBm, no scan){got}"
        f"{more}. The router stopped sending to it, "
        "or its Wi-Fi stopped taking them: the packets cannot tell. Next: the tablet's "
        f"evidence log (.txt) has its radio's own counts (on-time, tx, rx) for those seconds."
        f"{shared}",
        sorted({h[0].device for h in hits}),
        start,
    )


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


def _wifi_back(events: list[dict[str, Any]]) -> list[tuple[str, float, float]]:
    """(device, run_s down, run_s up) of each Wi-Fi drop that came back (NET-015, then the
    ``clears`` info). Wired drops are R-19's."""
    out: list[tuple[str, float, float]] = []
    down: dict[tuple[str, str], float] = {}
    for e in sorted((x for x in events if x.get("run_s") is not None), key=lambda x: x["run_s"]):
        d, key = (
            e.get("data") or {},
            (str(e.get("device", "")), str((e.get("data") or {}).get("nic"))),
        )
        if (e.get("code") == "ZL-NET-015" and e.get("level") != "info"
                and isinstance((d.get("before") or {}).get("wifi"), dict)):  # fmt: skip
            down.setdefault(key, float(e["run_s"]))
        elif "ZL-NET-015" in (d.get("clears") or []) and key in down:
            out.append((key[0], down.pop(key), float(e["run_s"])))
    return out


def _igmp_wait(out: Out, lost: list[Loss], events: list[dict[str, Any]]) -> None:
    """R-21 (2026-10-09 first wireless run, GAP-134): the router kicked the Wi-Fi client
    to change channel; the card was back in 9.5 s but the stream 39 s later. The kernel
    sends no IGMP report on a reassociation, so the stream waits for the router's next
    query. The outage is split, the receiver is left as a real set-top box would be."""
    for device, t_down, t_up in _wifi_back(events):
        back = next((x for x in lost if x.device == device and x.start_s >= t_up), None)
        if back is None or back.start_s - t_up > 300:
            continue
        wait = back.start_s - t_up
        if wait < 3:
            continue  # came back with the link: nothing to wait for
        out.add(
            "R-21",
            "Router",
            "high",
            f"Wi-Fi was off {t_up - t_down:.0f} s, then the stream came back {wait:.0f} s "
            f"after the link ({back.lost} packets lost in all): the router forgot this "
            "receiver's channel when it left and only asked again at its next IGMP query. "
            "Next: check the router's IGMP snooping (keep or re-ask members that reconnect).",
            [device],
            t_up,
        )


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
) -> list[tuple[str, float]]:
    """R-08: a playback problem while the packets around it (±2 s) were clean. Returns
    those seconds (device, run time) for R-10. A second that reaches into the stop is
    the boundary's (CLAUDE.md: the stop's normal effects are no error; receivers stop
    first, so a player ending gave R20261205-125746 tablet-2 an "audio_gap" 0.7 s after
    STOPPING with clean packets, R-08 high)."""
    seen_pb = False
    hits: list[tuple[str, float]] = []
    for key, lines in seconds.items():
        by_e = {int(x["e"]): x for x in lines if x.get("type") == "s"}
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
) -> None:
    """R-30 (2026-12-13 user, GAP-271): packets that came out of order. The analysis puts
    them back in order within its window and loses none, but a carrier set-top box takes
    them as they arrive, so its picture breaks ("실제 에러니까"): red, the router's.
    R20261213-002610 t460-rx e440: 9 out of order, none lost, the PC's player dropped 3
    frames; each "Packet corrupt" of R20261212-224228 with no loss was such a second."""
    count: dict[str, int] = {}
    secs: dict[str, int] = {}
    broke = 0
    first: float | None = None
    for key, lines in seconds.items():
        if key not in offsets:
            continue
        dev = key.rpartition("|")[0]
        by_e = {int(x["e"]): x for x in lines if x.get("type") == "s"}
        for e, x in by_e.items():
            n = int(x.get("reo") or 0)
            at = e + offsets[key]
            if n <= 0 or (stop_at is not None and at + 1 > stop_at):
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
    return {"findings": out.findings, "missing": out.missing}
