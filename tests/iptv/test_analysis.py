"""Cause analysis rules (iptv 2.1 / 2.4, 10 row, 20 GAP-85): every rule with data that
matches and data that does not, rules without their data listed as missing, and the
findings never touch a verdict."""

from __future__ import annotations

from typing import Any

import pytest

from modules.iptv.analysis import NOT_FETCHED, analyze, losses


def cell(lost: int = 0, **over: Any) -> dict[str, Any]:
    s: dict[str, Any] = {
        "loss": {"lost": lost, "duplicates": 0, "reordered_recovered": 0, "late_discarded": 0,
                 "host_drop_loss": 0},
        "jitter": {"max_ms": 2.0}, "wifi": None, "trouble": None, "start_elapsed_s": 0,
    }  # fmt: skip
    for k, v in over.items():
        s[k] = {**s[k], **v} if isinstance(s.get(k), dict) and isinstance(v, dict) else v
    return s


def secs(lost_at: dict[int, int], n: int = 900, **extra: Any) -> list[dict[str, Any]]:
    return [{"type": "s", "e": e, "lost": lost_at.get(e, 0), **extra} for e in range(n)]


def join(device: str, t: float, ch: int = 1) -> dict[str, Any]:
    return {"code": "ZL-INFO", "device": device, "run_s": t,
            "data": {"step": "/v1/modules/iptv/receiver/start", "ch": ch}}  # fmt: skip


def event(code: str, device: str, t: float) -> dict[str, Any]:
    return {"code": code, "device": device, "run_s": t, "data": {}}


def wifi_secs(off: range, link: range, lost: dict[int, int], n: int = 900) -> list[dict[str, Any]]:
    """A wireless receiver's seconds as they are kept: nothing got in ``off``, no signal in
    ``link`` (off the Wi-Fi), a gap's loss counted in the second the packets are back."""
    return [{"type": "s", "e": e, "lost": lost.get(e, 0), "rx": 0 if e in off else 3300,
             **({} if e in link else {"rssi": -50})} for e in range(n)]  # fmt: skip


def wifi_drop(device: str, down: float, up: float | None) -> list[dict[str, Any]]:
    """NET-015 of a Wi-Fi card or a tablet, and its return (None: not in this test)."""
    was = {"nic": "wlan0", "wifi": {"channel": 153, "band": "5GHz"}}
    out = [{"code": "ZL-NET-015", "device": device, "run_s": down, "level": "error",
            "data": {"nic": "wlan0", "before": was}}]  # fmt: skip
    if up is not None:
        out.append({"code": "ZL-INFO", "device": device, "run_s": up, "level": "info",
                    "data": {"nic": "wlan0", "clears": ["ZL-NET-015"]}})  # fmt: skip
    return out


def rules(result: dict[str, Any]) -> list[str]:
    return [f["rule"] for f in result["findings"]]


def missing(result: dict[str, Any]) -> dict[str, str]:
    return {m["rule"]: m["why"] for m in result["missing"]}


def test_summary_rules_match_and_do_not() -> None:
    clean = analyze({"summaries": {"rx": [cell()]}, "events": [], "seconds": None})
    assert rules(clean) == []
    own = analyze({"summaries": {"rx": [cell(10, loss={"host_drop_loss": 10})]}})
    assert rules(own) == ["R-07"] and own["findings"][0]["category"] == "Receiver"
    part = analyze({"summaries": {"rx": [cell(10, loss={"host_drop_loss": 4})]}})
    assert "R-07" not in rules(part)  # the network lost the rest
    sender = analyze({"summaries": {"rx": [cell(40, trouble={"sender_lost": 40})]}})
    assert rules(sender) == ["R-09"]
    dup = analyze({"summaries": {"rx": [cell(0, loss={"duplicates": 5})]}})
    assert rules(dup) == ["R-16"] and dup["findings"][0]["confidence"] == "medium"


def test_wireless_rules_need_both_kinds() -> None:
    wired_only = analyze({"summaries": {"rx": [cell(3)]}})
    assert {"R-03", "R-04", "R-12", "R-13"} <= set(missing(wired_only))
    strong = {"rssi_dbm_min": -50}
    both = {"pc": [cell(0)], "tab": [cell(20, wifi=strong)]}
    assert "R-03" in rules(analyze({"summaries": both}))
    both_lost = {"pc": [cell(1)], "tab": [cell(20, wifi=strong)]}
    assert "R-03" not in rules(analyze({"summaries": both_lost}))  # wired lost too
    weak = analyze({"summaries": {"pc": [cell(0)], "tab": [cell(9, wifi={"rssi_dbm_min": -75})]}})
    assert "R-04" in rules(weak) and "R-03" not in rules(weak)
    jumpy = {"pc": [cell(0)], "tab": [cell(0, wifi=strong, jitter={"max_ms": 80})]}
    assert rules(analyze({"summaries": jumpy})) == ["R-13"]
    late = {"pc": [cell(0)], "tab": [cell(0, wifi=strong, loss={"reordered_recovered": 3})]}
    assert rules(analyze({"summaries": late})) == ["R-12"]


def test_event_rules() -> None:
    for code, rule in (("ZL-NET-003", "R-01"), ("ZL-NET-005", "R-14"), ("ZL-NET-006", "R-15"),
                       ("ZL-RUN-009", "R-18")):  # fmt: skip
        r = analyze({"summaries": {}, "events": [event(code, "rx", 12.0)]})
        assert rules(r) == [rule] and r["findings"][0]["at_s"] == 12.0


def test_second_rules_wait_for_the_records() -> None:
    r = analyze({"summaries": {"rx": [cell()]}, "events": [], "seconds": None})
    assert missing(r)["R-02"] == NOT_FETCHED and missing(r)["R-05"] == NOT_FETCHED
    assert missing(r)["R-11"] == "fewer than two wireless receivers in this run"


def test_loss_events_on_the_run_clock() -> None:
    got = losses({"rx|1": secs({10: 2, 11: 1, 14: 5})}, {"rx|1": 100.0})
    assert [(x.start_s, x.end_s, x.lost) for x in got] == [(110.0, 111.0, 3), (114.0, 114.0, 5)]
    assert losses({"rx|1": secs({10: 2})}, {}) == []  # no offset: left out, not guessed


def test_igmp_timeout_after_the_join() -> None:
    offsets = {"rx|1": 20.0}
    hit = analyze({"summaries": {}, "events": [join("rx", 10.0)],
                   "seconds": {"rx|1": secs({250: 30})}, "offsets": offsets})  # fmt: skip
    assert "R-02" in rules(hit)  # 20 + 250 - 10 = 260 s after the join
    miss = analyze({"summaries": {}, "events": [join("rx", 10.0)],
                    "seconds": {"rx|1": secs({100: 30})}, "offsets": offsets})  # fmt: skip
    assert "R-02" not in rules(miss)
    no_join = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": secs({250: 3})},
                       "offsets": offsets})  # fmt: skip
    assert "R-02" in missing(no_join)


def test_receivers_losing_together_and_a_router_restart() -> None:
    seconds = {"a|1": secs({300: 5}), "b|2": secs({300: 5})}
    offsets = {"a|1": 10.0, "b|2": 10.4}
    r = analyze({"summaries": {}, "events": [], "seconds": seconds, "offsets": offsets})
    assert "R-05" in rules(r) and "R-05a" not in rules(r)
    down = [event("ZL-NET-015", "a", 309.0), event("ZL-NET-015", "b", 311.0)]
    r = analyze({"summaries": {}, "events": down, "seconds": seconds, "offsets": offsets})
    assert "R-05a" in rules(r)
    apart = analyze({"summaries": {}, "events": [], "offsets": offsets,
                     "seconds": {"a|1": secs({300: 5}), "b|2": secs({320: 5})}})  # fmt: skip
    assert "R-05" not in rules(apart)
    one = analyze({"summaries": {}, "events": [], "seconds": {"a|1": secs({1: 1})},
                   "offsets": {"a|1": 0.0}})  # fmt: skip
    assert missing(one)["R-05"] == "only one receiver"


def test_loss_when_another_receiver_joins() -> None:
    seconds = {"a|1": secs({400: 5}), "b|2": secs({})}
    offsets = {"a|1": 0.0, "b|2": 0.0}
    r = analyze({"summaries": {}, "events": [join("b", 401.0, 2)], "seconds": seconds,
                 "offsets": offsets})  # fmt: skip
    assert "R-06" in rules(r)
    r = analyze({"summaries": {}, "events": [join("b", 450.0, 2)], "seconds": seconds,
                 "offsets": offsets})  # fmt: skip
    assert "R-06" not in rules(r)


def test_playback_problem_with_clean_packets() -> None:
    lines = secs({}, pb="ok")
    lines[500] = {**lines[500], "pb": "freeze"}
    r = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": lines},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert "R-08" in rules(r)
    lines[501] = {**lines[501], "lost": 3}  # packets were bad too: not the receiver alone
    r = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": lines},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert "R-08" not in rules(r)
    off = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": secs({})},
                   "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert "R-08" in missing(off)


def test_a_freeze_right_after_late_packets_is_not_the_receivers() -> None:
    """GAP-323 (R20261226-213249 t460-rx e1049): its Wi-Fi link held the packets for 313 ms
    and lost none, the picture froze a second later, and R-08 said "the receiver side" with
    high confidence. Packets that come too late are packet trouble too (05 4.6.2)."""

    def run(late_ms: float, at: int, wifi: bool) -> list[str]:
        lines = secs({}, pb="ok", rx=3300, dlo=-7.0, dhi=-2.0)
        lines[at] = {**lines[at], "dhi": -7.0 + late_ms}
        lines[500] = {**lines[500], "pb": "freeze"}
        box = cell(wifi={"rssi_dbm_min": -36} if wifi else None)
        return rules(analyze({"summaries": {"rx": [box]}, "events": [],
                              "seconds": {"rx|1": lines}, "offsets": {"rx|1": 0.0}}))  # fmt: skip

    assert "R-08" not in run(313.0, 498, wifi=True)
    assert "R-08" not in run(313.0, 501, wifi=True)  # still held when the picture stopped
    assert "R-08" in run(313.0, 497, wifi=True)  # 3 s before: another matter
    assert "R-08" in run(90.0, 499, wifi=True)  # no more than Wi-Fi may do
    assert "R-08" not in run(90.0, 499, wifi=False)  # over the 40 ms of a cable


