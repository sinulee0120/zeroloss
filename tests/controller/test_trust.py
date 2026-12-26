"""F25: measurement trust above the verdict (03 F25 완료 기준)."""

from __future__ import annotations

import random
from typing import Any

from controller.trust import CODE_CHECKS, line, measurement_trust


def cells(drops: int = 0, stamps: str = "kernel") -> dict[str, list[dict[str, Any]]]:
    return {"rx": [{"loss": {"host_drop_loss": drops}, "measure_method": {"timestamps": stamps}}]}


def problem(code: str, device: str = "rx", level: str = "warn") -> dict[str, Any]:
    return {"code": code, "level": level, "device": device}


def test_a_clean_run_is_trustworthy() -> None:
    t = measurement_trust({"problems": [], "devices": [{"device": "rx", "colors": {}}]}, cells())
    assert t["level"] == "ok" and all(c["ok"] for c in t["checks"])
    assert line(t) == "Measurement: ✔ Trustworthy"


def test_own_drops_and_a_silent_player_are_not_trustworthy() -> None:
    """F25 1-2: drops on the receiver itself (purple stays the verdict's), a player that
    does not play."""
    t = measurement_trust({"problems": [problem("ZL-RCV-020", "tab")]}, cells(drops=12))
    assert t["level"] == "bad"
    text = line(t) or ""
    assert text.startswith("Measurement: ✖ Not trustworthy")
    assert (
        "Receivers dropped packets themselves (rx)" in text and "Player not playing (tab)" in text
    )


def test_only_noted_problems_do_not_count_and_warnings_say_how_many() -> None:
    noted = {"problems": [problem("ZL-NET-015", level="info")]}  # a card not in the test
    assert measurement_trust(noted, cells())["level"] == "ok"
    t = measurement_trust({"problems": [problem("ZL-NET-016")],
                           "devices": [{"device": "tab", "colors": {"grey": 2}}]},
                          cells(stamps="user"))  # fmt: skip
    assert t["level"] == "warn" and line(t) == (
        "Measurement: ⚠ Check 3 items (Wi-Fi changed channel or access point (rx); "
        "Receive times from the user clock (rx); Cells with no data (tab))"
    )


def test_a_dropped_wifi_is_a_check_and_a_dropped_cable_is_not_trustworthy() -> None:
    """GAP-314: 05 5.3 (user 2026-09-26) keeps a wireless receiver's drop under the normal
    rules because the router's access point may have let it go, yet this line said "not
    trustworthy, red results may come from the tool or receivers" of the same run."""
    wifi = {**problem("ZL-NET-015", "tab", "error"), "wifi": True}
    t = measurement_trust({"problems": [wifi]}, cells())
    assert t["level"] == "warn"
    assert line(t) == "Measurement: ⚠ Check 1 item (A receiver's Wi-Fi dropped (tab))"
    cable = {**problem("ZL-NET-015", "rx", "error"), "wifi": False}
    t = measurement_trust({"problems": [cable, wifi]}, cells())
    assert t["level"] == "bad" and "(A test link dropped (rx))" in (line(t) or "")


def test_low_memory_and_a_capture_tool_are_checks_with_the_times_it_ran() -> None:
    """GAP-318: 05 4.7 "External capture tool was running on RECV-01 from … to …" under the
    verdict, from the run's own events; the verdict itself is not touched."""

    def ev(code: str, device: str, at: float, **data: Any) -> dict[str, Any]:
        return {"code": code, "level": "warn", "device": device, "run_s": at, "data": data}

    rows = [problem("ZL-RCV-013", "rx"), problem("ZL-RCV-013", "tx"), problem("ZL-SYS-001", "rx")]
    events = [
        ev("ZL-RCV-013", "rx", 65.0, programs=["wireshark"]),
        ev("ZL-RCV-013", "rx", 125.0, programs=["dumpcap", "wireshark"]),  # one more of them
        ev("ZL-INFO", "rx", 725.0, clears=["ZL-RCV-013"]),
        ev("ZL-RCV-013", "tx", 3700.0, programs=["tcpdump"]),
        ev("ZL-INFO", "tx", 3800.0, clears=["ZL-SYS-003"]),  # another problem's end
    ]
    t = measurement_trust({"problems": rows}, cells(), events=events)
    assert t["level"] == "warn"
    (tool,) = [c for c in t["checks"] if c["id"] == "capture_tool"]
    assert tool["text"] == (
        "External capture tool was running on rx from 1m 05s to 12m 05s (dumpcap, wireshark), "
        "on tx from 1h 01m to the end (tcpdump)"
    )
    (mem,) = [c for c in t["checks"] if c["id"] == "memory"]
    assert mem["level"] == "warn" and mem["text"] == "A PC was low on memory (rx)"
    live = measurement_trust({"problems": rows}, cells())  # the top bar has no events
    assert "External capture tool was running (rx, tx)" in (line(live) or "")
    assert measurement_trust({"problems": []}, cells(), events=[])["level"] == "ok"


