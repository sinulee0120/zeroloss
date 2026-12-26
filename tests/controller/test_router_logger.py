"""Router Logger (16 S-66..S-69, 2026-11-05 user): on a router problem press start in the
background, ignore every other problem while it logs for the record time and while it
saves after stop ("stop이 정확히 마무리될때까지는 start를 눌러선 안돼. 오류나"), then
be ready again. A fake window and clock; nothing real is pressed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from controller import run as ctl
from controller.router_logger import SLOW_SAVE_S, STABLE_S, START, STOP, RouterLogger, WinWindow
from core.protocol.envelope import ZlError
from modules.iptv import run as rules


class FakeWindow:
    def __init__(self) -> None:
        self.start_on, self.stop_on, self.there = True, False, True
        self.file: tuple[str, int] | None = ("log_1.bin", 100)
        self.written = 0  # the program's disk writes so far
        self.old: list[tuple[str, int]] = []  # its other log files
        self.cpu_s = 0.0  # its CPU seconds so far
        self.pressed: list[int] = []

    def state(self) -> tuple[bool, bool] | None:
        return (self.start_on, self.stop_on) if self.there else None

    def press(self, command: int) -> bool:
        self.pressed.append(command)
        if command == START:
            self.start_on, self.stop_on = False, True
        return True

    def newest(self) -> tuple[str, int] | None:
        return self.file

    def writes(self) -> int | None:
        return self.written

    def files(self) -> list[tuple[str, int]]:
        return sorted({*self.old, *([self.file] if self.file else [])})

    def cpu(self) -> float | None:
        return self.cpu_s


def _logger() -> tuple[RouterLogger, FakeWindow, list[float], list[tuple[str, str]]]:
    win, now, said = FakeWindow(), [0.0], []
    lg = RouterLogger(lambda code, level, text, device: said.append((level, text)),
                      window_of=lambda program: win, clock=lambda: now[0])  # fmt: skip
    lg.configure({"jitter_ms": 50.0, "record_s": 30, "program": r"C:\tools\logger.exe"})
    return lg, win, now, said


def test_start_then_stop_after_the_record_time_then_wait_for_the_save() -> None:
    lg, win, now, said = _logger()
    assert lg.trigger("lost 5", "tablet-1") and win.pressed == [START]
    assert lg.state == "logging" and "Router Logger started: tablet-1 lost 5" in said[-1][1]
    now[0] = 10.0
    assert not lg.trigger("lost 9", "t460-rx")  # logging: not again
    lg.step()
    assert win.pressed == [START]  # not before the record time
    now[0] = 30.0
    lg.step()
    assert win.pressed == [START, STOP] and lg.state == "saving"
    win.stop_on = False  # the menu says idle at once, the file still grows
    win.start_on = True
    for t, size in ((32.0, 5_000), (36.0, 9_000), (41.0, 9_000)):
        now[0], win.file = t, ("log_1.bin", size)
        lg.step()
        assert lg.state == "saving"  # file grew or not yet unchanged STABLE_S
    assert not lg.trigger("freeze", "tablet-2")  # saving: never start (the program errs)
    now[0] = 36.0 + STABLE_S
    lg.step()
    assert lg.state == "idle" and win.pressed == [START, STOP]
    assert "saved log_1.bin (9,000 B)" in said[-1][1] and "2 more problem(s)" in said[-1][1]
    assert lg.trigger("lost 1", "tablet-1") and win.pressed[-1] == START  # ready again


def test_never_pressed_when_busy_or_gone_and_a_slow_save_only_waits() -> None:
    lg, win, now, said = _logger()
    win.start_on, win.stop_on = False, True  # started by hand
    assert not lg.trigger("lost 1", "rx") and win.pressed == []
    win.there = False
    assert not lg.trigger("lost 1", "rx") and not lg.trigger("lost 2", "rx")
    assert sum("window is not open" in t for _, t in said) == 1  # said once
    win.there, win.start_on, win.stop_on = True, True, False
    assert lg.trigger("lost 1", "rx")
    now[0] = 30.0
    lg.step()  # Stop; the program stays busy saving
    now[0] = 30.0 + SLOW_SAVE_S + 1
    lg.step()
    lg.step()
    assert lg.state == "saving" and win.pressed == [START, STOP]
    assert sum("still saving" in t for _, t in said) == 1
    assert WinWindow(r"C:\nope.exe").press(33) is False  # never the settings dialog


def test_while_the_program_still_writes_after_stop_start_is_never_pressed() -> None:
    """2026-11-06 user ("stop후 saving동안 다시 start가 안눌린다는것만 확실하면"): the menu
    turns idle the moment Stop is pressed and the newest file may not change for a while,
    but the program is still writing its buffer: no Start until its writes have stopped."""
    lg, win, now, said = _logger()
    assert lg.trigger("lost 1", "rx")
    now[0] = 30.0
    lg.step()  # Stop
    win.start_on, win.stop_on = True, False  # idle at once
    for t in range(31, 400):  # minutes of saving: the file the same, the writes rising
        now[0], win.written = float(t), win.written + 4096
        lg.step()
        assert lg.state == "saving"
        assert not lg.trigger("lost 2", "rx")
    assert win.pressed == [START, STOP]
    now[0] = 400.0 + STABLE_S  # it has stopped writing for STABLE_S
    lg.step()
    assert lg.state == "idle" and "in 380 s" in said[-1][1]
    assert "saved log_1.bin (100 B)" in said[-1][1]
    assert lg.trigger("lost 3", "rx") and win.pressed == [START, STOP, START]


def test_the_saved_message_names_every_split_file_of_that_logging() -> None:
    """2026-11-06 user: "보통 파일이두개 정도로 나뉘어서 생성되더라고" — both parts, and
    not the files of an earlier logging."""
    lg, win, now, said = _logger()
    win.old, win.file = [("fw_log_20261106_200000_1.bin", 7)], None  # an earlier one
    assert lg.trigger("lost 1", "rx")
    win.old.append(("fw_log_20261106_210000_1.bin", 1_000))
    win.file = ("fw_log_20261106_210000_2.bin", 500)
    now[0] = 30.0
    lg.step()
    win.start_on, win.stop_on = True, False
    now[0] = 30.0 + STABLE_S
    lg.step()
    assert lg.state == "idle"
    assert ("saved fw_log_20261106_210000_1.bin, fw_log_20261106_210000_2.bin (1,500 B)"
            in said[-1][1])  # fmt: skip


def test_a_busy_program_writing_nothing_yet_is_still_saving() -> None:
    """A save may work in memory before it writes: the program's CPU keeps the wait."""
    lg, win, now, _said = _logger()
    assert lg.trigger("lost 1", "rx")
    now[0] = 30.0
    lg.step()
    win.start_on, win.stop_on = True, False
    for t in range(31, 100):  # a whole core busy, no file change, no writes
        now[0], win.cpu_s = float(t), win.cpu_s + 1.0
        lg.step()
        assert lg.state == "saving"
    for t in range(100, 99 + int(STABLE_S)):  # idle again (Tk's own 1 %) since 99 s
        now[0], win.cpu_s = float(t), win.cpu_s + 0.01
        lg.step()
    assert lg.state == "saving"
    now[0], win.cpu_s = 99.0 + STABLE_S, win.cpu_s + 0.01
    lg.step()
    assert lg.state == "idle" and win.pressed == [START, STOP]


