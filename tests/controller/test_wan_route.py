"""13 1 / 20 GAP-88: the Controller's route to the router WAN side (10.0.0.0/24) through
its test NIC — found at the first real WAN move (the sender at 10.0.0.1 unreachable)."""

from __future__ import annotations

import sys
import threading
from typing import Any

import pytest

from controller import wan_route as wr


@pytest.fixture
def pc(monkeypatch: Any) -> dict[str, Any]:
    state: dict[str, Any] = {"via": "wlp4s0", "calls": []}

    def run(argv: list[str]) -> tuple[int, str]:
        state["calls"].append(argv)
        if argv[:3] == ["nmcli", "-g", "DHCP4.OPTION"]:
            return 0, "requested_routers = 1 | routers = 192.168.45.1"
        if argv[:3] == ["nmcli", "-g", "GENERAL.CONNECTION"]:
            return 0, "wired-1"
        if argv[:3] == ["nmcli", "device", "reapply"]:
            state["via"] = "enp0s31f6"
        return 0, ""

    monkeypatch.delenv(wr.NO_ROUTE_ENV, raising=False)
    monkeypatch.setattr(wr, "_run", run)
    monkeypatch.setattr(wr, "via", lambda target: state["via"])
    monkeypatch.setattr(wr, "lab_nics", lambda: ["enp0s31f6"])
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/nmcli")
    return state


def test_route_is_added_through_the_test_nics_router(pc: dict[str, Any]) -> None:
    assert wr.ensure_wan_route() == "10.0.0.0/24 now through 192.168.45.1 on enp0s31f6"
    assert ["nmcli", "connection", "modify", "wired-1", "+ipv4.routes",
            "10.0.0.0/24 192.168.45.1"] in pc["calls"]  # fmt: skip
    assert "already through" in wr.ensure_wan_route()  # nothing twice


def test_never_in_tests_and_never_without_a_test_nic(pc: dict[str, Any], monkeypatch: Any) -> None:
    monkeypatch.setenv(wr.NO_ROUTE_ENV, "1")
    assert "off (tests)" in wr.ensure_wan_route() and pc["calls"] == []
    monkeypatch.delenv(wr.NO_ROUTE_ENV)
    monkeypatch.setattr(wr, "lab_nics", lambda: [])
    assert wr.ensure_wan_route() == "no separate test network card" and pc["calls"] == []


LAN = {"nic": "이더넷", "index": 2, "router": "192.168.45.1", "ip": "192.168.45.58",
       "way": "192.168.45.1"}  # fmt: skip
EARLIER = {**LAN, "way": "192.168.1.1"}  # a route left for the router that was there before


def test_windows_is_asked_where_the_test_cards_own_address_leads() -> None:
    """GAP-153/GAP-319: what leaves from the test card's address goes through its router,
    also while the home Wi-Fi carries the internet. A route is only wrong when it is there."""
    assert wr.win_plan({"cards": [LAN]}) == ("ok", LAN)
    assert wr.win_plan({"cards": LAN}) == ("ok", LAN)  # one card: PowerShell's object
    assert wr.win_plan({"cards": [EARLIER]}) == ("add", EARLIER)
    direct = {**LAN, "way": "0.0.0.0"}  # the range is on that cable itself
    assert wr.win_plan({"cards": [direct]}) == ("ok", direct)
    office = {"nic": "이더넷 2", "index": 5, "router": "192.168.7.1", "way": "192.168.7.1"}
    assert wr.win_plan({"cards": [EARLIER, office]}) == ("ok", office)
    both = {"cards": [EARLIER, {**office, "way": "192.168.1.1"}]}
    assert wr.win_plan(both) == ("unsure", None)  # which of the two is not guessed
    assert wr.win_plan({"cards": []}) == ("none", None)  # the cable is out, the router is off
    assert wr.win_plan({}) == ("unsure", None)  # Windows did not tell: nothing is said about it


