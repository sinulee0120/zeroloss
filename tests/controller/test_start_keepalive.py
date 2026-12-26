"""GAP-153: while the receivers warm up, the sender is asked too.

2026-10-10 the ProBook got no request for 7.5 s after its start (the Controller asked only
the receivers during warm-up); with a slow receiver it went past 10 s and the sender
safe-stopped (CTL-008) before the test began.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

from controller.run import RunController


def test_the_sender_is_asked_while_the_receivers_warm_up() -> None:
    rc: Any = object.__new__(RunController)
    asked: list[str] = []
    passes = {"n": 0}

    def heartbeat(w: Any) -> dict[str, Any]:
        asked.append(w.device.name)
        if w.device.name == "rx":
            passes["n"] += 1
        return {"module_data": {"iptv": {"measuring": passes["n"] >= 3}}}

    rc._plan = SimpleNamespace(receivers=[("rx", 1)], warmup_max_s=30)
    rc._rules = SimpleNamespace(heartbeat_key="iptv", measuring=lambda d: d.get("measuring"))
    rc._watch = {n: SimpleNamespace(device=SimpleNamespace(name=n), last_error="")
                 for n in ("tx", "rx")}  # fmt: skip
    rc._heartbeat = heartbeat
    rc._wait_measuring()
    assert asked.count("tx") == asked.count("rx") == 3  # every pass asks the sender too


def test_a_receiver_that_fails_during_warm_up_is_named() -> None:
    """Its Action Required row needs the PC (it closes when that PC answers again)."""
    import pytest

    from controller.precheck import DeviceError
    from core.protocol.envelope import ZlError

    rc: Any = object.__new__(RunController)

    def heartbeat(w: Any) -> dict[str, Any]:
        if w.device.name == "rx":
            raise ZlError("DSC-014", "Cannot reach rx")
        return {}

    # 2026-11-21 review: one missed answer no longer ends the start, but a PC that has not
    # answered for LOST_S still ends it at once (as before), long before the 30 s warm-up
    rc.lost_s = 0.6  # the Controller's own S-42 lost time
    rc._plan = SimpleNamespace(receivers=[("rx", 1)], warmup_max_s=30, sender="tx")
    rc._rules = SimpleNamespace(heartbeat_key="iptv", measuring=lambda d: False)
    rc._watch = {n: SimpleNamespace(device=SimpleNamespace(name=n), last_error="")
                 for n in ("tx", "rx")}  # fmt: skip
    rc._heartbeat = heartbeat
    rc._windows = {}
    rc.router_logger = SimpleNamespace(trigger=lambda why, dev: False)
    t0 = time.monotonic()
    with pytest.raises(DeviceError) as e:
        rc._wait_measuring()
    assert e.value.device == "rx"
    assert time.monotonic() - t0 < 5  # at once, not at the end of warm-up


def test_one_missed_answer_during_warm_up_does_not_end_the_start() -> None:
    """2026-11-21 review: a single heartbeat timeout rolled the whole start back."""
    from core.protocol.envelope import ZlError

    rc: Any = object.__new__(RunController)
    rc.lost_s = 10.0
    calls = {"rx": 0}

    def heartbeat(w: Any) -> dict[str, Any]:
        if w.device.name == "rx":
            calls["rx"] += 1
            if calls["rx"] == 1:
                raise ZlError("DSC-014", "Cannot reach rx")  # one slow answer
            return {"module_data": {"iptv": {"measuring": True}}}
        return {}

    rc._plan = SimpleNamespace(receivers=[("rx", 1)], warmup_max_s=30)
    rc._rules = SimpleNamespace(heartbeat_key="iptv", measuring=lambda d: d.get("measuring"))
    rc._watch = {n: SimpleNamespace(device=SimpleNamespace(name=n), last_error="")
                 for n in ("tx", "rx")}  # fmt: skip
    rc._heartbeat = heartbeat
    rc._wait_measuring()  # no error: the next answer came, warm-up done
    assert calls["rx"] == 2


def test_a_player_that_showed_nothing_ends_the_start_though_all_measure() -> None:
    """GAP-304: a tablet without a picture is measured on (its test may be on already), so
    its TAB-015 and "measuring" come in one answer; the start took it for a good one."""
    import pytest

    from controller.precheck import DeviceError

    rc: Any = object.__new__(RunController)

    def heartbeat(w: Any) -> dict[str, Any]:
        rc._no_player = {"tablet-1": ("ZL-TAB-015", "no picture in 15 s")}
        return {"module_data": {"iptv": {"measuring": True}}}

    rc._plan = SimpleNamespace(receivers=[("rx", 1)], warmup_max_s=30,
                               tablets={"tablet-1": ("rx", "A1")})  # fmt: skip
    rc._rules = SimpleNamespace(heartbeat_key="iptv", measuring=lambda d: d.get("measuring"))
    rc._watch = {"rx": SimpleNamespace(device=SimpleNamespace(name="rx"), last_error="")}
    rc._heartbeat = heartbeat
    with pytest.raises(DeviceError) as e:
        rc._wait_measuring()
    assert (e.value.code, e.value.device) == ("ZL-TAB-015", "tablet-1")


def test_every_pc_hears_from_us_while_a_slow_start_step_waits(monkeypatch: Any) -> None:
    """GAP-243 (2026-12-11 review): the start's steps go one PC at a time; a tablet's
    start that joins a Wi-Fi (up to 30 s) or taps its saved network (GAP-242) left the
    sender without a request past its 10 s (CTL-008). Now every PC is asked each second
    while a step waits, on its own client, and the asking ends with the steps."""
    import controller.run as run
    from core.protocol.envelope import ZlError

    asked: list[str] = []
    closed: list[str] = []

    class Client:
        def __init__(self, host: str, port: int, boot: str, name: str) -> None:
            self.name = name

        def get(self, path: str, **_: Any) -> dict[str, Any]:
            # never the heartbeat: it hands over the PC's new events once (receiverPC
            # 2026-12-11: a start's SND-001 never reached the run's events)
            assert path == "/v1/health"
            asked.append(self.name)
            if self.name == "rx":  # busy with the step, no answer: the others still asked
                raise ZlError("DSC-014", "no answer")
            return {}

        def close(self) -> None:
            closed.append(self.name)

    monkeypatch.setattr(run, "NodeClient", Client)
    monkeypatch.setattr(run, "START_BEAT_S", 0.02)
    rc: Any = object.__new__(RunController)
    rc.boot_id = "b"
    rc._watch = {n: SimpleNamespace(device=SimpleNamespace(name=n, host="h", port=1))
                 for n in ("tx", "rx")}  # fmt: skip
    with rc._beating():
        time.sleep(0.3)  # the slow step
    n = len(asked)
    assert asked.count("tx") >= 5 and asked.count("rx") >= 5
    assert sorted(closed) == ["rx", "tx"]  # one client each, closed at the end
    time.sleep(0.1)
    assert len(asked) == n  # no more asking after the steps


def test_the_start_checks_heartbeat_passes_the_pcs_events_on(monkeypatch: Any) -> None:
    """A heartbeat hands over the PC's new events once (2026-12-11 review, after GAP-243
    lost a start's SND-001): the start check's heartbeat (step 4) passes them on too."""
    import controller.run as run

    rc: Any = object.__new__(RunController)
    got: list[Any] = []
    rc._forward_events = lambda w, events: got.extend(events)
    monkeypatch.setattr(run, "get_heartbeat",
                        lambda c, **_: {"events": [{"code": "ZL-SND-001"}]})  # fmt: skip
    w = SimpleNamespace(client=None)
    assert rc._heartbeat_tries("tx", w)["events"] == [{"code": "ZL-SND-001"}]
    assert got == [{"code": "ZL-SND-001"}]
