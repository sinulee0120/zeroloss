"""20 GAP-321: when a node keeps its PC's network cards to their own address, and when not."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from core import node as node_module
from core.blocks.arp_guard import AS_BEFORE, OWN_ONLY
from core.node import Node


class Guard:
    def __init__(self, answer: dict[str, str]) -> None:
        self.answer = answer
        self.asked: list[list[str]] = []

    def hold(self, cards: list[str]) -> dict[str, str]:
        self.asked.append(cards)
        return self.answer

    def release(self) -> dict[str, str]:
        return self.answer


def pc(answer: dict[str, str], **cards: str | None) -> tuple[Any, list[Any]]:
    said: list[Any] = []
    return SimpleNamespace(
        links=[SimpleNamespace(nic=nic, ip=ip) for nic, ip in cards.items()],
        arp_guard=Guard(answer), bus=SimpleNamespace(publish=said.append),
    ), said  # fmt: skip


@pytest.fixture(autouse=True)
def announced(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    got: list[tuple[str, str]] = []
    monkeypatch.setattr(node_module, "arp_announce", lambda nic, ip: got.append((nic, ip)))
    monkeypatch.setattr(node_module, "_prefix_of", lambda ip: 24)
    return got


def test_both_cards_on_the_router_and_the_router_is_told_which(
    announced: list[tuple[str, str]],
) -> None:
    n, said = pc({"lan": OWN_ONLY, "wifi": OWN_ONLY},
                 lan="172.30.1.60", wifi="172.30.1.61", home="192.168.0.9", off=None)  # fmt: skip
    Node.own_card_only(n, "172.30.1.61")
    assert n.arp_guard.asked == [["lan", "wifi"]]  # the home Wi-Fi is on another network
    assert announced == [("wifi", "172.30.1.61")]  # the card under test, not the other one
    (e,) = said
    assert (e.level, e.text) == (
        "info", "During this test lan and wifi answer for their own address only")  # fmt: skip


def test_one_card_there_or_an_address_nobody_has_is_nothing_to_do(
    announced: list[tuple[str, str]],
) -> None:
    n, said = pc({}, lan="172.30.1.60", home="192.168.0.9")
    Node.own_card_only(n, "172.30.1.60")
    Node.own_card_only(n, "10.1.1.1")
    assert n.arp_guard.asked == [] and said == [] and announced == []


def test_the_second_channel_asks_again_and_nothing_is_said_twice(
    announced: list[tuple[str, str]],
) -> None:
    n, said = pc({}, lan="172.30.1.60", wifi="172.30.1.61")  # held already: nothing new
    Node.own_card_only(n, "172.30.1.61")
    assert n.arp_guard.asked and said == [] and announced == []


def test_a_refusal_and_a_card_not_put_back_are_said() -> None:
    n, said = pc({"lan": "cannot set it: no"}, lan="172.30.1.60", wifi="172.30.1.61")
    Node.own_card_only(n, "172.30.1.61")
    assert [(e.code, e.level) for e in said] == [("ZL-RCV-025", "warn")]
    assert "Cannot keep lan to its own address (cannot set it: no)" in said[0].text
    n, said = pc({"lan": AS_BEFORE, "wifi": "cannot put it back: busy"})
    Node._cards_back(n)
    assert [e.text for e in said] == [
        "wifi goes on answering for its own address only: cannot put it back: busy"]  # fmt: skip