@pytest.fixture
def windows(monkeypatch: Any) -> dict[str, Any]:
    """A Windows Controller PC with a route to an earlier router on its test card."""
    pc: dict[str, Any] = {"cards": [EARLIER], "reads": 0, "asked": [], "answer": True}
    monkeypatch.delenv(wr.NO_ROUTE_ENV, raising=False)
    monkeypatch.setattr(wr, "on_windows", lambda: True)
    monkeypatch.setattr(wr, "_question", None)

    def read(probe: str) -> dict[str, Any]:
        pc["reads"] += 1
        return {"cards": pc["cards"]}

    def elevated(subnet: str, card: dict[str, Any]) -> bool:
        pc["asked"].append(subnet)
        said = pc["answer"]
        yes = said() if callable(said) else said
        if yes:
            pc["cards"] = [LAN]
        return bool(yes)

    monkeypatch.setattr(wr, "_win_read", read)
    monkeypatch.setattr(wr, "_elevated_route", elevated)
    return pc


def test_windows_is_never_asked_by_the_program_itself(windows: dict[str, Any]) -> None:
    """GAP-319 (2026-12-26): after a restart of the PC every start of the program asked for
    the route; the check that asked held the command queue, so Update PCs and Start waited
    without a word for as long as nobody answered (over 9 minutes)."""
    assert wr.ensure_wan_route("100.64.0.0/24") == ""  # nothing done, nothing to tell
    assert windows["asked"] == [] and windows["reads"] == 0


def test_the_button_asks_windows_once_and_says_what_came_of_it(
    windows: dict[str, Any], monkeypatch: Any
) -> None:
    windows["answer"] = False
    assert "permission declined" in wr.add_route("100.64.0.0/24")
    windows["answer"] = True  # pressed again: asked again
    assert wr.add_route("100.64.0.0/24") == "100.64.0.0/24 now through 192.168.45.1 on 이더넷"
    assert len(windows["asked"]) == 2
    assert "already through" in wr.add_route("100.64.0.0/24")  # it is there now: not asked
    windows["cards"] = []
    assert "no wired card" in wr.add_route("100.64.0.0/24")
    assert len(windows["asked"]) == 2
    monkeypatch.setattr(wr, "_elevated_route", lambda subnet, card: 1 / 0)
    windows["cards"] = [EARLIER]
    assert "could not" in wr.add_route("100.64.0.0/24")  # never a button without an answer
    monkeypatch.setattr(wr, "_win_read", lambda probe: {})
    assert "does not tell" in wr.add_route("100.64.0.0/24")


def test_an_open_question_holds_nothing_and_is_never_asked_twice(
    windows: dict[str, Any],
) -> None:
    """The person answers in their own time (GAP-319): the button comes back and says so."""
    answer = threading.Event()
    windows["answer"] = lambda: answer.wait(10)
    for _ in range(2):  # pressed twice while it is open
        said = wr.add_route("100.64.0.0/24", wait_s=0.2)
        assert "could not" in said and "still open" in said and "taskbar" in said
    assert windows["asked"] == ["100.64.0.0/24"]
    assert wr.ensure_wan_route("100.64.0.0/24") == ""  # a check never waits for it
    answer.set()
    said = wr.add_route("100.64.0.0/24", wait_s=10)
    assert "now through" in said or "already through" in said  # answered just before, or now
    assert windows["asked"] == ["100.64.0.0/24"]


def test_the_ping_for_another_device_leaves_by_the_test_card(
    windows: dict[str, Any], monkeypatch: Any
) -> None:
    """Without a route a plain ping goes out through the home Wi-Fi (GAP-319)."""
    argvs: list[list[str]] = []

    def run(argv: list[str]) -> tuple[int, str]:
        argvs.append(argv)
        return 1, ""

    monkeypatch.setattr(wr, "_run", run)
    assert wr.range_taken("10.0.0.1") is None
    assert argvs[-1][-3:] == ["-S", "192.168.45.58", "10.0.0.1"]
    windows["cards"] = [LAN, {**LAN, "nic": "이더넷 2", "ip": "192.168.7.20"}]
    assert wr.range_taken("10.0.0.1") is None
    assert "-S" not in argvs[-1]  # which of the two is the test card is not guessed


def test_an_answer_this_pc_cannot_spell_is_still_read() -> None:
    """GAP-320: ``ping`` writes the screen's code page, this program reads the system's; on a
    German Windows one "ü" ended the read with an error, and the sender did not move."""
    says = r"import sys; sys.stdout.buffer.write(b'Antwort f\x81r 10.0.0.2: \xff ok')"
    rc, out = wr._run([sys.executable, "-c", says])
    assert rc == 0 and "10.0.0.2" in out and out.endswith("ok")