def test_packets_out_of_order_are_the_routers_error() -> None:
    """GAP-271 (R20261213-002610 t460-rx e440: 9 packets out of order, none lost, the
    player dropped 3 frames; user 2026-12-13 "실제 에러니까", "확실히 알려줘야해"): R-30
    names the router plainly, and the drop is not R-08's (receiver side)."""
    lines = secs({}, pb="ok")
    lines[440] = {**lines[440], "pb": "drop", "reo": 9}
    lines[520] = {**lines[520], "reo": 4}
    r = analyze({"summaries": {}, "events": [], "seconds": {"t460-rx|2": lines},
                 "offsets": {"t460-rx|2": 0.0}})  # fmt: skip
    assert "R-08" not in rules(r)
    f = next(f for f in r["findings"] if f["rule"] == "R-30")
    assert f["category"] == "Router" and f["at_s"] == 440
    assert f["text"].startswith("The router did not deliver the stream in order: 13 packet(s)")
    assert (
        "t460-rx 13 in 2 s" in f["text"]
        and "showed damage, dropped or froze in 1 of those" in f["text"]
    )
    assert "this is a router error" in f["text"]
    lines[440] = {**lines[440], "reo": 0}
    lines[520] = {**lines[520], "reo": 0}
    r = analyze({"summaries": {}, "events": [], "seconds": {"t460-rx|2": lines},
                 "offsets": {"t460-rx|2": 0.0}})  # fmt: skip
    assert "R-08" in rules(r) and "R-30" not in rules(r)


def test_packets_out_of_order_in_the_senders_trouble_are_not_r_30s() -> None:
    """GAP-303: the sender's card was in trouble at 440 and its packets left out of order;
    R-30 blamed the router, though a loss in those seconds was the sender's (R-09)."""
    lines = secs({})
    lines[440] = {**lines[440], "reo": 9}
    events = [{"code": "ZL-SND-025", "level": "warn", "device": "tx", "run_s": 440.0,
               "data": {"from_node": True, "ch": 2}}]  # fmt: skip
    both = {"summaries": {}, "seconds": {"rx|2": lines}, "offsets": {"rx|2": 0.0}}
    assert "R-30" in rules(analyze({**both, "events": []}))
    assert "R-30" not in rules(analyze({**both, "events": events}))
    lines[520] = {**lines[520], "reo": 4}  # and these are the router's
    (f,) = [x for x in analyze({**both, "events": events})["findings"] if x["rule"] == "R-30"]
    assert f["at_s"] == 520 and "4 packet(s)" in f["text"]


@pytest.mark.parametrize(("every", "hit"), [(90, True), (260, False), (125, False)])
def test_periodic_loss_that_is_not_igmp(every: int, hit: bool) -> None:
    lost = {every * k + 5: 2 for k in range(1, 5)}
    r = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": secs(lost, n=every * 5 + 10)},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert ("R-10" in rules(r)) is hit


def test_periodic_clean_playback_trouble_is_the_receiver() -> None:
    """GAP-105 2 (first real runs): 7 freezes every ~42 s with 0 loss. R-08 said
    receiver, R-10 said nothing. Now R-10 names the period and the receiver side."""
    lines = secs({}, n=310, pb="ok")
    for e in (35, 78, 118, 161, 203, 243, 286):  # the real run R20261003-164348
        lines[e] = {**lines[e], "pb": "freeze"}
    r = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": lines},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    found = [x for x in r["findings"] if x["rule"] == "R-10"]
    assert found and found[0]["category"] == "Receiver" and "every 42 s" in found[0]["text"]
    assert "R-08" in rules(r)
    uneven = secs({}, n=310, pb="ok")
    for e in (35, 50, 160, 170, 290):  # no steady interval: no R-10
        uneven[e] = {**uneven[e], "pb": "freeze"}
    r2 = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": uneven},
                  "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert "R-10" not in rules(r2)


