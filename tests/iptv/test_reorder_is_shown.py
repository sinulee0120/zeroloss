"""20 GAP-287 (2026-12-25 audit): packets out of order are the router's error (GAP-271), so
every place that shows a troubled second must say so, not only the closed 5-minute cell."""

from __future__ import annotations

from core.blocks.color_judge import Color
from modules.iptv.cell_rules import CellInput, judge_cell
from modules.iptv.receiver.evidence import trouble
from modules.iptv.run import LIVE_COLUMNS, _second_color, second_evidence

REO = {"e": 5, "rx": 3300, "lost": 0, "cc": 0, "p1": 0, "reo": 4, "jit": 2.0}


def test_a_picture_broken_by_the_order_is_never_blamed_on_the_player() -> None:
    said = " ".join(second_evidence({**REO, "pb": "glitch", "pdr": 3, "pdd": 3}))
    assert "receiver's player" not in said and "every packet came" not in said
    assert "4 packet(s) came out of order" in said and "router" in said
    clean = " ".join(second_evidence({**REO, "reo": 0, "pb": "glitch", "pdr": 3, "pdd": 3}))
    assert "receiver's player" in clean and "out of order" not in clean


def test_the_device_line_is_red_at_once_not_when_the_cell_closes() -> None:
    color, why = _second_color(REO, 50.0)
    assert color == "red" and "4 packets out of order" in why
    assert _second_color({**REO, "reo": 0}, 50.0) == ("green", "")


def test_the_live_page_marks_a_reordered_second_as_trouble() -> None:
    (col,) = [c for c in LIVE_COLUMNS if c["label"] == "Reordered"]
    assert col.get("bad") is True and col.get("router") and not col.get("receiver")


def test_a_reordered_second_keeps_its_evidence() -> None:
    assert trouble(REO) == ["reordered 4"]
    assert trouble({**REO, "reo": 0}) == []


def test_the_line_and_the_closed_cell_say_the_same_of_the_same_second() -> None:
    """GAP-303: packets out of order in a second whose losses the receiver made itself: the
    line was purple, and the cell of that second red."""
    second = {**REO, "lost": 3, "hd": 3}
    color, why = _second_color(second, 50.0)
    assert color == "red" and "4 packets out of order" in why
    assert _second_color({**second, "reo": 0}, 50.0)[0] == "purple"
    cell = CellInput(has_data=True, received=1_000_000, bitrate_avg_bps=35e6, lost=3,
                     host_drops=3, reordered=4)  # fmt: skip
    assert judge_cell(cell).color is Color.RED
    red, why = _second_color({**second, "hd": 2}, 50.0)
    assert red == "red" and "lost" in why  # a loss of the network is said first