def test_many_split_files_are_counted() -> None:
    """A small split size in the program (its own setting): counted, not all named."""
    lg, win, now, said = _logger()
    win.file = None
    assert lg.trigger("lost 1", "rx")
    win.old = [(f"fw_log_20261106_210000_{i}.bin", 100) for i in range(1, 8)]
    now[0] = 30.0
    lg.step()
    win.start_on, win.stop_on = True, False
    now[0] = 30.0 + STABLE_S
    lg.step()
    assert ("saved 7 files (fw_log_20261106_210000_1.bin … fw_log_20261106_210000_7.bin) "
            "(700 B)") in said[-1][1]  # fmt: skip


def test_off_or_without_a_program_does_nothing() -> None:
    assert rules.logger_settings(None) is None  # default Off
    assert rules.logger_settings({"S-66": "On"}) is None  # no program named
    got = rules.logger_settings({"S-66": "On", "S-69": r" C:\tools\logger.exe ", "S-67": 80})
    assert got == {"jitter_ms": 80.0, "record_s": 30, "program": r"C:\tools\logger.exe"}
    # 2026-11-06 user: the jitter limit's default is 200 ms (was 50)
    got = rules.logger_settings({"S-66": "On", "S-69": r"C:\tools\logger.exe"})
    assert got is not None and got["jitter_ms"] == 200.0


