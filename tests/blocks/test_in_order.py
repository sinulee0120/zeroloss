"""In-order hand-on after the reorder window (core/blocks/in_order.py, 20 GAP-233)."""

from __future__ import annotations

from core.blocks.in_order import InOrder

MS = 1_000_000


def test_a_swapped_pair_comes_out_in_order() -> None:
    o: InOrder[str] = InOrder(1000)
    assert o.push(10, "a", 0) == ["a"]
    assert o.push(12, "c", 1 * MS) == []  # 11 is missing: held
    assert o.push(11, "b", 2 * MS) == ["b", "c"]
    assert o.held == 0


def test_a_gap_is_given_up_after_the_window() -> None:
    o: InOrder[str] = InOrder(1000)
    o.push(1, "a", 0)
    assert o.push(3, "c", 10 * MS) == []
    assert o.push(4, "d", 20 * MS) == []
    assert o.release(1009 * MS) == []  # the window counts from the first held one
    assert o.release(1010 * MS) == ["c", "d"]
    assert o.push(2, "b", 1100 * MS) == []  # given up: never handed on late
    assert o.push(5, "e", 1200 * MS) == ["e"]


def test_two_gaps_each_wait_from_their_own_first_packet() -> None:
    o: InOrder[int] = InOrder(1000)
    o.push(1, 1, 0)
    o.push(3, 3, 100 * MS)
    o.push(4, 4, 200 * MS)
    o.push(6, 6, 600 * MS)
    assert o.release(1100 * MS) == [3, 4]  # 2 given up; 5's gap opened at 600 ms
    assert o.release(1599 * MS) == []
    assert o.push(5, 5, 1500 * MS) == [5, 6]


def test_a_copy_and_flush() -> None:
    o: InOrder[str] = InOrder(1000)
    o.push(7, "a", 0)
    o.push(9, "c", 1)
    assert o.push(9, "c2", 2) == []  # a copy of a held one is not kept twice
    assert o.flush() == ["c"]
    assert o.push(100, "x", 3) == ["x"]  # a new sequence starts at its first packet
