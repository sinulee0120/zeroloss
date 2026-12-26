"""The report next to its verdict (02 10, F15)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def test_each_box_that_is_not_green_says_why_next_to_the_verdict() -> None:
    """GAP-116: the user saw a red box with no loss and normal jitter and no reason —
    the report lists every box that is not green with its time and reasons."""
    from controller.report import cell_whys

    r = {"devices": [{"device": "t460-rx", "ch": 1, "cells": [
        {"start_elapsed_s": 600, "duration_s": 300, "color": "green", "reasons": []},
        {"start_elapsed_s": 900, "duration_s": 300, "color": "red",
         "reasons": ["TR 101 290 P1 errors 7", "sender trouble for 8 s (lost 0, P1 2)"]},
    ]}]}  # fmt: skip
    assert cell_whys(r) == ["t460-rx CH1 0h 15m to 0h 20m red: TR 101 290 P1 errors 7; "
                            "sender trouble for 8 s (lost 0, P1 2)"]  # fmt: skip


def test_the_range_takes_clock_times_and_a_problems_only_filter() -> None:
    """GAP-129 (user: "5분단위 결과 리스트도 시간.날짜 입력하면 필터링", "문제되는 부분만"): the
    range view takes a date and time as well as a run time, and lists the boxes that are
    not green with when they began and why."""
    from controller.report_page import SCRIPT, section

    page = section({"devices": [], "end_s": 600, "started_utc": "2026-10-04T01:15:40Z",
                    "minutes": {}, "hours": [], "analysis": [], "verdict": "PASS"})  # fmt: skip
    assert 'data-q="bad"' in page and 'id="list"' in page and "2026-10-09 14:30" in page
    assert "function clock(t)" in SCRIPT and "function troubleList()" in SCRIPT


def test_the_report_graph_has_axes_and_the_clock() -> None:
    """GAP-139 (user: "the final report must show the whole test from start to end"):
    charts drawn to the pixel with grid values and clock times, not one stretched line."""
    from controller.report_page import SCRIPT, section

    html = section({"devices": [], "minutes": {}, "hours": [], "analysis": [],
                    "verdict": "PASS", "end_s": 0})  # fmt: skip
    assert '<div id="graph" class="graphs">' in html and 'preserveAspectRatio="none"' not in html
    assert "function chart(" in SCRIPT and "function clk(" in SCRIPT
    assert '<div id="fine" class="fine">' in html and "function fineDraw(" in SCRIPT  # GAP-147


def test_an_hour_file_wakes_only_its_own_waiters() -> None:
    """GAP-251 (R20261212-111543): a 1-hour range read "6 buckets of 10 s": the small
    second hour file came in first and ran every waiter, hour 0 not loaded yet."""
    from controller.report_page import SCRIPT

    assert "var loaded={},waiting={};" in SCRIPT
    assert "var w=waiting[h]||[];delete waiting[h];" in SCRIPT
    assert "waiting.splice(0)" not in SCRIPT
    assert "if(waiting[h]){waiting[h].push(then);return;}" in SCRIPT  # one request an hour


def test_a_piece_after_the_end_that_was_never_judged_is_not_a_box(tmp_path: Path) -> None:
    """2026-10-09 user: the list ended with a grey box "no reason recorded": a 1 s
    summary after the planned end, never judged."""
    import json as _json

    from controller.report_page import page_data

    rows = [{"device": "rx", "ch": 1, "index": i, "start_elapsed_s": i * 300,
             "duration_s": 300 if i < 2 else 1, "loss": {"lost": 0}, "jitter": {}}
            for i in range(3)]  # fmt: skip
    (tmp_path / "summaries.jsonl").write_text(
        "".join(_json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )
    r = {"devices": [{"device": "rx", "ch": 1, "cells": [
        {"index": 0, "color": "green", "reasons": []},
        {"index": 1, "color": "yellow", "reasons": ["delay variation"]}]}]}  # fmt: skip
    (dev,) = page_data(tmp_path, r)["devices"]
    assert [c["color"] for c in dev["cells"]] == ["green", "yellow"]


def test_loss_bursts_join_a_blackout_with_the_second_that_counts_it() -> None:
    """GAP-147 (the reference board's loss bursts), the 2026-10-09 wireless run: 47 s with
    no packet, a good second, then the second carrying 45,517 lost is one burst; the
    heaviest bursts are tested for a period."""
    from controller.report_page import burst_view

    one = burst_view([[107.0, 48, 45517, 47]])
    assert (one["count"], one["lost"], one["period"]["tested"]) == (1, 45517, 0)
    steady = burst_view([[float(t), 1, 5, 0] for t in (100, 3743, 7386, 11030, 14673)])
    assert steady["period"]["fit"] == steady["period"]["tested"] == 3  # the heaviest 4: 3 gaps
    assert steady["period"]["seconds"] == 3643.0 and steady["gaps"]["median"] == 3643.0


def test_the_report_clock_starts_at_run_time_zero(tmp_path: Path) -> None:
    """2026-10-09: report times were 13 s late (run time added to the RUNNING moment)."""
    from controller.report_page import run_clock_zero

    (tmp_path / "events.log").write_text(
        '{"ts_utc": "2026-10-09T07:47:51.844Z", "run_s": 0.344, "text": "x"}\n',
        encoding="utf-8",
    )
    assert run_clock_zero(tmp_path) == "2026-10-09T07:47:51.500Z"
    assert run_clock_zero(tmp_path / "none") is None


def test_a_burst_carries_what_this_pc_counted(tmp_path: Path) -> None:
    """GAP-149: card drops/errors, UDP buffer and stream frames summed over a burst;
    a receiver with records and no trouble has 0 bursts, not "not here"."""
    import json as _json

    from controller.report_page import page_data

    raw = tmp_path / "raw" / "rx"
    raw.mkdir(parents=True)
    lines = [{"type": "s", "e": e, "ch": 1, "rx": 950, "lost": 0, "nd": 0, "ne": 0, "ub": 0,
              "fm": 0, "fu": 950} for e in range(10)]  # fmt: skip
    lines[4] = {**lines[4], "rx": 0, "fu": 0}
    lines[5] = {**lines[5], "lost": 9, "nd": 2}
    (raw / "R1_h000.jsonl").write_text("".join(_json.dumps(x) + "\n" for x in lines), "utf-8")
    (other := tmp_path / "raw" / "quiet").mkdir()
    (other / "R1_h000.jsonl").write_text(_json.dumps({"type": "s", "e": 0, "ch": 1, "rx": 9,
                                                       "lost": 0}) + "\n", "utf-8")  # fmt: skip
    bursts = page_data(tmp_path, {"devices": []})["bursts"]
    (b,) = bursts["rx|1"]["list"]
    assert b[1:4] == [2, 9, 1] and b[4] == {"nd": 2, "ne": 0, "ub": 0, "fm": 0, "fu": 950}
    assert bursts["quiet|1"]["count"] == 0


def test_the_second_the_sender_stopped_in_is_no_burst(tmp_path: Path) -> None:
    """2026-12-12 (R20261212-104150): "5 burst(s), 4 packet(s) lost in them", the fifth the
    stop's last second with no packets (lost 0), "lost before it (air, router or sender)"."""
    import json as _json

    from controller.report_page import page_data

    raw = tmp_path / "raw" / "rx"
    raw.mkdir(parents=True)
    lines = [{"type": "s", "e": e, "ch": 1, "rx": 950, "lost": 0} for e in range(20)]
    lines[5] = {**lines[5], "lost": 1}
    lines[19] = {**lines[19], "rx": 0}
    (raw / "R1_h000.jsonl").write_text("".join(_json.dumps(x) + "\n" for x in lines), "utf-8")
    (tmp_path / "timeline.json").write_text('{"rx|1": 10.0}', "utf-8")
    stop = {"code": "ZL-INFO", "level": "info", "text": "run: RUNNING -> STOPPING", "run_s": 28.5}
    (tmp_path / "events.log").write_text(_json.dumps(stop) + "\n", "utf-8")
    b = page_data(tmp_path, {"devices": []})["bursts"]["rx|1"]
    assert b["count"] == 1 and b["lost"] == 1
    (tmp_path / "events.log").write_text("", "utf-8")  # no stop known: it counts as before
    assert page_data(tmp_path, {"devices": []})["bursts"]["rx|1"]["count"] == 2


def test_the_report_says_how_the_stream_got_through_the_router() -> None:
    """2026-11-27 R20261127-011120 went primed (no multicast through the router); the
    report never said so. Its saved summary (no ``path_note`` yet) and a new one."""
    from controller.report import render_html, render_pdf, router_line

    old = {"dut": {"mode_detected": "NAT", "wan_ip": "100.64.0.100", "wan_ip_way": "dhcp",
                   "multicast_path": "primed"}}  # fmt: skip
    assert router_line(old) == ("Router: NAT mode · WAN 100.64.0.100 (dhcp) · primed unicast: "
                                "no multicast came through the router")  # fmt: skip
    new = {"dut": {**old["dut"], "path_note": "primed unicast (S-18 On): no IGMP proxy"}}
    assert str(router_line(new)).endswith("· primed unicast (S-18 On): no IGMP proxy")
    assert router_line({"dut": {}}) is None and router_line({}) is None
    r = {"run_id": "R1", "verdict": "PASS", "devices": [], **old}
    assert "Router: NAT mode" in render_html(r, {})
    assert render_pdf(r).startswith(b"%PDF")


def test_the_report_has_each_receivers_playback() -> None:
    """GAP-305 (09 RCV-020, TAB-016): "not playing" was on the screen during the test and
    nowhere in its report."""
    from controller.report import render_html, render_pdf

    dev: dict[str, Any] = {"ch": 1, "colors": {"green": 1}, "cells": [], "loss_total": 0,
                           "jitter_max_ms": 1.0, "playback": "on"}  # fmt: skip
    r = {"run_id": "R1", "verdict": "PASS", "devices": [
        {**dev, "device": "rx", "playback_note": "not playing 0:05:06"},
        {**dev, "device": "tab", "playback_note": ""},
        {**dev, "device": "off", "playback": "off", "playback_note": None},
        {**dev, "device": "old"}]}  # fmt: skip
    page = render_html(r, {})
    assert "<th>Playback</th>" in page and "<td>not playing 0:05:06</td>" in page
    assert "<td>OK</td>" in page and "<td>NOT RUN (playback off)</td>" in page
    # an earlier build's result, or a module without a player: no column of guesses
    assert "<th>Playback</th>" not in render_html({**r, "devices": [{**dev, "device": "old"}]}, {})
    assert render_pdf(r).startswith(b"%PDF")


def test_a_report_names_the_test_as_the_screens_do() -> None:
    """2026-11-27: "tablet test" / "tablet UHD" in the report, the web list and the run
    line, where the screen's Test type and the Reports window said "IPTV test"."""
    from controller.report import test_label
    from controller.web import _test_label

    assert test_label({"test_type": "tablet"}) == "IPTV test" == _test_label("pc")
    assert test_label({"test_type": "all"}) == "Throughput · All"
    assert test_label({"test_type": "odd"}) == "odd test" and _test_label(None) == ""


def test_earlier_runs_for_r11(tmp_path: Path) -> None:
    """R-11's list: finished runs before this one in the last week, newest first, with
    which receivers were wireless (tablets and Wireless PCs) and what they lost."""
    import json as _json

    from controller.run import earlier_runs

    def run(name: str, lost: int, wireless_pcs: list[str] | None = None) -> None:
        d = tmp_path / name
        d.mkdir()
        plan = {"devices": {"receivers": [{"device": "pc"}, {"device": "tab", "serial": "X1"}]},
                **({"wireless_pcs": wireless_pcs} if wireless_pcs else {})}  # fmt: skip
        summary = {"quality": "UHD", "actual_s": 1800, "dut": {"multicast_path": "primed"},
                   "devices": [{"device": "pc", "loss_total": 9},
                               {"device": "tab", "loss_total": lost}]}  # fmt: skip
        (d / "plan.json").write_text(_json.dumps(plan), encoding="utf-8")
        (d / "summary.json").write_text(_json.dumps(summary), encoding="utf-8")

    run("R20261120-100000", 0)  # more than a week before: left out
    run("R20261127-100000", 2, ["pc"])
    run("R20261127-200000", 0)
    run("R20261128-090000", 0)  # after this run: left out
    (tmp_path / "R20261127-210000").mkdir()  # no summary yet: left out
    got = earlier_runs(tmp_path, "R20261128-080000")
    assert [r["run_id"] for r in got] == ["R20261127-200000", "R20261127-100000"]
    assert got[0] == {"run_id": "R20261127-200000", "quality": "UHD", "multicast_path": "primed",
                      "measured_s": 1800.0, "wireless": ["tab"], "lost": 0}  # fmt: skip
    assert got[1]["wireless"] == ["pc", "tab"] and got[1]["lost"] == 11  # the Wireless PC's too
    assert earlier_runs(tmp_path, None) == [] and earlier_runs(tmp_path, "nonsense") == []


def test_the_page_links_only_the_evidence_files_that_came(tmp_path: Path) -> None:
    """2026-12-11 review: a packet clip the records fetch did not bring was still linked
    (pictures and videos were checked); the page sent a person to a missing file."""
    import json

    from controller.report_page import evidence_list

    raw = tmp_path / "raw" / "rx"
    raw.mkdir(parents=True)
    (raw / "R_ev_e00010_ch2.json").write_text(json.dumps(
        {"e": 10, "ch": 2, "pcap": "a.pcap", "picture": "a.png"}), encoding="utf-8")  # fmt: skip
    (raw / "R_ev_e00020_ch2.json").write_text(json.dumps({"e": 20, "ch": 2, "pcap": "b.pcap"}),
                                              encoding="utf-8")  # fmt: skip
    (raw / "b.pcap").write_bytes(b"x")
    got = evidence_list(tmp_path, {"rx|2": 30.0})
    assert [(x["t"], x["pcap"], x["picture"]) for x in got] == [
        (40.0, None, None), (50.0, "raw/rx/b.pcap", None)]  # fmt: skip


def test_an_evidence_second_that_began_a_long_burst_says_the_burst() -> None:
    """GAP-260 (R20261212-151231): a tablet's 12 s stall read "lost 1" in Evidence."""
    from controller.report_page import SCRIPT

    assert "function inBurst(x)" in SCRIPT and "s burst from here: " in SCRIPT
    assert "r[1]>1&&x.t>=r[0]-1.5&&x.t<r[0]+r[1]+0.5" in SCRIPT  # longer than a second