def test_what_in_a_second_is_a_problem() -> None:
    assert rules.logger_reasons({"lost": 0, "cc": 0, "p1": 0, "jit": 3.0, "pb": "ok"}, 50) == []
    assert rules.logger_reasons({"lost": 1}, 50) == ["lost 1"]  # even one packet
    # 2026-12-25 user ("순서 뒤바뀜에도 켜지게 해", GAP-291): even one, though none was lost
    assert rules.logger_reasons({"lost": 0, "reo": 1}, 50) == ["1 packet(s) out of order"]
    assert rules.logger_reasons({"reo": 0}, 50) == []
    assert rules.logger_reasons({"cc": 2, "p1": 1}, 50) == ["glitch (CC 2, P1 1)"]
    assert rules.logger_reasons({"pb": "glitch"}, 50) == ["glitch (player)"]
    assert rules.logger_reasons({"pb": "freeze"}, 50) == ["picture freeze"]
    assert rules.logger_reasons({"jit": 80.5}, 50) == ["jitter 80.5 ms > 50 ms"]
    assert rules.logger_reasons({"jit": 50}, 50) == []  # the limit itself is fine
    assert rules.logger_reasons({"rx": 0}, 50) == ["no video (0 packets)"]
    assert rules.logger_reasons({"rx": 3300}, 50) == []


def _logging_run(
    windows: dict[str, Any],
) -> tuple[ctl.RunController, list[tuple[str, str]], list[str]]:
    """A run whose Router Logger starts when idle and logs until told."""
    r = ctl.RunController.__new__(ctl.RunController)
    r._rules = rules.create()
    r._plan = SimpleNamespace(sender="tx")
    r._windows = windows
    r._logger_wait = []
    r.state = ctl.RunState.RUNNING
    got: list[tuple[str, str]] = []
    said: list[str] = []
    logger = SimpleNamespace(cfg={"jitter_ms": 50.0}, state="idle")

    def trigger(why: str, dev: str) -> bool:
        got.append((why, dev))
        if logger.state != "idle":
            return False
        logger.state = "logging"
        return True

    logger.trigger = trigger
    r.router_logger = logger  # type: ignore[assignment]
    r._node = lambda device: device if device == "t460-rx" else "rx"  # type: ignore[method-assign]
    r._event = lambda code, level, text, device="", **_: said.append(text)  # type: ignore[method-assign]
    return r, got, said


def test_a_routers_problem_starts_it_at_once() -> None:
    """GAP-235 (2026-12-05 user "firmware logging은 바로 해야지"): it waited 3 s to judge
    first, so a tablet's 4.8 s stall was nearly over before the router's log began."""
    r, got, said = _logging_run({"tx": {"sender": [[100.0, 110.0, "ZL-SND-026"]]}})
    r._note_logger("tablet-1", {"lost": 40}, 105.0)  # inside the sender's window: not pressed
    r._note_logger("tablet-1", {"lost": 0}, 105.0 + ctl.LOGGER_JUDGE_S)
    assert got == []
    r._note_logger("tablet-1", {"lost": 3}, 200.0)  # nothing of the sender's then
    assert got == [("lost 3", "tablet-1")]
    r._note_logger("tablet-1", {"lost": 0}, 200.0 + ctl.LOGGER_JUDGE_S)
    assert got == [("lost 3", "tablet-1")] and said == []  # still the router's


def test_a_capture_tool_or_low_memory_never_keeps_it_from_starting() -> None:
    """GAP-318: Wireshark left open for the whole test marks the boxes; the router's loss
    is still the router's, and its log is wanted (16 S-66 names SND, NET-015, SYS-003, RCV-006)."""
    marks: dict[str, Any] = {"capture": [[0.0, None, "ZL-RCV-013"]],
                             "memory": [[50.0, None, "ZL-SYS-001"]]}  # fmt: skip
    for windows in ({"t460-rx": marks}, {"tx": marks}):
        r, got, said = _logging_run(windows)
        r._note_logger("t460-rx", {"lost": 3}, 100.0)
        r._note_logger("t460-rx", {"lost": 0}, 100.0 + ctl.LOGGER_JUDGE_S)
        assert got == [("lost 3", "t460-rx")] and said == []
    r, got, _ = _logging_run({"t460-rx": {**marks, "busy": [[90.0, 110.0, "ZL-SYS-003"]]}})
    r._note_logger("t460-rx", {"lost": 3}, 100.0)
    assert got == []  # a busy PC is one of S-66's


