"""GAP-153: between tests the Controller asks every device by itself.

2026-10-10 the operator alone could start nothing: the Controller stayed in FAULT from a
Reset All the sender did not answer (it was asked through the wrong NIC), and the
sender's Agent Desktop said "not connected" because nobody asked it within 3 s.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import controller.service as service_mod
from controller.run import RunState
from controller.service import ControllerService
from core.node import Node
from core.protocol import source_pick
from core.protocol.client import NodeClient

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def agent(tmp_path: Path) -> Iterator[Node]:
    n = Node(tmp_path / "agent", "agent", host="127.0.0.1", port=0, local_port=0,
             modules_dir=REPO / "modules", lost_after_s=60)  # fmt: skip
    n.start()
    yield n
    n.stop()


@pytest.fixture
def svc(tmp_path: Path, agent: Node) -> Iterator[ControllerService]:
    s = ControllerService(tmp_path / "ctl", tmp_path / "reports", REPO / "modules",
                          host="127.0.0.1", port=0, local_port=0)  # fmt: skip
    s.start()
    s.devices.add("rx", "127.0.0.1", agent.api.port, "b")
    yield s
    s.stop()


def _unanswered_fault(svc: ControllerService) -> None:
    svc.run._move(RunState.RESETTING)  # as Reset All does
    svc.run._move(RunState.FAULT)
    svc.run.reset_result = {"ok": False, "updated_utc": "2026-10-10T03:30:20.251Z", "devices": [
        {"device": "rx", "answered": False, "clean": False, "checks": [],
         "why": "Cannot reach rx"}]}  # fmt: skip


def test_a_round_asks_each_device_and_keeps_its_desktop_connected(
    svc: ControllerService, agent: Node
) -> None:
    clients: dict[str, NodeClient] = {}
    with ThreadPoolExecutor(2) as pool:
        assert svc._idle_round(clients, pool) == {"rx": True}
    assert agent.desktop_status(None)["controller"]["connected"]  # type: ignore[arg-type]
    for c in clients.values():
        c.close()


def test_a_device_that_does_not_answer_is_false(svc: ControllerService, agent: Node) -> None:
    clients: dict[str, NodeClient] = {}
    agent.stop()
    with ThreadPoolExecutor(2) as pool:
        assert svc._idle_round(clients, pool) == {"rx": False}
    for c in clients.values():
        c.close()


def test_a_pc_just_turned_on_is_looked_for_without_holding_the_others(
    svc: ControllerService, agent: Node, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-319: the sender is reached from the test card only, and a search that found it off
    was not made again for 30 s. It is made every few seconds, and the round (which keeps
    the other PCs' screens "Connected") never waits for it."""
    asked: list[tuple[int, float]] = []
    go = threading.Event()

    def slow(host: str, port: int, every_s: float = source_pick.RETRY_S) -> None:
        asked.append((port, every_s))
        if every_s == service_mod.IDLE_SEARCH_S:
            go.wait(20.0)

    monkeypatch.setattr(source_pick, "find", slow)
    port = agent.api.port
    agent.stop()
    clients: dict[str, NodeClient] = {}
    with ThreadPoolExecutor(2) as pool:
        t0 = time.monotonic()
        assert svc._idle_round(clients, pool) == {"rx": False}
        took = time.monotonic() - t0
        go.set()
    assert took < 10.0  # not the 20 s of the search
    assert (port, service_mod.IDLE_SEARCH_S) in asked
    assert service_mod.IDLE_SEARCH_S < source_pick.RETRY_S
    for c in clients.values():
        c.close()


def test_only_a_reset_nobody_answered_is_retried_by_itself(svc: ControllerService) -> None:
    assert not svc._only_unanswered_fault()  # IDLE
    _unanswered_fault(svc)
    assert svc._only_unanswered_fault()
    svc.run.reset_result["devices"][0]["answered"] = True  # type: ignore[index]
    assert not svc._only_unanswered_fault()  # it answered and is not clean: a person looks
    svc.run.reset_result["devices"][0]["answered"] = False  # type: ignore[index]
    svc.run.fault = {"device": "rx", "reason": "x", "at_utc": "2026-10-10T04:00:00.000Z"}
    assert not svc._only_unanswered_fault()  # a test fault came after it


