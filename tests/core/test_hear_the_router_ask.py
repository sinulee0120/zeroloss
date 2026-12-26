"""20 GAP-322: which of its cards a node listens on for the router's unanswered questions,
and what it says. No test here opens a real card."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from core import node as node_module
from core.blocks.ask_watch import Asked
from core.node import Node

ROUTER = "172.30.1.254"


class Watch:
    def __init__(self, why: str | None = None) -> None:
        self.why = why
        self.heard: list[tuple[str, str, str, str]] = []

    def listen(self, *who: str) -> str | None:
        self.heard.append(who)  # type: ignore[arg-type]
        return self.why


def pc(why: str | None = None, **cards: tuple[str | None, bool]) -> tuple[Any, list[Any]]:
    said: list[Any] = []
    return SimpleNamespace(
        links=[SimpleNamespace(nic=n, ip=ip, wireless=w) for n, (ip, w) in cards.items()],
        ask_watch=Watch(why), bus=SimpleNamespace(publish=said.append),
    ), said  # fmt: skip


@pytest.fixture(autouse=True)
def this_pc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(node_module, "_prefix_of", lambda ip: 24)
    gateways = {"lan": ROUTER, "wifi": ROUTER, "home": "192.168.0.1"}
    monkeypatch.setattr(node_module, "gateway_of", gateways.get)


def test_it_listens_on_the_cable_in_the_routers_lan() -> None:
    n, said = pc(wifi=("172.30.1.11", True), home=("192.168.0.13", False),
                 off=(None, False), lan=("172.30.1.60", False))  # fmt: skip
    Node.hear_the_router_ask(n, "172.30.1.10", "tablet-1")  # by USB on this PC
    Node.hear_the_router_ask(n, "172.30.1.11", "t460-rx")  # this PC's own Wi-Fi card
    assert n.ask_watch.heard == [("lan", ROUTER, "172.30.1.10", "tablet-1"),
                                 ("lan", ROUTER, "172.30.1.11", "t460-rx")]  # fmt: skip
    assert said == []


def test_without_a_cable_there_or_an_address_or_a_router_it_does_nothing() -> None:
    n, said = pc(wifi=("172.30.1.11", True), home=("192.168.0.13", False))
    Node.hear_the_router_ask(n, "172.30.1.10", "tablet-1")
    n2, _ = pc(lan=("172.30.1.60", False), bare=("10.5.5.1", False))
    Node.hear_the_router_ask(n2, None, "tablet-1")  # the tablet has no address
    Node.hear_the_router_ask(n2, "10.5.5.9", "tablet-1")  # a cable to no router
    assert n.ask_watch.heard == [] and n2.ask_watch.heard == [] and said == []


def test_a_card_that_cannot_be_heard_is_noted_only() -> None:
    n, said = pc("cannot listen on lan: no", lan=("172.30.1.60", False))
    Node.hear_the_router_ask(n, "172.30.1.10", "tablet-1")
    assert [(e.code, e.level) for e in said] == [("ZL-INFO", "info")]
    assert "tablet-1" in said[0].text and "cannot listen on lan" in said[0].text


def test_a_row_of_questions_is_a_problem_of_that_receiver_until_it_is_over() -> None:
    n, said = pc()
    now = time.monotonic()
    Node._asked_in_vain(n, Asked("tablet-1", "172.30.1.10", 3, now - 2.0, now, False))
    Node._asked_in_vain(n, Asked("tablet-1", "172.30.1.10", 16, now - 18.0, now - 3.0, True))
    begin, end = said
    assert (begin.code, begin.level) == ("ZL-NET-027", "warn")
    assert "tablet-1: the router asks for its address again and again" in begin.text
    assert (end.code, end.level, end.data["clears"]) == ("ZL-INFO", "info", ["ZL-NET-027"])
    assert "16 times in 15 s" in end.text
    for e, times, first, last in ((begin, 3, 2.0, 0.0), (end, 16, 18.0, 3.0)):
        assert (e.data["device"], e.data["address"]) == ("tablet-1", "172.30.1.10")
        assert (e.data["asked"], e.data["first_ago_s"], e.data["last_ago_s"]) == (
            times, first, last)  # fmt: skip


def test_the_end_of_a_test_ends_the_listening_first() -> None:
    done: list[str] = []

    def routes() -> list[str]:
        done.append("route")
        return []

    n = SimpleNamespace(
        ask_watch=SimpleNamespace(close=lambda: done.append("listening")),
        wan_reach=SimpleNamespace(release=routes),
        _cards_back=lambda: done.append("cards"),
    )
    Node._release_reach(n)  # type: ignore[arg-type]
    assert done == ["listening", "route", "cards"]