def test_500_random_combinations_follow_the_rule_table() -> None:
    """F25 4: the level is the table's for any combination."""
    rnd = random.Random(25)
    for _ in range(500):
        codes = [c for _, _, cs, _, _ in CODE_CHECKS for c in cs if rnd.random() < 0.15]
        drops = rnd.choice([0, 0, 0, 5])
        grey = rnd.choice([0, 0, 0, 1])
        user = rnd.random() < 0.1
        t = measurement_trust(
            {"problems": [problem(c) for c in codes],
             "devices": [{"device": "rx", "colors": {"grey": grey}}]},
            cells(drops, "user" if user else "kernel"),
        )  # fmt: skip
        bad = drops > 0 or any(
            c in cs for _, lv, cs, _, _ in CODE_CHECKS if lv == "bad" for c in codes)  # fmt: skip
        warn = grey > 0 or user or any(
            c in cs for _, lv, cs, _, _ in CODE_CHECKS if lv == "warn" for c in codes)  # fmt: skip
        assert t["level"] == ("bad" if bad else "warn" if warn else "ok"), (codes, drops, grey)


def test_tablets_time_in_the_app_and_a_moment_behind_is_only_a_check() -> None:
    """2026-11-28 on the real runs: an Android app has no kernel receive times (every tablet
    run warned), and one slow second cleared at once made a 3-hour run "not trustworthy"."""
    tab = {"tab": [{"measure_method": {"timestamps": "app"}}]}
    t = measurement_trust({"problems": []}, tab, tablets={"tab"})
    assert t["level"] == "ok" and "tablets: the app's clock" in next(
        c["text"] for c in t["checks"] if c["id"] == "clock"
    )
    late = measurement_trust({"problems": [problem("ZL-SND-025", "tx")]}, cells())
    assert late["level"] == "warn" and "Sending fell behind for a moment (tx)" in (line(late) or "")
    stopped = measurement_trust({"problems": [problem("ZL-SND-005", "tx", "error")]}, cells())
    assert stopped["level"] == "bad"


def test_the_top_bar_mark_while_a_test_runs() -> None:
    """F25 "시험 중 화면: 상단 막대에 같은 표시(작게)" (2026-11-28)."""
    from controller.ui.store import Status
    from controller.ui.view import trust_mark

    idle = Status(True, run={"state": "IDLE"})
    assert trust_mark(idle) is None
    running = Status(True, run={"state": "RUNNING"}, problems={"problems": []})
    assert trust_mark(running)[:2] == ("✔ OK", "green")  # type: ignore[index]
    late = Status(True, run={"state": "RUNNING"},
                  problems={"problems": [problem("ZL-SND-025", "tx")]})  # fmt: skip
    mark = trust_mark(late)
    assert mark is not None and mark[:2] == ("⚠ 1", "amber") and "fell behind" in mark[2]
    dead = Status(True, run={"state": "RUNNING"},
                  problems={"problems": [problem("ZL-RCV-020", "rx", "error")]})  # fmt: skip
    assert trust_mark(dead)[:2] == ("✖ Not OK", "red")  # type: ignore[index]


def test_a_recovered_run_still_says_whether_to_trust_it() -> None:
    """2026-12-03 (R20261203-201954, the Controller killed mid-test): the recovery report had
    no F25 line; its problem board was gone with the crashed service, so the run's own
    events.log gives the problems."""
    from controller.run import _problems_of

    events = [{"code": "ZL-SYS-003", "level": "warn", "device": "t460-rx"},
              {"code": "ZL-SYS-003", "level": "warn", "device": "t460-rx"},
              {"code": "ZL-INFO", "level": "info", "device": "t460-rx"}]  # fmt: skip
    rows = _problems_of(events)
    assert rows == [
        {"code": "ZL-SYS-003", "level": "warn", "device": "t460-rx", "wifi": False}]  # fmt: skip
    t = measurement_trust({"problems": rows}, cells())
    assert t["level"] == "bad" and "A PC's CPU was busy (t460-rx)" in (line(t) or "")


def test_a_recovered_run_tells_a_wifi_drop_from_a_cable() -> None:
    """GAP-314: the same split from the run's own events.log."""
    from controller.run import _problems_of

    on = {"nic": "x", "wifi": {"channel": 36, "band": "5GHz"}}
    events = [{"code": "ZL-NET-015", "level": "error", "device": "tab", "data": {"before": on}},
              {"code": "ZL-NET-015", "level": "warn", "device": "tab", "data": {}}]  # fmt: skip
    rows = _problems_of(events)
    assert rows == [{"code": "ZL-NET-015", "level": "error", "device": "tab", "wifi": True}]
    assert measurement_trust({"problems": rows}, cells())["level"] == "warn"


def test_a_stream_by_the_pcs_other_card_is_a_check_and_said_only_when_it_can_be_told() -> None:
    """GAP-321: the T460's run of 2026-12-26 said "trustworthy" while its Wi-Fi stream came in
    by its cable for 35 s."""

    def by(*seconds: int | None) -> dict[str, list[dict[str, Any]]]:
        return {"rx": [{**cells()["rx"][0], "receiver": {"other_card_s": n}} for n in seconds]}

    texts = [c["text"] for c in measurement_trust({"problems": []}, by(None, None))["checks"]]
    assert not [t for t in texts if "under test" in t or "another network card" in t]
    good = measurement_trust({"problems": []}, by(0, 0))
    assert good["level"] == "ok" and "The stream came in by the card under test" in [
        c["text"] for c in good["checks"]]  # fmt: skip
    t = measurement_trust({"problems": []}, by(0, 35))
    assert t["level"] == "warn" and line(t) == (
        "Measurement: ⚠ Check 1 item (The stream came in by another network card of the PC (rx))"
    )