def test_the_fault_clears_once_every_device_answers(
    svc: ControllerService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_mod, "IDLE_LINK_S", 0.05)
    _unanswered_fault(svc)
    t = threading.Thread(target=svc._idle_watch, daemon=True)
    t.start()
    end = time.monotonic() + 30
    while svc.run.state is not RunState.IDLE and time.monotonic() < end:
        time.sleep(0.05)
    assert svc.run.state is RunState.IDLE
    assert svc.run.reset_result and svc.run.reset_result["ok"]


def test_a_pc_that_answers_again_closes_its_restart_action(svc: ControllerService) -> None:
    """2026-10-10 user: "still waiting": the start failed with DSC-014 while this PC's
    cable was out; once the PC answers again, the problem and "Restart the PC" close."""
    from core.events.bus import Event

    svc.actions._grace = False
    svc.node.bus.publish(Event("ZL-DSC-014", "error", "Start failed: Cannot reach rx",
                               device="rx"))  # fmt: skip
    assert svc.actions.snapshot()["waiting"] == 1
    svc._answers_again({"rx": False})
    assert svc.actions.snapshot()["waiting"] == 1  # still silent: still waiting
    svc._answers_again({"rx": True})
    assert svc.actions.snapshot()["waiting"] == 0
    assert not [p for p in svc.problems.snapshot()["problems"]
                if p["active"] and p["code"].endswith("DSC-014")]  # fmt: skip


def test_a_restart_action_opened_without_a_pc_closes_when_all_answer(
    svc: ControllerService,
) -> None:
    """2026-10-10: "Start failed: Cannot reach t460-rx" opened "Restart the PC" with no
    PC; it stayed Waiting. It closes once every PC answers."""
    from core.events.bus import Event

    svc.actions._grace = False
    svc.node.bus.publish(Event("ZL-DSC-014", "error", "Start failed: Cannot reach rx"))
    assert svc.actions.snapshot()["waiting"] == 1
    svc._answers_again({"rx": False})
    assert svc.actions.snapshot()["waiting"] == 1
    svc._answers_again({"rx": True})
    assert svc.actions.snapshot()["waiting"] == 0