def test_one_that_turns_out_the_senders_is_said() -> None:
    windows: dict[str, Any] = {"tx": {"sender": []}}
    r, got, said = _logging_run(windows)
    r._note_logger("tablet-1", {"rx": 0}, 300.0)
    assert got == [("no video (0 packets)", "tablet-1")]
    windows["tx"]["sender"].append([298.0, 304.0, "ZL-SND-026"])  # said a moment late
    r._note_logger("tablet-1", {"lost": 0}, 300.0 + ctl.LOGGER_JUDGE_S)
    assert len(said) == 1 and "not the router's" in said[0] and "tablet-1" in said[0]


def test_a_pc_with_video_goes_on_when_its_tablets_have_none() -> None:
    """2026-11-05 user ("PC부터 해결해"): the tablets got no video and the start was called
    off, stopping the PC that played. Now the test goes on; the tablets are named."""
    assert rules.warmup_split(
        {"receivers": [{"measuring": True}],
         "tablets": [{"id": "tablet-1", "measuring": False}, {"id": "tablet-2"}]}, "rx"
    ) == (["rx"], ["tablet-1", "tablet-2"])  # fmt: skip
    r, said, started = _warming(
        {"receivers": [{"measuring": True}], "tablets": [{"id": "tablet-1", "measuring": False}]}
    )
    r._wait_measuring()  # no error: the PC's test goes on
    assert said == [("ZL-NET-003", "tablet-1: no video after warm-up — the test goes on; "
                                   "it counts as nothing received")]  # fmt: skip
    assert started == [("no video during warm-up", "tablet-1")]  # nothing else covers it


def test_a_player_that_showed_nothing_is_never_the_routers() -> None:
    """GAP-304: the tablet's TAB-015 (or a PC's RCV-019) that came with the last answers was
    not looked at: "no video after warm-up", the Router Logger started, the test went on."""
    r, said, started = _warming(
        {"receivers": [{"measuring": True}], "tablets": [{"id": "tablet-1", "measuring": False}]}
    )
    r._plan.tablets = {"tablet-1": ("rx", "A1")}
    r._nat = True  # nor is the start tried again primed: the channel came
    answer = r._asked

    def asked(name: str) -> dict[str, Any]:
        r._no_player = {"tablet-1": ("ZL-TAB-015", "no picture in 15 s")}
        return answer(name)

    r._asked = asked  # type: ignore[method-assign]
    with pytest.raises(ZlError) as e:
        r._wait_measuring()
    assert e.value.code == "ZL-TAB-015" and "tablet-1" in e.value.what
    assert said == [] and started == []


def _warming(
    data: dict[str, Any], windows: dict[str, Any] | None = None
) -> tuple[ctl.RunController, list[tuple[str, str]], list[tuple[str, str]]]:
    """A Controller whose warm-up time is up at once; heartbeats say ``data``."""
    r = ctl.RunController.__new__(ctl.RunController)
    r._rules = rules.create()
    r._plan = SimpleNamespace(warmup_max_s=-10, sender="tx")  # time is up at once
    r._watch = {"rx": SimpleNamespace(last_error=None)}  # type: ignore[dict-item]
    r._nodes = lambda: {"rx"}  # type: ignore[method-assign]
    r._node = lambda device: "rx"  # type: ignore[method-assign]
    r._windows = windows or {}
    r._asked = lambda name: {"module_data": {"iptv": data}}  # type: ignore[method-assign]
    said: list[tuple[str, str]] = []
    r._event = lambda code, level, text, device="", **d: said.append((code, text))  # type: ignore[method-assign]
    started: list[tuple[str, str]] = []

    def trigger(why: str, dev: str) -> bool:
        started.append((why, dev))
        return True

    r.router_logger = SimpleNamespace(trigger=trigger)  # type: ignore[assignment]
    return r, said, started


def test_a_warm_up_that_finished_at_the_deadline_is_not_a_failed_start() -> None:
    """2026-11-21 review: the last look found every receiver measuring, yet the start
    failed with "no stable video at <all of them>" and the Router Logger was started."""
    r, said, started = _warming({"receivers": [{"measuring": True}],
                                 "tablets": [{"id": "tablet-1", "measuring": True}]})  # fmt: skip
    r._wait_measuring()  # no error
    assert said == [] and started == []


def test_a_warm_up_under_a_sender_window_does_not_start_the_logger() -> None:
    """2026-11-21 review: a failed warm-up started the Router Logger even when the
    sender's own trouble (a dead tsp, SND-005) explained it; only the router's do."""
    r, _, started = _warming({"receivers": [{"measuring": False}]},
                             {"tx": {"sender": [[0.0, None, "ZL-SND-005"]]}})  # fmt: skip
    with pytest.raises(ZlError) as e:
        r._wait_measuring()
    assert e.value.code.endswith("RUN-009")
    assert started == []


