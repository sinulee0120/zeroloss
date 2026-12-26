"""20 GAP-322: the router asks for a receiver again and again and gets no answer.

2026-12-26 R20261226-163211: 16 questions for tablet-1, one a second, none of them heard by
tablet-1; its stream was gone for 13 s. No test here opens a real card."""

from __future__ import annotations

import socket
import struct
import threading
import time

import pytest

from core.blocks.ask_watch import Asked, AskWatch, question

ROUTER, TAB, PC, NOBODY = "172.30.1.254", "172.30.1.10", "172.30.1.11", "0.0.0.0"


def arp(wanted: str, asks: str = ROUTER, op: int = 1) -> bytes:
    body = struct.pack("!HHBBH6s4s6s4s", 1, 0x0800, 6, 4, op, b"\2" * 6, socket.inet_aton(asks),
                       b"\0" * 6, socket.inet_aton(wanted))  # fmt: skip
    return b"\xff" * 6 + b"\2" * 6 + struct.pack("!H", 0x0806) + body


class Cable:
    """A card whose frames come at the times given; the clock of the watch is its own."""

    def __init__(self, *frames: tuple[float, bytes | OSError | None]) -> None:
        self.frames, self.now, self.closed = list(frames), 0.0, False
        self.empty = threading.Event()

    def read(self, timeout_s: float) -> bytes | None:
        if not self.frames:
            self.empty.set()
            time.sleep(0.005)
            return None
        self.now, frame = self.frames.pop(0)
        if isinstance(frame, OSError):
            raise frame
        return frame

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def this_watch_is_tested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZEROLOSS_KEEP_PC_SETTINGS", raising=False)
    monkeypatch.setattr("core.blocks.ask_watch.READ_S", 0.01)


def heard(cable: Cable, **receivers: str) -> list[Asked]:
    told: list[Asked] = []
    w = AskWatch(told.append, lambda nic: cable, "linux", lambda: cable.now)
    gate = cable.frames
    cable.frames = []  # nothing comes before every receiver is known
    for name, address in receivers.items():
        assert w.listen("lan", ROUTER, address, name) is None
    cable.empty.wait(2.0)
    cable.empty.clear()
    cable.frames = gate
    assert cable.empty.wait(5.0)
    w.close(5.0)
    assert cable.closed
    return told


def test_a_receiver_that_does_not_answer_is_told_at_once_and_when_it_is_over() -> None:
    asks = [(100.0 + i, arp(TAB)) for i in range(16)]
    assert heard(Cable(*asks, (118.0, None)), tab=TAB) == [
        Asked("tab", TAB, 3, 100.0, 102.0, False),
        Asked("tab", TAB, 16, 100.0, 115.0, True),
    ]


def test_a_receiver_that_answers_is_asked_once_now_and_then() -> None:
    asks = [(t, arp(TAB)) for t in (10.0, 40.0, 41.0, 70.0, 100.0, 101.0, 104.0)]
    assert heard(Cable(*asks, (120.0, None)), tab=TAB) == []


def test_two_receivers_at_the_same_time_are_two_rows() -> None:
    both = [(50.0 + i / 2, arp(PC if i % 2 else TAB)) for i in range(8)]
    told = heard(Cable(*both, (60.0, None)), tab=TAB, pc=PC)
    assert [(a.name, a.times, a.over) for a in told] == [
        ("tab", 3, False), ("pc", 3, False), ("tab", 4, True), ("pc", 4, True)]  # fmt: skip


def test_only_the_routers_questions_for_our_receivers_count() -> None:
    other = "172.30.1.77"
    lines = [arp(other), arp(TAB, asks=other), arp(TAB, op=2), arp(TAB, asks=NOBODY),
             arp(ROUTER), b"short", arp(TAB)[:12] + b"\x08\x00" + arp(TAB)[14:]]  # fmt: skip
    many = [(i / 10, frame) for i, frame in enumerate(lines * 5)]
    assert heard(Cable(*many, (30.0, None)), tab=TAB) == []
    assert question(arp(TAB)) == (ROUTER, TAB) and question(arp(ROUTER)) is None


def test_a_row_the_end_of_the_test_cuts_is_told_and_the_next_test_hears_again() -> None:
    first, second = (Cable(*[(i * 1.0, arp(TAB)) for i in range(5)]) for _ in range(2))
    told: list[Asked] = []
    cards = [first, second]
    w = AskWatch(told.append, lambda nic: cards.pop(0), "linux", lambda: 7.0)
    for cable in (first, second):
        assert w.listen("lan", ROUTER, TAB, "tab") is None
        assert cable.empty.wait(5.0)
        w.close(5.0)
        assert cable.closed
        assert [(a.times, a.over) for a in told] == [(3, False), (5, True)]
        told.clear()


def test_a_cable_pulled_and_plugged_again_does_not_end_the_listening() -> None:
    down = OSError(100, "Network is down")
    asks = [(20.0 + i, arp(TAB)) for i in range(4)]
    told = heard(Cable((1.0, down), (2.0, down), *asks, (30.0, None)), tab=TAB)
    assert [(a.times, a.over) for a in told] == [(3, False), (4, True)]


def test_where_it_cannot_listen_it_says_why_and_a_test_run_opens_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(nic: str) -> Cable:
        raise PermissionError(1, "Operation not permitted")

    told: list[Asked] = []
    why = AskWatch(told.append, refuse, "linux").listen("lan", ROUTER, TAB, "tab")
    assert why is not None and "cannot listen on lan" in why and "not permitted" in why
    assert AskWatch(told.append, refuse, "win32").listen("lan", ROUTER, TAB, "tab") is None
    monkeypatch.setenv("ZEROLOSS_KEEP_PC_SETTINGS", "1")
    assert AskWatch(told.append, refuse, "linux").listen("lan", ROUTER, TAB, "tab") is None
    assert told == []