def test_one_player_outage_in_a_row_is_not_periodic() -> None:
    """R20261205-102044: Agent Desktop killed, 7 seconds in a row with no player were
    "every 1 s (7 times)". Seconds in a row are one episode; R-08 still names them."""
    lines = secs({}, n=600, pb="ok")
    for e in range(257, 264):
        lines[e] = {**lines[e], "pb": "none"}
    r = analyze({"summaries": {}, "events": [], "seconds": {"rx|1": lines},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert "R-08" in rules(r) and "R-10" not in rules(r)


def stall_seconds(silent: range, lost_at: int, lost: int, n: int = 600) -> list[dict[str, Any]]:
    rows = [{"type": "s", "e": e, "rx": 3300, "lost": 0, "rssi": -29} for e in range(n)]
    for e in silent:
        rows[e] = {**rows[e], "rx": 0}
    rows[lost_at] = {**rows[lost_at], "lost": lost}
    return rows


def test_one_wifi_receiver_stalls_while_the_others_get_everything() -> None:
    """R-27 (R20261205-102044): tablet-1 got nothing for 8 s on the Wi-Fi, then lost
    28,825; the others were on other channels, so no rule named it at all."""
    wifi = {"tab1": [cell(wifi={"rssi_dbm_min": -29})], "tab2": [cell(wifi={"rssi_dbm_min": -30})]}
    fine = [{"type": "s", "e": e, "rx": 3300, "lost": 0, "rssi": -30} for e in range(600)]
    offsets = {"tab1|3": 32.0, "tab2|1": 32.4, "pc|2": 31.8}
    seconds: dict[str, list[dict[str, Any]]] = {
        "tab1|3": stall_seconds(range(308, 316), 317, 28825), "tab2|1": fine,
        "pc|2": [{**x, "rssi": None} for x in fine]}  # fmt: skip
    data = {"summaries": wifi, "events": [], "offsets": offsets, "seconds": seconds}
    r = analyze(data)
    f = next(x for x in r["findings"] if x["rule"] == "R-27")
    assert f["devices"] == ["tab1"] and "8 s with no packet at all" in f["text"]
    assert "lost 8.7 s of its stream at once at 340 s" in f["text"]
    assert "pc, tab2 got every packet" in f["text"] and "28,825" in f["text"]
    assert "R-24" not in rules(r)  # no receiver on its channel
    short = {**seconds, "tab1|3": stall_seconds(range(314, 316), 317, 900)}
    assert "R-27" not in rules(analyze({**data, "seconds": short}))  # 2 s: not a stall
    both = {**seconds, "tab2|1": stall_seconds(range(308, 316), 317, 28000)}
    together = analyze({**data, "seconds": both})
    assert "R-05" in rules(together)
    f = next(x for x in together["findings"] if x["rule"] == "R-27")
    assert "stalled at the same time" in f["text"] and f["devices"] == ["tab1", "tab2"]
    # 2026-12-05 review: overlapping, but begun 5 s apart: not R-05, and it was no rule
    later = {**seconds, "tab2|1": stall_seconds(range(313, 320), 321, 26000)}
    r2 = analyze({**data, "seconds": later})
    assert "R-05" not in rules(r2)
    f = next(x for x in r2["findings"] if x["rule"] == "R-27")
    assert "stalled at the same time" in f["text"] and f["devices"] == ["tab1", "tab2"]
    lossy = {**seconds, "pc|2": [{**x, "lost": 5 if x["e"] == 312 else 0} for x in fine]}
    assert "R-27" not in rules(analyze({**data, "seconds": lossy}))  # the PC lost too
    # GAP-272 (R20261213-005845): the PC's one lost packet then is its own, not shared
    one = {**seconds, "pc|2": [{**x, "lost": 1 if x["e"] == 312 else 0} for x in fine]}
    f = next(x for x in analyze({**data, "seconds": one})["findings"] if x["rule"] == "R-27")
    assert f["devices"] == ["tab1"] and "tab2 got every packet" in f["text"]
    gone = stall_seconds(range(308, 316), 317, 28825)
    for e in range(308, 316):
        gone[e] = {**gone[e], "rssi": None}  # off the Wi-Fi: not this
    assert "R-27" not in rules(analyze({**data, "seconds": {**seconds, "tab1|3": gone}}))


def asks(device: str, first: float, times: int, over: bool = True) -> list[dict[str, Any]]:
    """The node's words on a row of the router's questions, one a second (GAP-322)."""
    begin = {"code": "ZL-NET-027", "level": "warn", "device": device, "run_s": first + 2.0,
             "data": {"asked": 3, "first_ago_s": 2.0, "last_ago_s": 0.0}}  # fmt: skip
    end = {"code": "ZL-INFO", "level": "info", "device": device, "run_s": first + times + 2.0,
           "data": {"asked": times, "first_ago_s": times + 2.0, "last_ago_s": 3.0,
                    "clears": ["ZL-NET-027"]}}  # fmt: skip
    return [begin, end] if over else [begin]


def test_a_stall_in_which_the_router_did_not_find_the_receiver_says_so() -> None:
    """GAP-322 (R20261226-163211): the router asked 16 times for tablet-1, stopped sending
    to it 4 s after the first question, and tablet-1 had heard none. R-27 said only that the
    packets cannot tell who stopped."""
    wifi = {"tab1": [cell(wifi={"rssi_dbm_min": -31})], "tab2": [cell(wifi={"rssi_dbm_min": -30})]}
    fine = [{"type": "s", "e": e, "rx": 3300, "lost": 0, "rssi": -30} for e in range(600)]
    stalled = stall_seconds(range(308, 321), 322, 43315)
    data = {"summaries": wifi, "offsets": {"tab1|3": 32.0, "tab2|1": 32.4},
            "seconds": {"tab1|3": stalled, "tab2|1": fine}}  # fmt: skip

    def r27(events: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
        r = analyze({**data, "events": events, **over})
        return next(x for x in r["findings"] if x["rule"] == "R-27")

    f = r27(asks("tab1", 336.0, 16))
    assert (f["category"], f["confidence"], f["devices"]) == ("Router Wi-Fi", "high", ["tab1"])
    assert "asked for its address 16 times in a row from 336 s" in f["text"]
    assert "broadcasts do not reach it" in f["text"] and "cannot tell" not in f["text"]
    cut = r27(asks("tab1", 336.0, 16, over=False))  # the test ended while it asked
    assert "asked for its address 3 times in a row from 336 s" in cut["text"]
    for other in (asks("tab2", 336.0, 16), asks("tab1", 120.0, 16), asks("tab1", 380.0, 4), []):
        f = r27(other)  # another receiver, or another time
        assert (f["category"], f["confidence"]) == ("Wi-Fi stall", "medium")
        assert "the packets cannot tell" in f["text"]
    twice = stall_seconds(range(308, 321), 322, 43315)
    twice[500:506] = [{**x, "rx": 0} for x in twice[500:506]]
    twice[507] = {**twice[507], "lost": 19800}
    f = r27(asks("tab1", 528.0, 10), seconds={"tab1|3": twice, "tab2|1": fine})
    assert "at 532 s" in f["text"] and "in 1 of these 2 stalls" in f["text"]


def test_a_short_stall_in_thin_seconds_is_not_a_beacon_hold() -> None:
    """R20261205-113841 tablet-2: 425 and 1,042 packets (of ~3,300) in two seconds, then
    5,187 lost (1.6 s of the stream). R-26 called it "held 75 ms, power save"; a hold of
    at most 2.5 beacons cannot lose that much. It is a stall: R-27."""
    rows = [{"type": "s", "e": e, "rx": 3300, "lost": 0, "rssi": -24, "dlo": 40.0,
             "dhi": 54.0} for e in range(600)]  # fmt: skip
    rows[300] = {**rows[300], "rx": 425}
    rows[301] = {**rows[301], "rx": 1042, "dhi": 113.8}
    rows[302] = {**rows[302], "lost": 5187}
    fine = [{"type": "s", "e": e, "rx": 3300, "lost": 0, "rssi": -30} for e in range(600)]
    wifi = {"tab2": [cell(wifi={"rssi_dbm_min": -24})], "tab1": [cell(wifi={"rssi_dbm_min": -29})]}
    r = analyze({"summaries": wifi, "events": [], "offsets": {"tab2|1": 0.0, "tab1|3": 0.3},
                 "seconds": {"tab2|1": rows, "tab1|3": fine}})  # fmt: skip
    assert "R-26" not in rules(r)
    f = next(x for x in r["findings"] if x["rule"] == "R-27")
    assert "lost 1.6 s of its stream at once at 300 s (5,187 packets)" in f["text"]


def test_short_runs_lost_by_one_wifi_receiver_alone_are_its_own_link() -> None:
    """R-28 (R20261205-231659): t460-rx lost 972 packets in 9 seconds, runs of 14 to 438
    at once, on the same router and channel as two tablets that got everything: 9 red
    cells and no candidate (R-22 is one at a time, R-27 a second or more, R-24 needs a
    receiver on its channel)."""
    rows: list[dict[str, Any]] = [{"type": "s", "e": e, "rx": 3300, "lost": 0, "mb": 0, "hd": 0,
                                   "rssi": -33}
                                  for e in range(600)]  # fmt: skip
    for e, lost, run in ((100, 246, 91), (400, 14, 14), (500, 438, 60)):
        rows[e] = {**rows[e], "lost": lost, "mb": run}
    fine = [{"type": "s", "e": e, "rx": 3300, "lost": 0, "rssi": -25} for e in range(600)]
    wifi = {"pc": [cell(wifi={"rssi_dbm_min": -33})], "tab1": [cell(wifi={"rssi_dbm_min": -25})]}
    seconds: dict[str, list[dict[str, Any]]] = {"pc|2": rows, "tab1|3": fine}
    data: dict[str, Any] = {"summaries": wifi, "events": [], "seconds": seconds,
                            "offsets": {"pc|2": 32.0, "tab1|3": 32.5}}  # fmt: skip
    r = analyze(data)
    f = next(x for x in r["findings"] if x["rule"] == "R-28")
    assert f["devices"] == ["pc"] and f["at_s"] == 132.0
    assert "lost 698 packets in 3 second(s), in runs of 14~91 at once" in f["text"]
    assert "tab1 got every packet then" in f["text"] and "-33 dBm" in f["text"]
    assert "R-22" not in rules(r) and "R-27" not in rules(r)
    single = [{**x, "mb": min(1, x["mb"]), "lost": min(1, x["lost"])} for x in rows]
    assert "R-28" not in rules(analyze({**data, "seconds": {**seconds, "pc|2": single}}))
    own = [{**x, "hd": x["lost"]} for x in rows]  # it dropped them itself
    assert "R-28" not in rules(analyze({**data, "seconds": {**seconds, "pc|2": own}}))
    both = [{**x, "lost": 3 if x["e"] == 100 else 0} for x in fine]  # the tablet lost then too
    f = next(x for x in analyze({**data, "seconds": {"pc|2": rows, "tab1|3": both}})["findings"]
             if x["rule"] == "R-28")  # fmt: skip
    assert "in 2 second(s)" in f["text"]  # that second is a shared path's, not its own
    # 2026-12-11 review: the receiver's first channel had no packets (changed away from):
    # its rate 0 divided the text and ended the whole analysis
    dead = [{"type": "s", "e": e, "rx": 0, "lost": 0} for e in range(10)]
    f = next(x for x in analyze({**data, "seconds": {"pc|1": dead, **seconds},
                                 "offsets": {"pc|1": 0.0, **data["offsets"]}})["findings"]
             if x["rule"] == "R-28")  # fmt: skip
    assert "at most 28 ms of its stream" in f["text"]  # its longest run, 91 of 3,300 a second


def test_playback_trouble_while_the_run_stops_is_the_boundary() -> None:
    """R20261205-125746 tablet-2: an "audio_gap" 0.7 s after RUNNING -> STOPPING with clean
    packets was R-08 high; receivers stop first, so the player was ending."""
    lines = secs({}, n=3601, pb="ok", rx=3300)
    lines[3600] = {**lines[3600], "pb": "audio_gap"}
    stop = {"code": "ZL-INFO", "device": "", "run_s": 3633.9, "text": "run: RUNNING -> STOPPING"}
    data = {"summaries": {}, "seconds": {"rx|1": lines}, "offsets": {"rx|1": 34.6}}
    assert "R-08" not in rules(analyze({**data, "events": [stop]}))
    assert "R-08" in rules(analyze({**data, "events": []}))  # no stop: it counts


def test_stalls_on_two_receivers_one_after_the_other_are_one_trouble() -> None:
    """R20261205-125746: tablet-1 stalled 1898-1910 s, tablet-2 1913-1920 s."""
    wifi = {d: [cell(wifi={"rssi_dbm_min": -29})] for d in ("tab1", "tab2")}
    seconds: dict[str, list[dict[str, Any]]] = {
        "tab1|3": stall_seconds(range(1866, 1877), 1878, 40604, n=2000),
        "tab2|1": stall_seconds(range(1879, 1885), 1886, 24067, n=2000),
        "pc|2": [{"type": "s", "e": e, "rx": 3300, "lost": 0} for e in range(2000)],
    }
    offsets = {"tab1|3": 32.5, "tab2|1": 34.61, "pc|2": 33.6}
    r = analyze({"summaries": wifi, "events": [], "seconds": seconds, "offsets": offsets})
    f = next(x for x in r["findings"] if x["rule"] == "R-27")
    assert f["devices"] == ["tab1", "tab2"] and "2 such stalls" in f["text"]
    assert "tab1 and tab2 stalled one after the other" in f["text"]
    apart = {**seconds, "tab2|1": stall_seconds(range(1479, 1485), 1486, 24067, n=2000)}
    r2 = analyze({"summaries": wifi, "events": [], "seconds": apart, "offsets": offsets})
    f2 = next(x for x in r2["findings"] if x["rule"] == "R-27")
    assert "one after the other" not in f2["text"]


def test_loss_after_a_link_or_wifi_change() -> None:
    seconds, offsets = {"rx|1": secs({300: 5})}, {"rx|1": 0.0}
    link = analyze({"summaries": {}, "events": [event("ZL-NET-013", "rx", 290.0)],
                    "seconds": seconds, "offsets": offsets})  # fmt: skip
    assert "R-19" in rules(link)
    before = analyze({"summaries": {}, "events": [event("ZL-NET-013", "rx", 310.0)],
                      "seconds": seconds, "offsets": offsets})  # fmt: skip
    assert "R-19" not in rules(before)
    wifi = analyze({"summaries": {}, "events": [event("ZL-NET-016", "rx", 305.0)],
                    "seconds": seconds, "offsets": offsets})  # fmt: skip
    assert "R-20" in rules(wifi)


def test_stream_waits_for_the_igmp_query_after_wifi_comes_back() -> None:
    """2026-10-09 first wireless run (GAP-134): off 9.5 s, stream back 39 s after."""
    down, up = wifi_drop("rx", 106.0, 115.0)
    # GAP-313: the seconds as they are kept. Since 2026-12-05 a loss begins where the outage
    # began, and "the loss that began after the link came back" was never found again
    late = wifi_secs(range(106, 154), range(106, 115), {154: 45517})
    data = {"summaries": {}, "events": [down, up], "seconds": {"rx|1": late},
            "offsets": {"rx|1": 0.0}}  # fmt: skip
    r = analyze(data)
    assert rules(r) == ["R-21"]  # not a cable (R-19), and told once (R-31)
    text = r["findings"][0]["text"]
    assert text.startswith("Wi-Fi was off 9 s, then the stream came back 39 s after the link "
                           "(45,517 packets lost in all)")  # fmt: skip
    never = wifi_secs(range(106, 300), range(106, 115), {}, n=300)
    r = analyze({**data, "seconds": {"rx|1": never}})
    assert (
        rules(r) == ["R-21"]
        and (
            "had not come back when the test ended, 184 s after the link: the router forgot this "
            "receiver's channel when it left and never sent it again"
        )
        in r["findings"][0]["text"]
    )
    back = wifi_secs(range(106, 116), range(106, 115), {116: 33000})
    quick = {**data, "seconds": {"rx|1": back}}  # back with the link
    assert "R-21" not in rules(analyze(quick))
    wired = {**down, "data": {"nic": "eth0", "before": {"nic": "eth0", "link_mbps": 1000}}}
    cable = analyze({**data, "events": [wired, {**up, "data": {"nic": "eth0",
                     "clears": ["ZL-NET-015"]}}]})  # fmt: skip
    assert "R-31" not in rules(cable)
    assert "R-21" not in rules(cable) and "R-19" in rules(cable)
    # GAP-256 (R20261106-211841): a card not in the test (the T460's home Wi-Fi) is only
    # noted (info); its drop said "the router forgot this receiver's channel"
    noted = {**down, "level": "info", "text": "Link wlx0 went down (not a test network card, "
             "only noted)"}  # fmt: skip
    assert "R-21" not in rules(analyze({**data, "events": [noted, up]}))


def test_a_lost_wifi_link_is_named_as_the_cause() -> None:
    """R-31 (GAP-313): a receiver off the Wi-Fi for 2 s lost 7,000 packets and the report
    had no cause for the red box, or "not the router" (R-24) when a PC on its channel got
    everything. The link itself was lost: when, how long, the signal just before."""
    off = wifi_secs(range(105, 107), range(105, 107), {107: 7000})
    pc = secs({}, rx=3300)

    def run(events: list[dict[str, Any]], **seconds: Any) -> dict[str, Any]:
        named = {k.replace("_", "|"): v for k, v in seconds.items()}
        wifi = {k.split("|")[0]: [{"wifi": {"rssi_dbm_min": -50}}] for k in named
                if k.startswith("tab")}  # fmt: skip
        return analyze({"summaries": wifi, "events": events, "seconds": named,
                        "offsets": {k: 0.0 for k in named}})  # fmt: skip

    for ch in ("pc_1", "pc_2"):  # on its channel, and on another one
        r = run(wifi_drop("tab1", 105.0, 107.0), tab1_1=off, **{ch: pc})
        assert rules(r) == ["R-31"], ch
        f = r["findings"][0]
        assert f["category"] == "Wi-Fi link" and f["devices"] == ["tab1"] and f["at_s"] == 105.0
        assert f["text"].startswith("tab1's Wi-Fi link was lost for 2 s at 105 s (signal -50 dBm "
                                    "just before), and 7,000 packets with it.")  # fmt: skip
        assert "the packets cannot tell" in f["text"]
    gone = wifi_secs(range(105, 900), range(105, 900), {})
    r = run(wifi_drop("tab1", 105.0, None), tab1_1=gone, pc_1=pc)
    assert rules(r) == ["R-31"] and "did not come back in this test" in r["findings"][0]["text"]
    later = wifi_secs(range(106, 109), range(106, 109), {109: 9900})
    two = wifi_drop("tab1", 105.0, 107.0) + wifi_drop("tab2", 106.0, 109.0)
    r = run(two, tab1_1=off, tab2_2=later, pc_1=pc)
    f = next(x for x in r["findings"] if x["rule"] == "R-31")
    assert (
        f["devices"] == ["tab1", "tab2"] and "2 such drops in the run: tab1 1, tab2 1" in f["text"]
    )
    assert "a cause they share, the router's Wi-Fi, is likelier" in f["text"]
    # a card that is not in the test, a drop at the end, one that lost nothing: no cause
    noted = [{**e, "level": "info"} for e in wifi_drop("tab1", 105.0, 107.0)]
    assert "R-31" not in rules(run(noted, tab1_1=off, pc_2=pc))
    end = {"code": "ZL-INFO", "level": "info", "device": "", "run_s": 104.5,
           "text": "run: RUNNING -> STOPPING"}  # fmt: skip
    assert "R-31" not in rules(run([end, *wifi_drop("tab1", 105.0, None)], tab1_1=gone, pc_2=pc))
    # off and on again within one reading: no "is up" event follows it
    flap = wifi_drop("tab1", 105.0, None)
    flap[0]["data"]["kind"] = "flap"
    r = run(flap, tab1_1=wifi_secs(range(0), range(0), {106: 300}), pc_2=pc)
    assert rules(r) == ["R-31"] and " was lost for less than 1 s at 105 s" in (
        r["findings"][0]["text"])  # fmt: skip
    # a primed run has no IGMP to wait for (R-21): the loss is longer than the drop, so say when
    # the stream came back, and when it never did (no packet, so no loss was counted)
    late = wifi_secs(range(105, 147), range(105, 107), {147: 138600})
    dry = wifi_secs(range(105, 900), range(105, 107), {})
    for secs_of, words in ((late, ", and 138,600 packets with it; the stream came back 40 s after "
                                  "the link."),
                           (dry, "; no packet came after the link was back.")):  # fmt: skip
        r = analyze({"summaries": {"tab1": [{"wifi": {"rssi_dbm_min": -50}}]},
                     "events": wifi_drop("tab1", 105.0, 107.0), "multicast_path": "primed",
                     "seconds": {"tab1|1": secs_of}, "offsets": {"tab1|1": 0.0}})  # fmt: skip
        assert rules(r) == ["R-31"] and words in r["findings"][0]["text"], r["findings"]
    calm = wifi_secs(range(0), range(105, 107), {})
    assert rules(run(wifi_drop("tab1", 105.0, 107.0), tab1_1=calm, pc_1=pc)) == []


def test_the_router_is_not_cleared_of_what_it_did() -> None:
    """GAP-313: "the cause is on that receiver's side, not the router" (R-24, high) stood
    next to "the router moved its Wi-Fi channel" (R-20, high) for the same loss, next to a
    loss two receivers had in the same second (R-05), and next to a stall (R-27), which the
    user takes for the router's (2026-12-05)."""
    pc, one = secs({}, rx=3300), wifi_secs(range(0), range(0), {106: 900})
    base: dict[str, Any] = {
        "summaries": {"tab1": [{"wifi": {"rssi_dbm_min": -50}}]},
        "events": [],
        "seconds": {"tab1|1": one, "pc|1": pc},
        "offsets": {"tab1|1": 0.0, "pc|1": 0.0},
    }
    assert rules(analyze(base)) == ["R-24"]  # nothing else known: its own side
    moved = analyze({**base, "events": [event("ZL-NET-016", "tab1", 105.0)]})
    assert rules(moved) == ["R-20"]
    both = analyze({**base, "seconds": {**base["seconds"], "tab2|2": one},
                    "offsets": {**base["offsets"], "tab2|2": 0.0}})  # fmt: skip
    assert "R-05" in rules(both) and "R-24" not in rules(both)
    igmp = analyze({**base, "events": [join("tab1", -156.0)]})  # 262 s before the loss
    assert "R-02" in rules(igmp) and "R-24" not in rules(igmp)  # the router's membership timer
    stall = wifi_secs(range(105, 108), range(0), {108: 9900})
    r = analyze({**base, "seconds": {"tab1|1": stall, "pc|1": pc}})
    assert rules(r) == ["R-27"]
    # a drop of 12 s that came back on another channel: the router moved it (R-20), though
    # the move is seen 12 s after the loss began
    long = wifi_secs(range(105, 117), range(105, 117), {117: 39600})
    r = analyze({**base, "seconds": {"tab1|1": long, "pc|1": pc},
                 "events": [*wifi_drop("tab1", 105.0, 117.0),
                            event("ZL-NET-016", "tab1", 117.0)]})  # fmt: skip
    assert rules(r) == ["R-20"]


def test_a_card_that_waits_for_its_address_is_no_second_drop() -> None:
    """GAP-317: the receiver's own word that its card has no address (3 s of silence or more)
    comes inside a Wi-Fi drop or right after it. It is no drop of its own (R-31) and no cable
    (R-19), and the router is asked for the time after the address is back only (R-21)."""

    def said(t: float, back: float) -> list[dict[str, Any]]:
        card = {"nic": "wlan0", "wifi": None}
        return [{"code": "ZL-NET-015", "device": "pc", "run_s": t, "level": "warn",
                 "data": {"nic": "wlan0", "kind": "no_address", "after": {**card, "ip": None},
                          "before": {**card, "ip": "192.0.2.13"}}},
                {"code": "ZL-INFO", "device": "pc", "run_s": back, "level": "info",
                 "data": {"nic": "wlan0", "kind": "address",
                          "clears": ["ZL-NET-015"]}}]  # fmt: skip

    def of(stream: int, events: list[dict[str, Any]]) -> dict[str, Any]:
        rows = wifi_secs(range(100, stream), range(100, 110),
                         {stream: 3300 * (stream - 100), 300: 5})  # fmt: skip
        return analyze({"summaries": {"pc": [{"wifi": {"rssi_dbm_min": -50}}]}, "events": events,
                        "seconds": {"pc|1": rows}, "offsets": {"pc|1": 0.0}})  # fmt: skip

    drop = wifi_drop("pc", 100.0, 110.0)
    r = of(118, [*drop, *said(112.0, 118.0)])
    assert rules(r) == ["R-31"], r["findings"]
    text = r["findings"][0]["text"]
    assert "lost for 10 s at 100 s" in text and "such drops" not in text
    assert "came back 8 s after the link" in text
    r = of(140, [*drop, *said(112.0, 118.0)])  # the address was back 22 s before the stream
    assert rules(r) == ["R-21"] and "22 s after the card had its address" in (
        r["findings"][0]["text"])  # fmt: skip
    assert rules(of(140, drop)) == ["R-21"]  # nothing said about the address: as before


def test_a_wifi_that_never_came_back_is_no_cable() -> None:
    """GAP-313: R-19 ("change the cable or port") left out only the Wi-Fi drops that ended."""
    lost = {"tab1|1": wifi_secs(range(106, 900), range(106, 900), {105: 40})}
    drop = wifi_drop("tab1", 105.0, None)
    for before in (drop[0]["data"]["before"], {"nic": "wlan0", "wifi": None}):  # not read then
        drop[0]["data"]["before"] = before
        r = analyze({"summaries": {}, "events": drop, "seconds": lost,
                     "offsets": {"tab1|1": 0.0}})  # fmt: skip
        assert "R-19" not in rules(r) and "R-31" in rules(r), before


def test_order_strongest_then_earliest() -> None:
    events = [event("ZL-NET-005", "rx", 50.0), event("ZL-NET-003", "rx", 10.0)]
    r = analyze({"summaries": {"rx": [cell(0, loss={"duplicates": 1})]}, "events": events})
    assert rules(r) == ["R-01", "R-14", "R-16"]  # high by time, then medium


def test_single_packets_lost_over_the_air_are_named_from_the_boxes_alone() -> None:
    """GAP-156: 10-11 the 100 h run lost 1 packet in 4 boxes, the records were never
    fetched and no cause was found. From the 5-minute summaries: one at a time, the PC
    dropped none, the Wi-Fi did not change, the delay jumped -> over the air (R-22)."""

    def box(i: int, lost: int, hi: float, burst: int = 1, host: int = 0) -> dict[str, Any]:
        return {"index": i, "start_elapsed_s": i * 300, "duration_s": 300,
                "loss": {"lost": lost, "loss_events": lost, "max_burst": burst,
                         "host_drop_loss": host},
                "jitter": {"delay_high_ms": hi, "delay_low_ms": -1.0},
                "wifi": {"rssi_dbm_min": -38, "channel": 149, "channel_changes": 0,
                         "bssid_changes": 0}}  # fmt: skip

    boxes = [box(0, 0, 1.0), box(4, 1, 20.1), box(5, 1, 17.7), box(19, 1, 29.1)]
    r = analyze({"summaries": {"rx": boxes}, "events": [], "seconds": None, "offsets": {}})
    f = next(x for x in r["findings"] if x["rule"] == "R-22")
    assert f["category"] == "Wi-Fi link" and f["at_s"] == 1200.0  # 2026-12-11 user
    assert "3 packet(s) lost one at a time in 3 box(es)" in f["text"] and "-38 dBm" in f["text"]
    assert "or the receiver's Wi-Fi card missed them" in f["text"]
    assert "More than one receiver" not in f["text"] and "let go" not in f["text"]
    # 2026-12-11 (R20261211-200116, user "패턴만 알림"): the clips that show the stream
    # held and let go at once are said; who held it is left to an air capture
    held = {"seq": 1, "count": 1, "gap_ms": 19.4, "held": True, "after": 73, "released": True}
    retried = {**held, "gap_ms": 157.5, "after": 50, "released": False}
    three = {**held, "count": 3}  # R-28's run of three, not R-22's (R20261211-200116)
    clips = [{"device": "rx", "ch": 2, "e": 10, "missing": [held]},
             {"device": "rx", "ch": 2, "e": 20, "missing": [{**held, "gap_ms": 21.6,
                                                             "after": 75}]},
             {"device": "rx", "ch": 2, "e": 30, "missing": [retried]},
             {"device": "rx", "ch": 2, "e": 35, "missing": [three]},
             {"device": "other", "ch": 1, "e": 40, "missing": [held]}]  # fmt: skip
    f = next(x for x in analyze({"summaries": {"rx": boxes}, "events": [], "seconds": None,
                                 "offsets": {}, "clips": clips})["findings"]
             if x["rule"] == "R-22")  # fmt: skip
    assert (
        "In 2 of 3 packet clip(s) nothing came for 19~22 ms, then 73~75 packets within 2 ms"
    ) in f["text"] and "an air capture tells which" in f["text"]
    two = analyze({"summaries": {"rx": boxes, "tab": [box(7, 1, 25.0)]}, "events": [],
                   "seconds": None, "offsets": {}})  # fmt: skip
    f2 = next(x for x in two["findings"] if x["rule"] == "R-22")
    assert "More than one receiver (rx, tab)" in f2["text"] and f2["devices"] == ["rx", "tab"]
    # 2026-12-11 review: on the run clock, as the report page places the boxes (the
    # receiver's own start was ~30 s early); the earliest box, whichever receiver
    on_clock = analyze({"summaries": {"rx": [{**b, "ch": 2} for b in boxes],
                                      "tab": [{**box(3, 1, 25.0), "ch": 3}]},
                        "events": [], "seconds": None,
                        "offsets": {"rx|2": 32.4, "tab|3": 35.0}})  # fmt: skip
    assert next(x for x in on_clock["findings"] if x["rule"] == "R-22")["at_s"] == 935.0
    for spoil in (box(4, 1, 2.0), box(4, 1, 20.0, host=1), box(4, 3, 20.0, burst=3)):
        r2 = analyze({"summaries": {"rx": [spoil]}, "events": [], "seconds": None,
                      "offsets": {}})  # fmt: skip
        assert "R-22" not in rules(r2)  # no jump / the PC dropped it / a burst
    # 2026-11-27 R20261127-011120: far from the first packet's delay but not moving
    # (a PC's ~17 ms, a tablet's ~-90 ms) is no jump; the 10 s window is the variation
    still = {**box(4, 1, 30.9), "jitter": {"delay_high_ms": 30.9, "delay_low_ms": 17.0,
                                           "pdv_window_ms": 4.0}}  # fmt: skip
    tablet = {**box(4, 1, -40.0), "jitter": {"delay_high_ms": -85.0, "delay_low_ms": -90.0}}
    for spoil in (still, tablet):
        r2 = analyze({"summaries": {"rx": [spoil]}, "events": [], "seconds": None,
                      "offsets": {}})  # fmt: skip
        assert "R-22" not in rules(r2)
    moved = {**still, "jitter": {**still["jitter"], "pdv_window_ms": 16.7}}
    r2 = analyze({"summaries": {"rx": [moved]}, "events": [], "seconds": None, "offsets": {}})
    assert "delay jump of 17 ms" in next(x for x in r2["findings"] if x["rule"] == "R-22")["text"]
    wired = [{**box(4, 1, 20.0), "wifi": None}]
    assert "R-22" not in rules(analyze({"summaries": {"rx": wired}, "events": [],
                                        "seconds": None, "offsets": {}}))  # fmt: skip


def test_wifi_that_held_the_packets_then_released_them() -> None:
    """2026-10-16 night run: np ~30/s for seconds, then 17~19k/s (6x) with the PC's own
    drops (hd). R-07 said "the receiver dropped them"; the cause was before the PC."""
    rows = secs({}, n=120, np=3300)
    for e in (50, 51, 52):
        rows[e] |= {"np": 40}
    rows[53] |= {"np": 19000, "hd": 5900, "lost": 5900}
    summaries = {"rx": [cell(lost=5900, loss={"host_drop_loss": 5900}, wifi={"rssi_dbm_min": -23})]}
    r = analyze({"summaries": summaries, "events": [], "seconds": {"rx|1": rows},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    found = {f["rule"]: f for f in r["findings"]}
    assert "R-23" in found and "R-07" not in found
    assert "3 s" in found["R-23"]["text"] and "6x" in found["R-23"]["text"]
    # 2026-10-17: never "the router" alone -- the receiving card's driver holds the same way
    assert found["R-23"]["category"] == "Wi-Fi link" and "card" in found["R-23"]["text"]
    rows[51] |= {"nd": 39}  # the card dropped packets itself: the card first
    r2 = analyze({"summaries": summaries, "events": [], "seconds": {"rx|1": rows},
                  "offsets": {"rx|1": 0.0}})  # fmt: skip
    f2 = {f["rule"]: f for f in r2["findings"]}["R-23"]
    assert f2["category"] == "Receiver Wi-Fi card" and "dropped 39 packets itself" in f2["text"]
    stalled = [dict(x) for x in rows]  # 2026-12-04: the socket got everything; only the
    for e in (50, 51, 52):  # card's counter stood still -- no hold
        stalled[e] |= {"rx": 3300, "nd": 0}
    r3 = analyze({"summaries": summaries, "events": [], "seconds": {"rx|1": stalled},
                  "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert "R-23" not in {f["rule"] for f in r3["findings"]}
    rows[51] |= {"nd": 0}
    rows[53] |= {"hd": 0}  # a burst with no drops of its own: nothing to explain
    r = analyze({"summaries": summaries, "events": [], "seconds": {"rx|1": rows},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    assert "R-23" not in {f["rule"] for f in r["findings"]}


def test_a_busy_receiver_pc_is_not_the_routers_wifi() -> None:
    """2026-10-17: the night run's last 64,038 drops came while the T460 was at 100 % CPU
    making evidence pictures (RCV-016 / SYS-003); the starved sampling looked like a
    Wi-Fi hold. With the PC busy then, R-23 stays quiet and R-07 (the PC) remains."""
    rows = secs({}, n=120, np=3300)
    for e in (50, 51, 52):
        rows[e] |= {"np": 40}
    rows[53] |= {"np": 19000, "hd": 5900, "lost": 5900}
    summaries = {"rx": [cell(lost=5900, loss={"host_drop_loss": 5900})]}
    busy = [{"code": "ZL-SYS-003", "device": "rx", "run_s": 40.0}]
    r = analyze({"summaries": summaries, "events": busy, "seconds": {"rx|1": rows},
                 "offsets": {"rx|1": 0.0}})  # fmt: skip
    rules = {f["rule"] for f in r["findings"]}
    assert "R-23" not in rules and "R-07" in rules


def test_one_receiver_loses_while_another_on_its_channel_gets_all() -> None:
    """R-24 (2026-10-24): a tablet lost a burst every ~35 min while the PC on the same
    channel and router got every packet: the tablet's side (its own Wi-Fi scan)."""
    pc = secs({}, rx=3300)
    tab = secs({300: 2200, 301: 2100}, rx=1200)
    tab[300]["wsc"] = 1
    other_ch = secs({300: 2000}, rx=1200)
    offsets = {"pc|1": 0.0, "tablet-2|1": 0.0, "tablet-1|2": 0.0}
    r = analyze({"summaries": {}, "events": [], "offsets": offsets,
                 "seconds": {"pc|1": pc, "tablet-2|1": tab, "tablet-1|2": other_ch}})  # fmt: skip
    hit = next(x for x in r["findings"] if x["rule"] == "R-24")
    assert hit["devices"] == ["tablet-2"] and hit["category"] == "Receiver"
    assert "scanned for Wi-Fi" in hit["text"] and "pc" in hit["text"]  # tablet-1: no peer
    same = {"a|1": secs({300: 5}, rx=3000), "b|1": secs({300: 5}, rx=3000)}
    both = analyze({"summaries": {}, "events": [], "offsets": {"a|1": 0.0, "b|1": 0.0},
                    "seconds": same})  # fmt: skip
    assert "R-24" not in rules(both)  # both lost: not one receiver's side


def test_one_receiver_alone_is_found_with_real_clock_offsets() -> None:
    """2026-11-26 (R20261122-223747): every receiver's seconds start at its own fraction
    on the run clock (28.032, 28.422, 30.547); R-24 looked them up by whole seconds and
    so never fired, though tablet-1 lost 37 packets while the others got every one."""
    offsets = {"tablet-1|1": 28.032, "t460-rx|1": 28.422, "tablet-2|1": 30.547}
    seconds = {"tablet-1|1": secs({5: 4, 99: 2, 100: 3}, rx=3300),
               "t460-rx|1": secs({}, rx=3300), "tablet-2|1": secs({}, rx=3300)}  # fmt: skip
    r = analyze({"summaries": {}, "events": [], "offsets": offsets, "seconds": seconds})
    hit = next(x for x in r["findings"] if x["rule"] == "R-24")
    assert hit["devices"] == ["tablet-1"] and "2 loss burst(s)" in hit["text"]
    # a peer that has no line for that moment proves nothing
    gap = [x for x in secs({}, rx=3300) if x["e"] not in (4, 5, 6)]
    r = analyze({"summaries": {}, "events": [], "offsets": {"a|1": 0.25, "b|1": 0.75},
                 "seconds": {"a|1": secs({5: 4}, rx=3300), "b|1": gap}})  # fmt: skip
    assert "R-24" not in {f["rule"] for f in r["findings"]}


def test_a_link_drop_explains_only_its_own_receivers_loss() -> None:
    """2026-11-26 review: R-19 put one receiver's cable drop on another's loss."""
    seconds = {"a|1": secs({100: 5}), "b|1": secs({})}
    offsets = {"a|1": 0.0, "b|1": 0.0}

    def r19(events: list[dict[str, Any]]) -> bool:
        r = analyze({"summaries": {}, "events": events, "seconds": seconds, "offsets": offsets})
        return "R-19" in {f["rule"] for f in r["findings"]}

    assert not r19([event("ZL-NET-013", "b", 90.0)])  # the other receiver's cable
    assert r19([event("ZL-NET-013", "a", 90.0)])  # its own
    assert r19([event("ZL-NET-013", "sender", 90.0)])  # the sender's: everyone's


def test_a_primed_run_has_no_multicast_causes() -> None:
    """R20261127-011120 (primed unicast through a router without IGMP proxy): R-02 said
    "check that the router sends IGMP queries". A primed run has no IGMP, snooping or
    M2U; those rules are listed as not applicable."""
    offsets = {"rx|1": 20.0}
    data = {"summaries": {}, "events": [join("rx", 0.0)],
            "seconds": {"rx|1": secs({250: 30})}, "offsets": offsets}  # fmt: skip
    assert "R-02" in rules(analyze(data))
    primed = analyze({**data, "multicast_path": "primed"})
    assert "R-02" not in rules(primed)
    why = {m["rule"]: m["why"] for m in primed["missing"]}
    assert why["R-02"].startswith("primed unicast") and why["R-03"].startswith("primed")


def test_loss_right_after_a_beacon_long_hold_is_power_save() -> None:
    """R-26 (2026-11-27, R20261122-223747): tablet-1's 11 loss seconds each came within
    2 s of a second whose delay rose ~100 ms over its floor (one beacon interval); the
    analysis named no cause, and R-13 (no loss, RFC 3550 jitter > 50 ms) cannot see it."""

    def tab(holds: dict[int, float], lost_at: dict[int, int], **extra: Any) -> list[Any]:
        rows = secs(lost_at, n=120, dlo=-2.0, **extra)
        for r in rows:
            r["dhi"] = -2.0 + holds.get(r["e"], 15.0)
        return rows

    wifi = {"rssi_dbm_min": -30, "channel": 36}
    data = {"summaries": {"tab": [cell(2, wifi=wifi)]}, "events": [],
            "offsets": {"tab|1": 10.0}, "multicast_path": "igmp"}  # fmt: skip
    seconds = {"tab|1": tab({40: 104.0, 80: 99.0}, {41: 3, 81: 2})}
    f = next(x for x in analyze({**data, "seconds": seconds})["findings"] if x["rule"] == "R-26")
    assert f["devices"] == ["tab"] and f["at_s"] == 51.0 and f["confidence"] == "medium"
    assert "99~104 ms" in f["text"] and "tab 2 of 2" in f["text"] and "DTIM" in f["text"]
    assert "about one beacon interval (102.4 ms each)" in f["text"]
    two = analyze({**data, "seconds": {"tab|1": tab({40: 217.0, 80: 99.0}, {41: 3, 81: 2})}})
    t2 = next(x["text"] for x in two["findings"] if x["rule"] == "R-26")
    assert "99~217 ms, about 1~2 beacon intervals" in t2  # GAP-262: 217 ms is two, not one
    primed = analyze({**data, "seconds": seconds, "multicast_path": "primed"})
    text = next(x["text"] for x in primed["findings"] if x["rule"] == "R-26")
    assert "DTIM" not in text and "own Wi-Fi power save" in text  # unicast: no DTIM
    for spoil in (
        tab({40: 1500.0, 80: 1400.0}, {41: 3, 81: 2}),  # a stall, not a beacon
        tab({40: 104.0}, {41: 3, 81: 2, 100: 1, 110: 1}),  # one of four
        tab({40: 104.0, 80: 99.0}, {41: 3, 81: 2}, wsc=1),  # scanning: R-25's
    ):
        assert "R-26" not in rules(analyze({**data, "seconds": {"tab|1": spoil}}))
    wired = {**data, "summaries": {"tab": [cell(2)]}, "seconds": seconds}
    assert "R-26" not in rules(analyze(wired))
    assert missing(analyze({**data, "seconds": None}))["R-26"] == "1-second records not fetched yet"


def test_loss_while_the_tablets_other_apps_downloaded_is_r17() -> None:
    """R-17 (2026-11-28, "안만든거 다 만들어"; it was "later phase"): the tablet's other apps
    received far more than usual just before its loss seconds (02 7 ``orx``)."""

    def tab(busy: dict[int, int], lost_at: dict[int, int]) -> list[Any]:
        rows = secs(lost_at, n=120, orx=2_000)  # the usual: 2 kB a second
        for r in rows:
            r["orx"] = busy.get(r["e"], 2_000)
        return rows

    data = {"summaries": {"tab": [cell(4)]}, "events": [], "offsets": {"tab|2": 5.0}}
    seconds = {"tab|2": tab({58: 900_000, 59: 1_200_000}, {60: 4})}
    f = next(x for x in analyze({**data, "seconds": seconds})["findings"] if x["rule"] == "R-17")
    assert f["devices"] == ["tab"] and f["at_s"] == 65.0 and f["category"] == "Environment"
    assert "9.6 Mbps" in f["text"] and "tab 1 of 1" in f["text"] and f["confidence"] == "low"
    for spoil in (
        tab({58: 100_000}, {60: 4}),  # under 1 Mbps
        tab({50: 1_200_000}, {60: 4}),  # long before the loss
        tab({64: 1_200_000}, {60: 4}),  # after what the app's delay explains
        tab({58: 1_200_000}, {}),  # no loss at all
    ):
        assert "R-17" not in rules(analyze({**data, "seconds": {"tab|2": spoil}}))
    late = analyze({**data, "seconds": {"tab|2": tab({63: 1_200_000}, {60: 4})}})
    assert "R-17" in rules(late)  # counted 3 s late (the app waits until it stayed)
    old_app = {"tab|2": secs({60: 4}, n=120)}  # an app before 1207 counts nothing
    assert missing(analyze({**data, "seconds": old_app}))["R-17"].startswith("no tablet counted")
    assert missing(analyze({**data, "seconds": None}))["R-17"] == "1-second records not fetched yet"


def test_more_wireless_receivers_lost_where_fewer_did_not_is_r11() -> None:
    """R-11 (2026-11-28, "안만든거 다 만들어"; it was "later phase"): this run lost on its 3
    wireless receivers; an earlier run with 1 at the same quality and path lost none."""
    wifi = {"rssi_dbm_min": -40}
    summaries = {"tab-1": [cell(5, wifi=wifi)], "tab-2": [cell(0, wifi=wifi)],
                 "tab-3": [cell(2, wifi=wifi)], "pc": [cell(0)]}  # fmt: skip
    one = {"run_id": "R20261127-011120", "quality": "UHD", "multicast_path": "primed",
           "measured_s": 1800.0, "wireless": ["tab-1"], "lost": 0}  # fmt: skip
    data = {"summaries": summaries, "events": [], "quality": "UHD",
            "multicast_path": "primed", "earlier": [one]}  # fmt: skip
    f = next(x for x in analyze(data)["findings"] if x["rule"] == "R-11")
    assert f["devices"] == ["tab-1", "tab-2", "tab-3"] and f["category"] == "Router"
    assert (
        "With 3 wireless receivers 7 packets" in f["text"]
        and "R20261127-011120 with 1" in f["text"]
    )
    assert "M2U" not in f["text"]  # primed: one stream per receiver, no copying
    for spoil in (
        {**one, "lost": 3},  # it lost too
        {**one, "quality": "HD"},  # another quality
        {**one, "multicast_path": "igmp"},  # another path
        {**one, "measured_s": 120.0},  # too short to say "none"
        {**one, "wireless": ["a", "b", "c"]},  # not fewer
    ):
        got = analyze({**data, "earlier": [spoil]})
        assert "R-11" not in rules(got) and missing(got)["R-11"].startswith("no earlier run")
    calm = {**summaries, "tab-1": [cell(0, wifi=wifi)], "tab-3": [cell(0, wifi=wifi)]}
    assert "R-11" not in rules(analyze({**data, "summaries": calm}))  # no loss now


def test_duplicates_on_a_primed_run_are_not_blamed_on_m2u() -> None:
    """2026-12-03 (R20261203-203518): R-16 said "the router may send both the multicast and
    its M2U copy" on a primed unicast run, where neither exists."""
    dup = {"tab": [cell(0, loss={"duplicates": 32})]}
    igmp = next(f for f in analyze({"summaries": dup, "multicast_path": "igmp"})["findings"]
                if f["rule"] == "R-16")  # fmt: skip
    assert "M2U" in igmp["text"] and igmp["confidence"] == "medium"
    primed = next(f for f in analyze({"summaries": dup, "multicast_path": "primed"})["findings"]
                  if f["rule"] == "R-16")  # fmt: skip
    assert primed["text"].startswith("32 duplicate packets arrived on a unicast flow")
    assert "M2U copy" not in primed["text"] and primed["confidence"] == "low"


def test_one_rare_hold_right_before_the_only_loss_is_r26_low() -> None:
    """2026-12-03 (R20261203-203518): tablet-1's only loss second (2 packets) came right
    after its only hold after the warm-up (230 ms); no cause was named."""

    def tab(holds: dict[int, float], lost_at: dict[int, int]) -> list[Any]:
        rows = secs(lost_at, n=600, dlo=-90.0)
        for r in rows:
            r["dhi"] = -90.0 + holds.get(r["e"], 12.0)
        return rows

    wifi = {"rssi_dbm_min": -30, "channel": 153}
    data = {"summaries": {"tab": [cell(2, wifi=wifi)]}, "events": [],
            "offsets": {"tab|1": 0.0}, "multicast_path": "primed"}  # fmt: skip
    start = {76: 78.0, 77: 78.0, 78: 78.0, 79: 78.0}  # holds in a row: one episode
    one = analyze({**data, "seconds": {"tab|1": tab({**start, 383: 230.0}, {384: 2})}})
    f = next(x for x in one["findings"] if x["rule"] == "R-26")
    assert f["confidence"] == "low" and "tab 1 of 1" in f["text"]
    often = {**start, 383: 230.0, **{e: 90.0 for e in (100, 200, 300, 450, 500)}}
    busy = analyze({**data, "seconds": {"tab|1": tab(often, {384: 2})}})
    assert "R-26" not in rules(busy)  # holds are common there: one is no evidence


def test_a_card_not_in_the_test_explains_no_loss() -> None:
    """2026-12-04 (R20261204-181557): the T460's home Wi-Fi card, not in the test, went down
    and up ~40 times, noted as info; R-19 still said "high: loss began after a link loss"
    for three single Wi-Fi losses on the test card."""
    seconds, offsets = {"rx|1": secs({300: 1})}, {"rx|1": 0.0}

    def found(level: str) -> set[str]:
        evs = [{**event("ZL-NET-015", "rx", 290.0), "level": level},
               {**event("ZL-NET-016", "rx", 299.0), "level": level}]  # fmt: skip
        return set(rules(analyze({"summaries": {}, "events": evs, "seconds": seconds,
                                  "offsets": offsets})))  # fmt: skip

    assert not {"R-19", "R-20"} & found("info")
    assert {"R-19", "R-20"} <= found("warn")


def test_r01_names_who_missed_the_stream_when_others_got_it() -> None:
    """2026-12-04 (R20261204-193702): the wired PC got everything, the Wi-Fi tablets nothing;
    R-01 said "No receiver got the test stream"."""
    got = cell()
    got["loss"] = {**got.get("loss", {}), "received": 997355}
    none = [event("ZL-NET-003", "tab1", 50.0), event("ZL-NET-003", "tab2", 50.0)]
    r = analyze({"summaries": {"pc": [got]}, "events": none})
    f = next(x for x in r["findings"] if x["rule"] == "R-01")
    assert f["text"].startswith("tab1, tab2 got no stream while pc did")
    # 2026-12-10 (R20261210-205154): a tablet on no Wi-Fi at all is not the router's
    off = {**event("ZL-TAB-005", "tab1", 0.0),
           "text": "tab1: not connected to any Wi-Fi, so it will get no video."}  # fmt: skip
    r = analyze({"summaries": {"pc": [got]}, "events": [off, *none]})
    f = next(x for x in r["findings"] if x["rule"] == "R-01")
    assert f["text"].startswith("tab2 got no stream while pc did") and f["devices"] == ["tab2"]
    r = analyze({"summaries": {"pc": [got]}, "events": [off, none[0]]})
    assert "R-01" not in rules(r)
    alone = analyze({"summaries": {}, "events": [event("ZL-NET-003", "rx", 5.0)]})
    assert next(x for x in alone["findings"] if x["rule"] == "R-01")["text"].startswith(
        "No receiver got the test stream"
    )


def test_a_loss_after_seconds_with_no_packets_is_not_power_save() -> None:
    """2026-12-04 (R20261204-223004): tablet-2 got nothing for 5 s, then lost 18,578; the
    seconds with no packets carry no delay, so R-26 saw only the 83 ms rise in the second
    the stall ended and named it a beacon hold."""

    def tab(stall: range) -> list[Any]:
        rows = secs({216: 18578}, n=600, dlo=-58.0)
        for r in rows:
            r["dhi"] = -58.0 + (82.6 if r["e"] == 215 else 12.0)
            if r["e"] in stall:
                r["rx"] = 0
                del r["dlo"], r["dhi"]
        return rows

    wifi = {"rssi_dbm_min": -25, "channel": 153}
    data = {"summaries": {"tab": [cell(2, wifi=wifi)]}, "events": [],
            "offsets": {"tab|1": 0.0}, "multicast_path": "primed"}  # fmt: skip
    assert "R-26" in rules(analyze({**data, "seconds": {"tab|1": tab(range(0))}}))
    assert "R-26" not in rules(analyze({**data, "seconds": {"tab|1": tab(range(210, 215))}}))


def test_frozen_seconds_with_no_packets_are_not_clean_packets() -> None:
    """2026-12-04 (R20261204-230451): both tablets got nothing for 10-25 s; the gap's loss
    is counted only when it ends, so its frozen seconds looked "packets clean" and R-08
    (high, the receiver side) blamed the players for the router's outage."""
    rows = secs({322: 33223}, n=400)
    for r in rows:
        if 311 <= r["e"] <= 320:
            r["rx"], r["pb"] = 0, "freeze"
    data = {"summaries": {"tab": [cell(2)]}, "events": [], "offsets": {"tab|1": 0.0}}
    assert "R-08" not in rules(analyze({**data, "seconds": {"tab|1": rows}}))
    rows[100]["pb"] = "freeze"  # a freeze with packets coming and none lost: still R-08
    assert "R-08" in rules(analyze({**data, "seconds": {"tab|1": rows}}))


def test_a_player_still_frozen_after_an_outage_is_not_the_receivers() -> None:
    """2026-12-04 (R20261204-230451 tablet-2): after a 25 s outage the player stayed
    frozen and restarted 4 s after the packets came back; that tail of the outage was
    R-08 (high, the receiver side). The whole run of trouble counts, not just ±2 s."""
    rows = secs({336: 84338}, n=400)
    for r in rows:
        if 310 <= r["e"] <= 334:
            r["rx"], r["pb"] = 0, "freeze"
        elif 335 <= r["e"] <= 339:
            r["pb"] = "restart" if r["e"] == 339 else "freeze"
    data = {"summaries": {"tab": [cell(2)]}, "events": [], "offsets": {"tab|1": 0.0}}
    assert "R-08" not in rules(analyze({**data, "seconds": {"tab|1": rows}}))
    rows[100]["pb"] = "freeze"  # trouble that began with clean packets: still R-08
    assert "R-08" in rules(analyze({**data, "seconds": {"tab|1": rows}}))


def test_one_loss_inside_a_long_player_outage_does_not_hide_it() -> None:
    """2026-12-04 (R20261204-232451): Agent Desktop was killed, so the PC player was gone
    for 411 s; one packet lost in that time must not make all of it "not clean"."""
    rows = secs({290: 1}, n=400)
    rows[98]["cc"] = 3  # a CC error 2 s before it began
    for r in rows:
        if 100 <= r["e"] <= 399:
            r["pb"] = "none"
    data = {"summaries": {"pc": [cell(2)]}, "events": [], "offsets": {"pc|2": 0.0}}
    assert "R-08" in rules(analyze({**data, "seconds": {"pc|2": rows}}))


def test_two_tablets_silent_in_the_same_second_are_together() -> None:
    """2026-12-05 (R20261205-041321): both tablets got nothing from 2497 s, one for 3 s
    and one for 14 s. A gap's loss is counted when packets come back, so the losses
    stood at 2501 and 2511 and R-05 did not see them together; an outage's loss starts
    where it began. A freeze 3 s after the 14 s outage is its tail, not R-08."""
    a, b = secs({2501: 8760}, n=2600, rx=3320), secs({2511: 47127}, n=2600, rx=3320)
    a[2498]["rx"], a[2499]["rx"], a[2500]["rx"] = 685, 0, 558
    b[2510]["rx"] = 634
    for r in b[2497:2510]:
        r["rx"] = 0
    b[2514]["pb"] = "freeze"
    got = losses({"t1|3": a, "t2|1": b}, {"t1|3": 0.0, "t2|1": 0.0})
    assert sorted((x.device, x.start_s) for x in got) == [("t1", 2498.0), ("t2", 2497.0)]
    data = {"summaries": {"t1": [cell(2)], "t2": [cell(2)]}, "events": [],
            "offsets": {"t1|3": 0.0, "t2|1": 0.0}, "seconds": {"t1|3": a, "t2|1": b}}  # fmt: skip
    got_rules = rules(analyze(data))
    assert "R-05" in got_rules and "R-08" not in got_rules


def delays(n: int, low: float, high: float, at: dict[int, float]) -> list[dict[str, Any]]:
    """1-second lines with a steady delay low..high, and high + rise at the given seconds."""
    return [{"type": "s", "e": e, "rx": 3300, "lost": 0, "dlo": low,
             "dhi": high + at.get(e, 0.0)} for e in range(n)]  # fmt: skip


def test_a_box_yellow_for_its_delay_says_whose_link_held_the_packets() -> None:
    """R-29 (2026-12-11 user "노란 칸 규칙 추가해"; R20261205-165529): tablet-1's box was
    yellow for a delay variation of 151 ms, no loss, and no candidate said why. That second
    it rose ~138 ms over its usual, t460-rx and tablet-2 ~17 ms: its own Wi-Fi link."""
    yellow = cell(jitter={"pdv_window_ms": 151.5}, wifi={"rssi_dbm_min": -30},
                  start_elapsed_s=900, duration_s=300)  # fmt: skip
    calm = cell(jitter={"pdv_window_ms": 40.0}, wifi={"rssi_dbm_min": -30},
                start_elapsed_s=900, duration_s=300)  # fmt: skip
    summaries = {"tab1": [yellow], "tab2": [calm], "pc": [calm]}
    offsets = {"tab1|3": 34.0, "tab2|1": 35.0, "pc|2": 32.0}

    def run(tab2: float, pc: float) -> dict[str, Any]:
        seconds = {"tab1|3": delays(1300, -100.0, -85.0, {953: 138.0}),
                   "tab2|1": delays(1300, -45.0, -30.0, {952: tab2}),
                   "pc|2": delays(1300, 13.5, 17.5, {955: pc})}  # fmt: skip
        return analyze({"summaries": summaries, "events": [], "seconds": seconds,
                        "offsets": offsets})  # fmt: skip

    f = next(x for x in run(18.0, 17.0)["findings"] if x["rule"] == "R-29")
    assert f["category"] == "Wi-Fi link" and f["devices"] == ["tab1"] and f["at_s"] == 987.0
    assert "rose 138 ms" in f["text"] and "pc +17 ms, tab2 +18 ms" in f["text"]
    assert "not the sender" in f["text"]
    some = next(x for x in run(120.0, 17.0)["findings"] if x["rule"] == "R-29")
    assert some["category"] == "Router Wi-Fi" and some["devices"] == ["tab1", "tab2"]
    assert "tab2 +120 ms rose with it, pc +17 ms much less" in some["text"]
    every = next(x for x in run(120.0, 90.0)["findings"] if x["rule"] == "R-29")
    assert every["category"] == "Shared path" and "every other receiver" in every["text"]
    lossy = {**summaries, "tab1": [{**yellow, "loss": {**yellow["loss"], "lost": 3}}]}
    r = analyze({"summaries": lossy, "events": [], "offsets": offsets,
                 "seconds": {"tab1|3": delays(1300, -100.0, -85.0, {953: 138.0})}})  # fmt: skip
    assert "R-29" not in rules(r)  # a red box: the loss rules speak for it
    r = analyze({"summaries": {"tab1": [yellow]}, "events": [], "seconds": None})
    assert missing(r)["R-29"] == NOT_FETCHED


def test_receivers_each_held_alone_get_a_finding_of_their_own() -> None:
    """2026-12-11 review (R20261205-231659): t460-rx's and tablet-1's yellow boxes, each
    held alone at its own time, made one R-29 worded from t460-rx's numbers, so tablet-1's
    box pointed at t460-rx's link. Each receiver held alone now gets its own finding."""

    def box(start: int, pdv: float) -> dict[str, Any]:
        return cell(jitter={"pdv_window_ms": pdv}, wifi={"rssi_dbm_min": -30},
                    start_elapsed_s=start, duration_s=300)  # fmt: skip

    summaries = {"tab1": [box(300, 40.0), box(900, 151.5)],
                 "pc": [box(300, 320.0), box(900, 40.0)], "tab2": [box(300, 40.0)]}  # fmt: skip
    offsets = {"tab1|3": 34.0, "tab2|1": 35.0, "pc|2": 32.0}
    seconds = {"tab1|3": delays(1300, -100.0, -85.0, {953: 138.0}),
               "tab2|1": delays(1300, -45.0, -30.0, {}),
               "pc|2": delays(1300, 13.5, 17.5, {400: 290.0})}  # fmt: skip
    r = analyze({"summaries": summaries, "events": [], "seconds": seconds, "offsets": offsets})
    got = {tuple(f["devices"]): f["text"] for f in r["findings"] if f["rule"] == "R-29"}
    assert set(got) == {("pc",), ("tab1",)}
    assert "delay of pc rose 290 ms" in got[("pc",)] and "tab1" not in got[("pc",)].split(
        "while")[0]  # fmt: skip
    assert "delay of tab1 rose 138 ms" in got[("tab1",)]
    assert "such boxes" not in got[("tab1",)] + got[("pc",)]


def test_clean_packet_playback_trouble_is_placed_at_its_earliest_second() -> None:
    """2026-12-11 review: R-08 took the first receiver's first second, not the earliest of
    all; the report page shows a cause only in a range that holds its time."""
    late, early = secs({}, n=600, pb="ok", rx=3300), secs({}, n=600, pb="ok", rx=3300)
    late[500] = {**late[500], "pb": "audio_gap"}
    early[100] = {**early[100], "pb": "audio_gap"}
    data = {"summaries": {}, "events": [], "seconds": {"a|1": late, "b|2": early},
            "offsets": {"a|1": 30.0, "b|2": 31.0}}  # fmt: skip
    f = next(x for x in analyze(data)["findings"] if x["rule"] == "R-08")
    assert f["at_s"] == 131.0 and f["devices"] == ["a", "b"]


def test_loss_in_the_senders_trouble_is_left_to_r09() -> None:
    """2026-12-12 (R20261212-093722): the sender's Wi-Fi card reset for 17 s and every
    pacer fell behind; R-09 said so, but R-05 also named the router's shared path (and R-28,
    R-26, R-29 other causes) for the same seconds."""
    from modules.iptv.analysis import _sender_windows

    seconds = {"a|1": secs({300: 5}), "b|2": secs({300: 5})}
    offsets = {"a|1": 10.0, "b|2": 10.4}

    def late(ch: int | None, t: float) -> dict[str, Any]:
        return {"code": "ZL-SND-025", "device": "snd", "run_s": t,
                "data": {} if ch is None else {"ch": ch}}  # fmt: skip

    both = [late(1, 311.0), late(2, 311.0)]
    r = analyze({"summaries": {}, "events": both, "seconds": seconds, "offsets": offsets})
    assert "R-05" not in rules(r)
    whole_pc = analyze({"summaries": {}, "events": [late(None, 309.0)], "seconds": seconds,
                        "offsets": offsets})  # fmt: skip
    assert "R-05" not in rules(whole_pc)
    # another channel's flow falling behind does not explain these two
    other = analyze({"summaries": {}, "events": [late(3, 311.0)], "seconds": seconds,
                     "offsets": offsets})  # fmt: skip
    assert "R-05" in rules(other)
    # a dead sender's window lasts until an event clears it
    dead = {"code": "ZL-SND-005", "device": "snd", "run_s": 100.0, "data": {"ch": 1}}
    back = {"code": "ZL-INFO", "device": "snd", "run_s": 160.0,
            "data": {"clears": ["ZL-SND-005"]}}  # fmt: skip
    assert _sender_windows([dead, back]) == [(98.0, 164.0, 1)]
    assert _sender_windows([dead])[0][1] == float("inf")


def test_stalls_on_two_tablets_together_twice_say_each_count_and_both_times() -> None:
    """GAP-263 (R20261212-170111): both tablets stalled together at 355 s and at 994 s;
    R-27 read "tablet-2 ... (4 such stalls in the run)" and named only the first time."""

    def tab(first: int, second: int) -> list[dict[str, Any]]:
        rows = stall_seconds(range(first, first + 10), first + 11, 30000, n=1200)
        for e in range(second, second + 6):
            rows[e] = {**rows[e], "rx": 0}
        rows[second + 7] = {**rows[second + 7], "lost": 18000}
        return rows

    wifi = {d: [cell(wifi={"rssi_dbm_min": -27})] for d in ("tab1", "tab2")}
    pc = [{"type": "s", "e": e, "rx": 3300, "lost": 0} for e in range(1200)]
    seconds = {"tab1|3": tab(320, 960), "tab2|1": tab(320, 960), "pc|2": pc}
    offsets = {"tab1|3": 35.0, "tab2|1": 35.0, "pc|2": 35.0}
    r = analyze({"summaries": wifi, "events": [], "seconds": seconds, "offsets": offsets})
    f = next(x for x in r["findings"] if x["rule"] == "R-27")
    assert "(4 such stalls in the run: tab1 2, tab2 2)" in f["text"]
    assert ", 2 times in this run)" in f["text"]


def test_a_receiver_whose_player_never_started_is_not_the_routers() -> None:
    """GAP-266 (R20261212-175251): t460-rx's Agent Desktop had no iptv player (RCV-019);
    R-01 said multicast reaches some receivers and not it, R-18 named no step."""
    got = cell()
    got["loss"] = {**got.get("loss", {}), "received": 997355}
    nop = {**event("ZL-RCV-019", "rx", 40.0),
           "text": "this Agent Desktop has no player for module iptv"}  # fmt: skip
    evs = [nop, event("ZL-RUN-009", "rx", 41.8), event("ZL-NET-003", "rx", 51.0)]
    r = analyze({"summaries": {"tab": [got]}, "events": evs})
    assert "R-01" not in rules(r)
    f = next(x for x in r["findings"] if x["rule"] == "R-18")
    assert f["text"].startswith("rx: the player never started (this Agent Desktop has no")
    assert "not the network" in f["text"]


def test_a_tablet_without_a_picture_is_not_the_routers_either() -> None:
    """GAP-304: as GAP-266, for a tablet (TAB-015) — and said without a RUN-009, which no
    longer comes with it."""
    got = cell()
    got["loss"] = {**got.get("loss", {}), "received": 997355}
    dark = {**event("ZL-TAB-015", "tab1", 40.0),
            "text": "Player did not start on tab1: no picture in 15 s"}  # fmt: skip
    evs = [event("ZL-NET-003", "tab1", 30.0), dark]
    r = analyze({"summaries": {"pc": [got]}, "events": evs})
    assert "R-01" not in rules(r)
    f = next(x for x in r["findings"] if x["rule"] == "R-18")
    assert f["devices"] == ["tab1"] and "not the network" in f["text"]
    assert "the ZeroLoss app in front" in f["text"] and "Agent Desktop" not in f["text"]


def test_r01_on_a_primed_run_names_the_prime_not_igmp() -> None:
    """GAP-267: R-01 said IGMP proxy, snooping or M2U on a primed unicast run."""
    got = cell()
    got["loss"] = {**got.get("loss", {}), "received": 997355}
    r = analyze({"summaries": {"pc": [got]}, "events": [event("ZL-NET-003", "tab1", 50.0)],
                 "multicast_path": "primed"})  # fmt: skip
    f = next(x for x in r["findings"] if x["rule"] == "R-01")
    assert f["text"].startswith("The primed unicast stream did not reach tab1")
    assert "IGMP" not in f["text"] and "M2U" not in f["text"]