def test_records_a_silent_pc_still_owes_are_fetched_when_it_answers(
    svc: ControllerService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-156: 10-11 the receiver did not answer at the end of the run; its records and
    the cause analysis never came. They are fetched once it answers again."""
    asked: list[list[str]] = []
    answers = [{"files": [], "missing": {"rx": "ZL-DSC-014 Cannot reach rx"}},
               {"files": [{"device": "rx"}], "missing": {}}]  # fmt: skip

    def collect(reports: object, run: str, devices: list[object], boot: str,
                stopping: object = None, generation: int = 0) -> dict[str, object]:  # fmt: skip
        asked.append([d.name for d in devices])  # type: ignore[attr-defined]
        return {"run": run, "files": [], **answers[len(asked) - 1]}  # type: ignore[dict-item]

    monkeypatch.setattr(service_mod, "collect_records", collect)
    monkeypatch.setattr(service_mod, "reanalyze", lambda *a: True)
    svc._collect("R1", ["rx"])
    assert svc._owed == {"R1": {"rx"}}
    svc._fetch_owed({"rx": False})  # still silent: nothing asked
    assert len(asked) == 1
    svc._fetch_owed({"rx": True})
    assert svc._records_thread is not None
    svc._records_thread.join(5)
    assert asked == [["rx"], ["rx"]] and svc._owed == {}


def test_reset_all_brings_back_a_node_that_was_shut_down(
    svc: ControllerService, agent: Node, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-10-17 user: "shutdown all도 안되고 reset all도 안되고 이게 리셋이냐 바로 deinit든
    재시작이 되게 깔끔하게": Shut Down All had left the ProBook's node off and Reset All only
    reported it. Now the PC's Deployer starts (or restarts) it and the reset goes on."""
    asked: list[str] = []
    again: list[Node] = []

    def revive(name: str) -> str:  # what the Deployer's "start" does: the node runs again
        asked.append(name)
        n = Node(agent.data_dir, "agent", host="127.0.0.1", port=0, local_port=0,
                 modules_dir=REPO / "modules", lost_after_s=60)  # fmt: skip
        n.start()
        again.append(n)
        dev = svc.devices.get(name)
        svc.devices.move(dev.device_id, "127.0.0.1", n.api.port)
        return "start"

    agent.stop()
    svc.run.revive = revive
    try:
        r = svc.run.reset()
        assert asked == ["rx"] and r["ok"], r
        assert r["devices"][0]["revived"] == "start" and svc.run.state is RunState.IDLE
    finally:
        for n in again:
            n.stop()


def test_a_test_with_nothing_to_make_ahead_says_so(svc: ControllerService) -> None:
    """2026-10-17: with Throughput · All picked, the screen asked to prepare and got
    SYS-008 ("'ThroughputRun' object has no attribute 'prepare_ahead'")."""
    got = svc.run.prepare_ahead({"module": "throughput", "sender": "rx", "quality": "UHD"})
    assert got == {"needed": False, "why": "this test makes nothing ahead"}


def test_reset_all_reaches_a_pc_on_its_other_card(svc: ControllerService, agent: Node) -> None:
    """2026-10-17: the sender's WAN card (the address in use) had no link and its node
    still ran an old test, which kept that card down; it answered on its home Wi-Fi.
    Reset All resets it there instead of reporting "did not answer"."""
    dev = svc.devices.get("rx")
    svc.devices.move(dev.device_id, "127.0.0.2", agent.api.port)  # nothing answers there
    svc.devices.cards["rx"] = [{"nic": "wlo1", "ip": "127.0.0.1"}]
    svc.run.revive = None
    r = svc.run.reset()
    assert r["ok"] and r["devices"][0]["answered"], r


def test_this_pcs_own_node_does_not_echo_the_buses_events(svc: ControllerService) -> None:
    """2026-10-17: this PC's node shares the Controller's bus; its heartbeat carried every
    PC's warnings back and they were published again as "this-pc" (count 43,433)."""
    from controller.run import DeviceWatch

    assert svc.run.own is not None
    me, _ = svc.run.own()
    got: list[str] = []
    svc.node.bus.subscribe(lambda e: got.append(f"{e.device}|{e.code}"))
    w = DeviceWatch(me, NodeClient("127.0.0.1", 1, "b", me.name))
    svc.run._forward_events(w, [
        {"code": "ZL-NET-014", "level": "warn", "text": "probook ↔ router link changed",
         "device": "probook-sender", "data": {"from_node": True}},
        {"code": "ZL-NET-015", "level": "error", "text": "Link eth0 went down", "data": {}},
    ])  # fmt: skip
    assert got == []


def test_a_full_disk_on_this_pc_ends_the_test_as_on_any_pc(svc: ControllerService) -> None:
    """GAP-310 (09 RCV-008): this PC's node shares the bus, so its events are not forwarded;
    its "disk full" was passed over with them, and a throughput test with this PC in it
    ended as "stopped its part of the test" (a lost PC, FAULT) instead of disk_low."""
    from controller.run import DeviceWatch

    run = svc.run
    assert run.own is not None
    me, _ = run.own()
    w = DeviceWatch(me, NodeClient("127.0.0.1", 1, "b", me.name))
    full = {"code": "ZL-RCV-008", "level": "error", "text": "Disk full: 150 MB free",
            "data": {"path": "x"}}  # fmt: skip
    try:
        run._forward_events(w, [{**full, "level": "warn"},
                                {**full, "device": "rx", "data": {"from_node": True}}])  # fmt: skip
        assert run._stop_asked == ""  # only low; and another PC's, told by its own heartbeat
        run._forward_events(w, [full], before=True)
        assert run._stop_asked == ""  # from before this start
        run._forward_events(w, [full])
        assert run._stop_asked == f"disk_low: {me.name}"
    finally:
        run._stop_asked = ""


def test_a_band_password_goes_only_to_the_join_and_an_empty_one_means_none(
    svc: ControllerService,
) -> None:
    """2026-10-17 user: "암호가 있으면 암호도 넣게 해", "빈칸이라고 또 테스트 못하게 하지 말고
    ... 빈칸이면 암호 없음을 의미"."""
    svc.band_passwords.save("R-5G", "secret-pass-1")
    run = svc.run
    with_pw = run._with_password({"band": "5GHz", "ssid": "R-5G", "security": "WPA2"})
    assert with_pw["password"] == "secret-pass-1" and with_pw["security"] == "WPA2"
    none = run._with_password({"band": "2.4GHz", "ssid": "R-2G", "security": "WPA2"})
    assert none["security"] == "Open" and "password" not in none  # no box filled: no password
    open_net = {"ssid": "x", "security": "Open"}
    assert run._with_password(open_net) == open_net
    assert "R-5G" in svc.band_passwords.ssids()
    assert "secret" not in str(svc.setup_get(None))  # type: ignore[arg-type]
    svc.band_passwords.save("R-5G", "")
    assert svc.band_passwords.secret("R-5G") is None


def test_a_tablets_event_goes_under_the_tablet_not_its_pc(svc: ControllerService) -> None:
    """2026-11-27: tablet events came under the PC they hang on, so tablet-1's and
    tablet-2's TAB-019 were one row on the Problems board (one row per code + device)."""
    import types

    from controller.run import DeviceWatch

    got: list[str] = []
    svc.run.bus.subscribe(lambda e: got.append(f"{e.device}|{e.code}"))
    dev = svc.devices.get("rx")
    w = DeviceWatch(dev, NodeClient("127.0.0.1", 1, "b", dev.name))
    run = svc.run
    plan, run._plan = (
        run._plan,
        types.SimpleNamespace(
            sender="snd", tablets={"tablet-1": ("rx", "A1"), "tablet-2": ("other", "A2")}
        ),
    )
    try:
        run._forward_events(w, [
            {"code": "ZL-TAB-019", "level": "warn", "text": "tablet-1: left Wi-Fi",
             "data": {"module": "iptv", "device": "tablet-1"}},
            {"code": "ZL-TAB-019", "level": "warn", "text": "tablet-2: left Wi-Fi",
             "data": {"module": "iptv", "device": "tablet-2"}},  # not on this PC: stays
            {"code": "ZL-RCV-008", "level": "warn", "text": "disk low", "data": {}},
        ])  # fmt: skip
    finally:
        run._plan = plan
    assert [g for g in got if not g.endswith("ZL-INFO")] == [
        "tablet-1|ZL-TAB-019",
        "rx|ZL-TAB-019",
        "rx|ZL-RCV-008",
    ]


Spot = tuple[int, int, str]  # Wi-Fi channel, width, access point


def _wifi_move(code: str, a: Spot, b: Spot, **data: object) -> dict[str, object]:
    """A node's event of a Wi-Fi move from ``a`` to ``b``."""

    def link(x: Spot) -> dict[str, object]:
        wifi = {"channel": x[0], "width_mhz": x[1], "bssid": x[2], "band": "5GHz"}
        return {"nic": "wlan0", "ip": None, "up": True, "wifi": wifi}

    kind = "roam" if code == "ZL-NET-017" else "wifi"
    said = {"nic": "wlan0", "kind": kind, "before": link(a), "after": link(b), **data}
    return {"code": code, "level": "warn", "text": "Wi-Fi changed", "data": said}


def test_a_tablets_wifi_move_is_the_tests_whatever_its_pc_receives_on(
    svc: ControllerService,
) -> None:
    """GAP-307: judged by the PC it hangs on (a wired one here) a tablet's move was "not a
    test network card, only noted"; its row shows it as a wireless PC's does."""
    import types

    from controller.run import DeviceWatch
    from modules.iptv.run import on_test_nic

    got: list[str] = []
    svc.run.bus.subscribe(lambda e: got.append(f"{e.device}|{e.code}|{e.level}"))
    dev, run = svc.devices.get("rx"), svc.run
    w = DeviceWatch(dev, NodeClient("127.0.0.1", 1, "b", dev.name))
    w.relayed = {"tablet-1": {"color": "green", "why": "", "items": []}}
    kept = run._plan, run._rules, run._watch
    run._plan = types.SimpleNamespace(
        sender="snd",
        tablets={"tablet-1": ("rx", "A1")},
        receivers=[("tablet-1", 1)],
        nics={"rx": "10.0.0.9"},
    )
    run._rules = types.SimpleNamespace(on_test_nic=on_test_nic,
                                       node_of=lambda p, d: p.tablets.get(d, (d,))[0])  # fmt: skip
    run._watch = {"rx": w}
    a, b = (36, 80, "02:00:5e:00:00:01"), (149, 80, "02:00:5e:00:00:01")
    try:
        run._forward_events(w, [_wifi_move("ZL-NET-016", a, b, device="tablet-1"),
                                _wifi_move("ZL-NET-016", a, b)])  # fmt: skip
        rows = run._relayed_status()
    finally:
        run._plan, run._rules, run._watch = kept
    assert got == ["tablet-1|ZL-NET-016|warn", "rx|ZL-NET-016|info"]
    (c,) = rows["tablet-1"]["wifi_changes"]
    assert (c["from"]["channel"], c["to"]["channel"], c["to"]["width_mhz"]) == (36, 149, 80)
    assert w.wifi_changes == []  # the PC's own card did not move


def test_the_wifi_a_test_changes_itself_is_only_noted(svc: ControllerService) -> None:
    """GAP-309 (R20261030-220216): a throughput test moves its card 5 -> 2.4 -> 5 GHz; nine
    warnings a test said the router's Wi-Fi had changed. The same access point on another
    channel is the router's doing and stays a warning."""
    import types

    from controller.run import DeviceWatch

    got: list[tuple[str, str]] = []
    svc.run.bus.subscribe(lambda e: got.append((e.code[-3:], e.level)))
    dev, run = svc.devices.get("rx"), svc.run
    w = DeviceWatch(dev, NodeClient("127.0.0.1", 1, "b", dev.name))
    kept = run._plan, run._rules
    run._plan = types.SimpleNamespace(sender="snd")
    run._rules = types.SimpleNamespace(changes_links=True)
    ap5, ap2 = "02:00:5e:00:00:01", "02:00:5e:00:00:02"
    other_card = {"code": "ZL-NET-016", "level": "warn", "text": "this PC's other Wi-Fi card is "
                  "on 2.4 GHz too", "data": {"module": "throughput", "nic": "wlp4"}}  # fmt: skip
    try:
        run._forward_events(w, [
            _wifi_move("ZL-NET-017", (149, 80, ap5), (7, 20, ap2)),  # the next band's network
            _wifi_move("ZL-NET-016", (149, 80, ap5), (7, 20, ap2)),
            _wifi_move("ZL-NET-016", (149, 80, ap5), (149, 40, ap5)),  # S-62: the card's width
            _wifi_move("ZL-NET-016", (149, 80, ap5), (36, 80, ap5)),  # the router moved
            other_card,
        ])  # fmt: skip
    finally:
        run._plan, run._rules = kept
    assert got == [("017", "info"), ("016", "info"), ("016", "info"), ("016", "warn"),
                   ("016", "warn")]  # fmt: skip


def test_the_senders_wifi_turned_off_for_the_test_is_said(svc: ControllerService) -> None:
    """GAP-259 (R20261212-151231): the sender's "Wi-Fi wlo1 turned off while this PC sends"
    (info, GAP-253) never reached the run's events; other info stays on the node."""
    import types

    from controller.run import DeviceWatch

    got: list[str] = []
    svc.run.bus.subscribe(lambda e: got.append(e.text))
    dev = svc.devices.get("rx")
    w = DeviceWatch(dev, NodeClient("127.0.0.1", 1, "b", dev.name))
    run = svc.run
    plan, run._plan = run._plan, types.SimpleNamespace(sender="snd", tablets={})
    try:
        run._forward_events(w, [
            {"code": "ZL-INFO", "level": "info", "text": "Wi-Fi wlo1 turned off while this PC "
             "sends", "data": {"spare_wifi": "wlo1"}},
            {"code": "ZL-INFO", "level": "info", "text": "something else", "data": {}},
        ])  # fmt: skip
    finally:
        run._plan = plan
    assert any(t.startswith("Wi-Fi wlo1 turned off") for t in got)
    assert "something else" not in got


def test_the_senders_events_from_its_stop_are_read_after_every_stop() -> None:
    """GAP-262 (R20261212-160502): the sender's "Wi-Fi wlo1 back on" comes with its stop;
    the last heartbeat after the stop was read only for an always-on broadcast."""
    import inspect

    from controller.run import RunController

    src = inspect.getsource(RunController._finish)
    assert (
        "if self._plan is not None:\n" in src and "always_on and not safe and self._plan" not in src
    )


def test_a_player_that_did_not_start_fails_the_start(svc: ControllerService) -> None:
    """GAP-268 (2026-12-12 user, "시작 실패로 멈춤"): R20261212-175251 ran 30 minutes with
    the T460's Desktop missing its iptv player; an RCV-019 while starting fails it."""
    import types

    from controller.precheck import DeviceError
    from controller.run import DeviceWatch, RunState

    dev = svc.devices.get("rx")
    w = DeviceWatch(dev, NodeClient("127.0.0.1", 1, "b", dev.name))
    run = svc.run
    plan, run._plan = run._plan, types.SimpleNamespace(sender="snd", tablets={})
    state, run.state = run.state, RunState.PREPARING
    try:
        run._fail_without_player({"rx"})  # nothing yet
        why = "this Agent Desktop has no player for module iptv"
        run._forward_events(w, [{"code": "ZL-RCV-019", "level": "error", "text": why, "data": {}}])
        with pytest.raises(DeviceError) as e:
            run._fail_without_player({"rx", "tablet-1"})
        assert e.value.code == "ZL-RCV-019" and e.value.device == "rx"
        assert "no player for module iptv" in e.value.why
        assert "no player for module iptv" in e.value.detail  # the node's own reason
    finally:
        run._plan, run.state = plan, state


def test_a_tablet_that_showed_no_picture_fails_the_start_by_its_name(
    svc: ControllerService,
) -> None:
    """GAP-304 (09 TAB-015, as GAP-268 for a PC): the row, the reason and what to do are the
    tablet's, not those of the PC it hangs on."""
    import types

    from controller.precheck import DeviceError
    from controller.run import DeviceWatch

    dev = svc.devices.get("rx")
    w = DeviceWatch(dev, NodeClient("127.0.0.1", 1, "b", dev.name))
    run = svc.run
    plan, state = run._plan, run.state
    run._plan = types.SimpleNamespace(sender="snd", tablets={"tablet-1": ("rx", "A1")})
    said = "Player did not start on tablet-1: no picture in 15 s"
    ev = {"code": "ZL-TAB-015", "level": "error", "text": said, "data": {"device": "tablet-1"}}
    try:
        run.state = RunState.RUNNING  # a test that is on goes on (09: TAB-016 from then)
        run._forward_events(w, [ev])
        run._fail_without_player({"rx"})
        run.state = RunState.PREPARING
        run._forward_events(w, [ev])
        with pytest.raises(DeviceError) as e:
            run._fail_without_player({"rx"})
    finally:
        run._plan, run.state, run._no_player = plan, state, {}
    assert (e.value.code, e.value.device) == ("ZL-TAB-015", "tablet-1")
    assert e.value.what == "Player did not start on tablet-1"
    assert said in e.value.why and e.value.detail == said
    assert "ZeroLoss app" in e.value.fix and "Agent Desktop" not in e.value.fix
