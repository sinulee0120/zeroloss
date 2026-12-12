"""2026-12-11 review: a stop that fails on one flow or receiver leaves nothing behind."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from core.lifecycle.state_flow import State
from core.protocol.envelope import ZlError
from modules.iptv.module import IptvModule


class Session:
    def __init__(self, name: str, stopped: list[str], fail: bool = False) -> None:
        self.name, self.stopped, self.fail = name, stopped, fail
        self.flow = SimpleNamespace(state=State.RUNNING)
        self.analyzer = None

    def stop(self) -> None:
        if self.fail:
            raise ZlError("SND-099", "could not stop")
        self.stopped.append(self.name)
        self.flow.state = State.IDLE

    def take_summaries(self) -> list[dict[str, Any]]:
        return []


def module() -> tuple[Any, list[str]]:
    m: Any = IptvModule()
    moved: list[str] = []
    flow = SimpleNamespace(state=State.RUNNING, move=lambda to, **_: moved.append(to))
    m.node = SimpleNamespace(flow=flow)
    return m, moved


def test_a_flow_that_fails_to_stop_leaves_no_other_flow_sending() -> None:
    """Primed: two flows per channel. The first failing to stop left the second sending,
    already out of the list, so nothing would ever stop it."""
    m, moved = module()
    stopped: list[str] = []
    m.senders = {(1, 0): Session("flow 0", stopped, fail=True),
                 (1, 1): Session("flow 1", stopped)}  # fmt: skip
    with pytest.raises(ZlError):
        m.sender_stop(SimpleNamespace(params={"ch": 1}))
    assert stopped == ["flow 1"] and m.senders == {}
    assert moved == [State.STOPPING, State.IDLE]  # the PC settles too


def test_a_receiver_that_fails_to_stop_still_keeps_what_it_measured() -> None:
    m, _ = module()
    kept: list[Any] = []
    m._keep_summaries = kept.append
    bad = Session("rx", [], fail=True)
    m.receivers = {2: bad}
    with pytest.raises(ZlError):
        m.receiver_stop(SimpleNamespace(params={"ch": 2}))
    assert kept == [bad] and m.receivers == {}


def test_a_pc_receiver_whose_files_fail_still_stops_its_player_and_socket() -> None:
    """A full disk failed the last files: the player went on, the socket stayed open and
    the session stayed STOPPING (a new start refused). Every step runs now; FAULT after."""
    import threading

    from core.lifecycle.state_flow import StateFlow
    from modules.iptv.receiver.session import ReceiverSession

    done: list[str] = []
    r: Any = object.__new__(ReceiverSession)
    r.flow = StateFlow("rx")
    r.flow.move(State.STARTING, reason="t")
    r.flow.move(State.RUNNING, reason="t")
    r._halt, r._switch_lock, r._power_nic = threading.Event(), threading.Lock(), None
    r._shutdown = lambda: done.append("threads")

    def files(why: str) -> None:
        raise OSError(28, "No space left on device")

    r._finish_files = files
    r._stop_player = lambda: done.append("player")
    r._close_socket = lambda: done.append("socket")
    with pytest.raises(OSError):
        r.stop()
    assert done == ["threads", "player", "socket"] and r.flow.state is State.FAULT


def test_a_safe_stop_that_fails_on_a_receiver_still_stops_the_sender() -> None:
    """The PC's own safe stop (the Controller silent, CTL-008) stopped the receivers, then
    the senders; a receiver that failed to stop left the sender's flows sending."""
    m, _ = module()
    m.preparer = m.perf = None
    stopped: list[str] = []
    m.receivers = {2: Session("rx", stopped, fail=True)}
    m.senders = {(1, 0): Session("flow 0", stopped), (1, 1): Session("flow 1", stopped)}
    with pytest.raises(ZlError):
        m.safe_stop("no request from the Controller for 10 s")
    assert stopped == ["flow 0", "flow 1"] and m.senders == {} and m.receivers == {}