def _run_controller(monkeypatch: Any, wan_route: Any = lambda: "") -> tuple[Any, list[Any]]:
    """The route part of the run controller, a sender at 100.64.0.1; what it tells."""
    from types import SimpleNamespace

    from controller.run import RunController

    said: list[tuple[str, str, dict[str, Any]]] = []
    devices = [SimpleNamespace(name="probook-sender", host="100.64.0.1", port=10992),
               SimpleNamespace(name="t460-rx", host="172.30.1.60", port=10992)]  # fmt: skip
    rc: Any = SimpleNamespace(
        devices=SimpleNamespace(all=lambda: devices), wan_route=wan_route,
        wan_route_to=lambda subnet: "", _no_way_to="",
        _event=lambda code, level, text, device="", **d: said.append((code, text, d)),
    )  # fmt: skip
    rc.route_said = lambda done, subnet=wr.WAN_B: RunController.route_said(rc, done, subnet)
    return rc, said


def _lost() -> Any:
    from core.protocol.envelope import ZlError

    return ZlError("DSC-014", "Cannot reach probook-sender", "no answer in 5 s", "Check the PC")


def test_an_unreachable_wan_pc_names_the_command_to_type(monkeypatch: Any) -> None:
    """2026-10-22 user: "AI없이도 사용자가 어떻게든 테스트가 되게" — not "check the cable"."""
    from controller import run as cr

    monkeypatch.setattr(cr, "way_there", lambda subnet: wr.Way("sudo ip route add ..."))
    rc, said = _run_controller(monkeypatch)
    ask = cr.RunController._unreachable
    assert ask(rc, _lost(), "10.0.0.1").fix == "sudo ip route add ..."
    assert ask(rc, _lost(), "192.168.45.87").fix == "Check the PC"  # a LAN-side PC
    assert said == []


def test_on_windows_only_an_earlier_routers_route_is_blamed(
    windows: dict[str, Any], monkeypatch: Any
) -> None:
    """GAP-319: a sender that is off is "check the PC", not a route to add. The button is
    there while a route to an earlier router is in the way, and only a way that is really
    free closes it (declined once, it had closed itself at the next check)."""
    from controller.run import RunController

    rc, said = _run_controller(monkeypatch)
    windows["cards"] = [LAN]
    RunController._route_to_wan(rc)
    assert RunController._unreachable(rc, _lost(), "100.64.0.1").fix == "Check the PC"
    windows["cards"] = []
    assert "No router answers" in RunController._unreachable(rc, _lost(), "100.64.0.1").fix
    assert said == []
    windows["cards"] = [EARLIER]
    RunController._route_to_wan(rc)
    assert said == []  # nothing to say while everything answers
    assert "Add the route" in RunController._unreachable(rc, _lost(), "100.64.0.1").fix
    RunController._route_to_wan(rc)  # the next check: still so
    assert [c for c, _, _ in said] == ["ZL-NET-023", "ZL-NET-023"]
    assert said[0][2]["ask"] == {"subnet": "100.64.0.0/24"} and "192.168.1.1" in said[0][1]
    assert said[0][2]["choices"][0]["id"] == "add"
    windows["cards"] = []  # the cable is out: that says nothing about the way
    RunController._route_to_wan(rc)
    assert len(said) == 2 and rc._no_way_to == "100.64.0.0/24"
    windows["cards"] = [LAN]  # answered Yes, or the person took the route away
    for _ in range(2):
        RunController._route_to_wan(rc)
    assert [c for c, _, _ in said[2:]] == ["ZL-INFO"]  # said once
    assert said[2][2]["clears"] == ["ZL-NET-023"] and windows["asked"] == []


