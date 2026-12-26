"""2026-12-11 review: a stop that fails on one flow or receiver leaves nothing behind."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.lifecycle.state_flow import State
from core.protocol.envelope import ZlError
from modules.iptv import module as iptv_module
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


def test_reset_all_tells_a_tablet_that_still_receives_first(tmp_path: Path) -> None:
    """GAP-300: its stop was not heard; with its Wi-Fi given back before that it would have
    taken the channel along. The same at the node's start, after a crash."""
    done: list[str] = []

    def job(name: str) -> Any:
        def run(*_: Any) -> list[dict[str, Any]]:
            done.append(name)
            return [{"what": name, "ok": True, "detail": ""}]

        return run

    names = ("stop_left_receiving", "resume_timer_scans", "release_wifi")
    m, _ = module()
    m.node = SimpleNamespace(tablets=SimpleNamespace(**{n: job(n) for n in names}))
    m.spare = None
    assert [r["what"] for r in m.restore_settings()] == list(names) and done == list(names)


def test_every_receiver_the_router_has_to_find_is_listened_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-321, GAP-322: a primed stream goes to an address, so the router asks who has it;
    multicast goes to a group and needs none of this."""
    asked: list[tuple[Any, ...]] = []

    class Started:
        def __init__(self, *_: Any, **__: Any) -> None:
            self.state, self.flow = "LAUNCHING", SimpleNamespace(state=State.STARTING)

    for name in ("ReceiverSession", "TabletReceiver"):
        monkeypatch.setattr(iptv_module, name, Started)
    m, _ = module()
    m.receivers, m.tablet_rx = {}, {}
    for name in ("_begin", "_node_starting", "_node_settle", "_join_wifi"):
        monkeypatch.setattr(m, name, lambda *_: None)
    monkeypatch.setattr(m, "_run_dir", lambda req: tmp_path)

    def say(what: str) -> Any:
        return lambda *a: asked.append((what, *a))

    m.node = SimpleNamespace(
        build="t", bus=None, procs_dir=tmp_path, player_host="self", desktop=None,
        tools=SimpleNamespace(path=lambda name: None),
        tablets=SimpleNamespace(address=lambda serial: f"address of {serial}"),
        reach_sender=say("route"), own_card_only=say("own"), hear_the_router_ask=say("hear"),
    )  # fmt: skip
    pc = {"device": "pc", "ch": 1, "group": "239.1.1.1", "port": 5000, "interface_ip": "10.1.1.2"}
    tab = {"device": "tab", "serial": "A1", "ch": 2, "group": "239.1.1.2", "port": 5000}
    prime = {"sender_ip": "100.64.0.1", "port": 6000, "copies": 1, "slot": 0, "token": "t"}
    monkeypatch.setattr(iptv_module, "_receiver_prime", lambda p, run: p)
    monkeypatch.setattr(iptv_module, "_tablet_prime", lambda p: p)
    m.receiver_start(SimpleNamespace(params=pc, run_id="R1"))
    m.tablet_start(SimpleNamespace(params=tab, run_id="R1"))
    assert asked == []
    m.receivers, m.tablet_rx = {}, {}
    m.receiver_start(SimpleNamespace(params={**pc, "prime": prime}, run_id="R1"))
    m.tablet_start(SimpleNamespace(params={**tab, "prime": prime}, run_id="R1"))
    assert asked == [("route", "100.64.0.1", "10.1.1.2"), ("own", "10.1.1.2"),
                     ("hear", "10.1.1.2", "pc"), ("hear", "address of A1", "tab")]  # fmt: skip


def test_the_nodes_start_tells_it_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from core.blocks.tablets import Tablets
    from core.node import Node

    told = threading.Event()

    def tell(self: Tablets) -> list[dict[str, Any]]:
        told.set()
        return []

    monkeypatch.setattr(Tablets, "stop_left_receiving", tell)
    n = Node(tmp_path, "agent", host="127.0.0.1", port=0, local_port=0,
             modules_dir=Path(__file__).resolve().parents[2] / "modules")  # fmt: skip
    n.start()
    try:
        assert told.wait(20)
    finally:
        n.stop()


@pytest.mark.parametrize("why", [OSError(28, "No space left on device"), ZlError("SND-019", "x")])
def test_a_start_that_fails_half_way_leaves_nothing_on(why: Exception) -> None:
    """GAP-298: a full disk after the join (or after the pacer's start): the channel stayed
    joined and the PC "starting", and no later stop knew of it."""
    m, moved = module()
    m.node.flow.state = State.STARTING
    stopped: list[str] = []

    class HalfWay(Session):
        def start(self) -> None:
            self.flow.state = State.STARTING  # it had joined
            raise why

    with pytest.raises(type(why)):
        m._begin(HalfWay("rx", stopped))
    assert stopped == ["rx"] and moved == [State.STOPPING, State.IDLE]
    with pytest.raises(type(why)):  # a stop that fails too: the first reason is said
        m._begin(HalfWay("rx", stopped, fail=True))


def test_a_senders_start_on_a_full_disk_ends_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.events.bus import EventBus
    from modules.iptv.sender.session import SenderConfig, SenderSession

    movie = tmp_path / "x.ts"
    movie.write_bytes(b"x")
    cfg = SenderConfig(ch=1, file=movie, source="file", dest_ip="239.1.1.1", port=5004,
                       muxrate_bps=1_000_000, ttl=1, local_address=None)  # fmt: skip
    m, moved = module()
    m.node.flow.state = State.STARTING
    s = SenderSession(cfg, tmp_path / "run", EventBus(), tmp_path / "procs")

    def full(self: Path, *a: Any, **k: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "mkdir", full)
    with pytest.raises(OSError, match="No space"):
        m._begin(s)
    assert s.flow.state is State.IDLE and moved == [State.STOPPING, State.IDLE]