def test_every_routers_problem_of_a_second_reaches_the_logger() -> None:
    """2026-11-21 review: after one started it, the others due in the same look were
    dropped, so its "N more problem(s) meanwhile" count was short."""
    r, got, _ = _logging_run({})
    for dev in ("tablet-1", "tablet-2", "t460-rx"):
        r._note_logger(dev, {"lost": 2}, 100.0)
    assert [d for _, d in got] == ["tablet-1"]  # the first starts it at once
    r._note_logger("tablet-1", {"lost": 0}, 100.0 + ctl.LOGGER_JUDGE_S)
    assert [d for _, d in got] == ["tablet-1", "tablet-2", "t460-rx"]  # the others counted


def test_tablets_without_multicast_start_again_primed_once() -> None:
    """2026-12-04 (R20261204-193702, user: "Retry primed"): the PC receiver was wired, the
    short multicast test reached it, so the run went multicast; the Wi-Fi tablets got
    nothing all run. Only tablets missing while a PC plays, behind a NAT, S-18 Auto: stop
    and start again primed, once. A PC without video, or a second time, does not."""
    data = {"receivers": [{"measuring": True}], "tablets": [{"id": "tablet-1", "measuring": False}]}
    r, said, logged = _warming(data)
    primed = SimpleNamespace(warmup_max_s=-10, sender="tx", tablets={"tablet-1": ("", "")},
                             primed=True)  # fmt: skip
    r._plan = SimpleNamespace(warmup_max_s=-10, sender="tx", tablets={"tablet-1": ("", "")})
    r._nat, r._primed_retried, r._wireless = True, False, {}
    stopped: list[bool] = []
    sent: list[str] = []
    base = r._rules
    r._rules = SimpleNamespace(
        probe_fallback=lambda plan, why=None: primed, heartbeat_key=base.heartbeat_key,
        measuring=base.measuring, warmup_split=base.warmup_split,
        start_steps=lambda plan: [[SimpleNamespace(device="tx", path="start")]],
    )  # fmt: skip
    r._stop_devices = lambda keep_send=False: stopped.append(keep_send)  # type: ignore[method-assign]

    def send(step: Any) -> dict[str, Any]:
        sent.append(step.device)
        return {}

    r._send = send  # type: ignore[method-assign]
    r._step_done = lambda step: None  # type: ignore[method-assign]
    with pytest.raises(ctl._RetryPrimed) as again:
        r._wait_measuring()
    assert again.value.plan is primed and again.value.missing == ["tablet-1"]
    assert logged == []  # a restart primed is not a router problem for the Router Logger
    r._no_player = {"tablet-1": ("ZL-TAB-015", "of the first try")}
    r._start_primed(again.value)  # the tablet still has none: named, the test goes on
    assert stopped == [False] and sent == ["tx"] and r._plan is primed
    assert "starting again primed" in said[0][1] and said[-1][0] == "ZL-NET-003"
    r2, _, _ = _warming({"receivers": [{"measuring": False}], "tablets": []})
    r2._plan = r._plan
    r2._nat, r2._primed_retried = True, False
    assert r2._primed_instead([], ["rx"]) is None  # a PC without video: not this case
    r._primed_retried = False
    r._on_broadcast = True
    assert r._primed_instead(["rx"], ["tablet-1"]) is None  # F18: not its sending to restart
    r._on_broadcast = False
    r._nat = False
    assert r._primed_instead(["rx"], ["tablet-1"]) is None  # no NAT: nothing to prime


def test_closing_the_controller_stops_the_logging_it_started() -> None:
    """GAP-298: Start had been pressed and nobody was left to press Stop."""
    lg, win, _, _ = _logger()
    lg.close()
    assert win.pressed == []  # nothing was started
    assert lg.trigger("lost 5", "tablet-1")
    lg.close()
    assert win.pressed == [START, STOP] and lg._halt.is_set()
    lg.close()
    assert win.pressed == [START, STOP]  # it is saving: never pressed again


def test_the_run_controllers_end_closes_it(tmp_path: Any) -> None:
    from pathlib import Path

    from controller.devices import DeviceList
    from core.events.bus import EventBus

    rc = ctl.RunController(DeviceList(tmp_path / "d.json"), tmp_path, Path("modules"), EventBus())
    rc.close()
    assert rc.router_logger._halt.is_set()