def test_the_add_the_route_button_closes_its_card_and_its_problem(monkeypatch: Any) -> None:
    from types import SimpleNamespace

    from controller.actions import ActionBoard
    from controller.problems import ProblemBoard
    from controller.service import ControllerService
    from core.events.bus import Event, EventBus
    from core.protocol.envelope import Request, ZlError

    bus, actions, problems = EventBus(), ActionBoard(), ProblemBoard()
    bus.subscribe(actions)
    bus.subscribe(problems)
    rc, _ = _run_controller(monkeypatch)
    rc._event = lambda code, level, text, device="", **d: bus.publish(
        Event(code, level, text, device=device, data=d))  # fmt: skip
    pressed: list[str] = []
    answers = ["could not route 100.64.0.0/24 yet: the Windows question is still open",
               "100.64.0.0/24 now through 172.30.1.254 on Ethernet"]  # fmt: skip

    def add_route(subnet: str) -> str:
        pressed.append(subnet)
        return answers.pop(0)

    rc.add_route = add_route
    rc.route_said("could not route 100.64.0.0/24: an earlier router", "100.64.0.0/24")
    key = actions.snapshot()["actions"][0]["key"]
    svc: Any = SimpleNamespace(actions=actions, run=rc)
    req = Request(command_id="c", generation=0, run_id=None, params={"key": key, "choice": "add"})
    with pytest.raises(ZlError) as e:
        ControllerService.action_choose(svc, req)
    assert "still open" in e.value.why and actions.waiting_row(key) is not None
    ControllerService.action_choose(svc, req)
    assert pressed == ["100.64.0.0/24"] * 2 and actions.waiting_row(key) is None
    assert actions.snapshot()["actions"][0]["done_by"] == "human"
    row = next(p for p in problems.snapshot()["problems"] if p["code"] == "ZL-NET-023")
    assert not row["active"]


def test_the_sender_wifi_is_only_advised_once_a_test() -> None:
    """2026-10-22 user: "송신 wifi끄는건 팝업만 띄워 툴이나 너가 하지말고 사용자가 끄고 싶으면
    끄게" -- NET-025 opens a popup; nothing is turned off, the test goes on."""
    from types import SimpleNamespace

    from controller import run as cr

    told: list[tuple[str, str]] = []
    r: Any = object.__new__(cr.RunController)
    r._plan = SimpleNamespace(sender="probook-sender")
    r._raw_plan = {"nics": {"probook-sender": "10.0.0.1"}}
    r._event = lambda code, level, text, device="", **d: told.append((code, text))
    links = [{"nic": "enp37s0", "ip": "10.0.0.1"},
             {"nic": "wlo1", "ip": "192.168.0.27", "wifi": {"band": "2.4GHz"}}]  # fmt: skip
    r._advise_sender_wifi({"links": [links[0]]}, "")  # only the test card: nothing
    assert told == []
    r._advise_sender_wifi({"links": links}, "")
    r._advise_sender_wifi({"links": links}, "CH1 sending fell behind real time")
    assert len(told) == 1 and told[0][0] == "ZL-NET-025" and "wlo1 (192.168.0.27)" in told[0][1]
    # 2026-12-12: the ProBook's Wi-Fi reading fails ("wifi": null) and it was never told
    told.clear()
    r._sender_wifi_told = False
    blind = [links[0], {"nic": "wlo1", "ip": "192.168.0.27", "up": True, "wifi": None}]
    r._advise_sender_wifi({"links": blind}, "")
    assert len(told) == 1 and "wlo1 (192.168.0.27)" in told[0][1]


def test_net023_closes_when_the_route_works_again(monkeypatch: Any) -> None:
    """2026-12-04: raised by an idle check while this PC's cable was out, NET-023 stayed open
    for hours after the cable came back and the route worked (a Linux Controller's)."""
    from controller.run import RunController

    answers = ["could not route 10.0.0.0/24: no single wired card with a router",
               "could not route 10.0.0.0/24: no single wired card with a router",
               "10.0.0.0/24 already through 172.30.1.254 on Ethernet",
               "10.0.0.0/24 already through 172.30.1.254 on Ethernet"]  # fmt: skip
    rc, said = _run_controller(monkeypatch, wan_route=lambda: answers.pop(0))
    for _ in range(4):
        RunController._route_to_wan(rc)
    assert [c for c, _, _ in said] == ["ZL-NET-023", "ZL-NET-023", "ZL-INFO"]
    assert said[2][2]["clears"] == ["ZL-NET-023"]
