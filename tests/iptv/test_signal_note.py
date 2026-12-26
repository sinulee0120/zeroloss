"""R-33 (GAP-324, 2026-12-26 user): the report may say that the receivers' trouble gathered in
the time their Wi-Fi signals kept jumping. A fact, not a cause: it has a place of its own, is
said only when it stands out in that very test, and clears nobody."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import pytest

from modules.iptv.analysis import NOT_FETCHED, analyze

HOUR = 3600
SHAKEN = range(600, 780)  # every 10 s the signal goes 4 dB up or down
TROUBLE = (620, 650, 690, 720, 760)


def receiver(
    jumps: range = range(0), late: Iterable[int] = (), **over: Any
) -> list[dict[str, Any]]:
    """A wireless receiver's seconds: -36 dBm and steady but in ``jumps``; in ``late`` its
    packets came 300 ms late."""
    at = set(late)
    return [{"type": "s", "e": e, "rx": 3300, "lost": 0, "dlo": -7.0,
             "dhi": 293.0 if e in at else -2.0,
             "rssi": -32 if e in jumps and e // 10 % 2 else -36, **over}
            for e in range(HOUR)]  # fmt: skip


def run(
    seconds: dict[str, list[dict[str, Any]]], events: list[dict[str, Any]] | None = None
) -> Any:
    offsets = dict.fromkeys(seconds, 20.0)
    return analyze(
        {"summaries": {}, "events": events or [], "offsets": offsets, "seconds": seconds}
    )


def test_trouble_that_gathers_while_the_signals_jump_is_told_as_a_fact() -> None:
    r = run({"pc|1": receiver(SHAKEN, TROUBLE), "tab1|2": receiver(SHAKEN), "tab2|3": receiver()})
    (note,) = r["notes"]
    assert note["rule"] == "R-33" and note["devices"] == ["pc", "tab1"]  # tab2's was steady
    assert 580 <= note["at_s"] <= 600  # the first minute in which both had jumped 3 times
    assert "pc 5 of its 5" in note["text"] and "4 of the 60 minutes" in note["text"]
    assert "not a cause" in note["text"] and "does not clear the router" in note["text"]
    assert "R-33" not in {f["rule"] for f in r["findings"]}  # never among the causes


@pytest.mark.parametrize(
    ("why", "pc", "tab"),
    [
        ("as much trouble at other times", receiver(SHAKEN, (300, 650, 700, 1500, 2100, 2700)),
         receiver(SHAKEN)),
        ("one receiver's signal alone: that one may have been moved", receiver(SHAKEN, TROUBLE),
         receiver()),
        ("the signals jumped for most of the test", receiver(range(300, 3000), TROUBLE),
         receiver(range(300, 3000))),
        ("5 seconds in a row are one trouble, not five", receiver(SHAKEN, range(680, 685)),
         receiver(SHAKEN)),
        ("nothing was wrong", receiver(SHAKEN), receiver(SHAKEN)),
    ],
)  # fmt: skip
def test_it_says_nothing_when(why: str, pc: Any, tab: Any) -> None:
    assert run({"pc|1": pc, "tab|2": tab})["notes"] == [], why


def test_one_moment_that_hit_every_receiver_is_one_trouble() -> None:
    """Two moments in two receivers are two troubles, not four: too few to say they gathered."""
    short = range(600, 660)  # 2 to 3 minutes of the hour
    twice = {k: receiver(short, (620, 680)) for k in ("pc|1", "tab|2")}
    assert run(twice)["notes"] == []
    four = {k: receiver(short, (590, 620, 650, 680)) for k in ("pc|1", "tab|2")}
    (note,) = run(four)["notes"]
    assert "pc 4 of its 4, tab 4 of its 4" in note["text"]


def test_trouble_with_a_cause_of_its_own_is_not_counted() -> None:
    """A stall is the router's (R-27), the sender's trouble R-09's, another card's R-32's, the
    receiver's own drops its own; and what comes after the stop is no trouble at all."""
    tab = receiver(SHAKEN)
    own = {"another card": {"oc": 900}, "its own drops": {"hd": 3}, "its own scan": {"wsc": 1}}
    for why, keys in own.items():
        pc = [{**x, **keys} if x["e"] in TROUBLE else x for x in receiver(SHAKEN, TROUBLE)]
        assert run({"pc|1": pc, "tab|2": tab})["notes"] == [], why
    stalled = receiver(SHAKEN, [t + 3 for t in TROUBLE])
    for t in TROUBLE:
        stalled[t] = {**stalled[t], "rx": 0}  # its loss and its late packets come right after
    assert run({"pc|1": stalled, "tab|2": tab})["notes"] == []
    pc = receiver(SHAKEN, TROUBLE)
    sent_late = [
        {"code": "ZL-SND-016", "device": "tx", "run_s": 20.0 + t, "data": {}} for t in TROUBLE
    ]
    assert run({"pc|1": pc, "tab|2": tab}, sent_late)["notes"] == []
    stop = {"code": "ZL-INFO", "device": "pc", "run_s": 630.0, "text": "run: RUNNING -> STOPPING"}
    assert run({"pc|1": pc, "tab|2": tab}, [stop])["notes"] == []


def test_the_fact_needs_the_records_and_the_signal_of_two_receivers() -> None:
    first = analyze({"summaries": {}, "events": [], "seconds": None, "offsets": {}})
    assert first["notes"] == []
    assert {"rule": "R-33", "why": NOT_FETCHED} in first["missing"]
    cable = [{k: v for k, v in x.items() if k != "rssi"} for x in receiver()]
    r = run({"pc|1": cable, "tab|2": receiver(SHAKEN, TROUBLE)})
    assert r["notes"] == []
    assert {"rule": "R-33", "why": "needs the Wi-Fi signal of two receivers"} in r["missing"]
