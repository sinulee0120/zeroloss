"""IPTV sender: command lines (iptv 4.1, 4.4) and a live tsp session on 127.0.0.1."""

from __future__ import annotations

import itertools
import random
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from core.blocks import rtp_header
from core.blocks.udp_receiver import UdpReceiver, clock_ns
from core.events.bus import Event, EventBus
from core.lifecycle.state_flow import State
from core.protocol.envelope import ZlError
from modules.iptv.receiver.analyzer import StreamAnalyzer
from modules.iptv.sender.commands import (
    QUALITIES,
    new_ssrc,
    parse_rate,
    prepare_command,
    send_command,
)
from modules.iptv.sender.session import SenderConfig, SenderSession
from tests.iptv import procs

HAVE_TOOLS = bool(shutil.which("tsp") and shutil.which("ffmpeg"))
_ports = itertools.count(47100)

# ------------------------------------------------------------------ commands


def test_ssrc_keeps_channel_in_top_bits() -> None:
    rng = random.Random(1)
    values = {new_ssrc(7, rng) for _ in range(50)}
    assert {v >> 24 for v in values} == {7} and len(values) == 50
    with pytest.raises(ValueError):
        new_ssrc(0)


def test_send_command_uses_confirmed_options() -> None:
    cmd = send_command(
        "tsp", Path("ch1.ts"), "239.1.1.1", 5004, 35_000_000, 0x01ABCDEF, 16, "10.0.0.2"
    )
    text = " ".join(cmd)
    for part in (
        "-I file ch1.ts --infinite",
        "-P continuity --fix",
        "-P pcradjust --bitrate 35000000",
        "-P regulate --bitrate 35000000 --packet-burst 7",
        "-O ip 239.1.1.1:5004 --rtp --payload-type 33",
        f"--ssrc-identifier {0x01ABCDEF}",
        "--packet-burst 7 --enforce-burst --ttl 16 --local-address 10.0.0.2",
    ):
        assert part in text, part
    assert "tsfixcc" not in text


def test_prepare_command_per_quality() -> None:
    uhd = " ".join(prepare_command("ffmpeg", QUALITIES["UHD"], 2, Path("o.ts")))
    assert "libx265" in uhd and "strict-cbr=1:hrd=1" in uhd and "-muxrate 35000000" in uhd
    assert f"-b:v {int(35_000_000 * 0.88)}" in uhd and "-pat_period 0.08" in uhd
    assert "ZeroLoss CH2" in uhd and "testsrc2=size=3840x2160" in uhd
    hd = " ".join(prepare_command("ffmpeg", QUALITIES["HD"], 1, Path("o.ts"), Path("in.mp4")))
    assert "libx264" in hd and "nal-hrd=cbr" in hd and "-i in.mp4" in hd and "testsrc2" not in hd


def test_parse_rate() -> None:
    line = '* bitrate_monitor: ZLRATE{ "bitrate": 10014976, "net": 9499112, "status": "normal" }'
    assert parse_rate(line) == 10014976
    assert parse_rate("* tsp: user interrupt") is None
    assert parse_rate("ZLRATE{ broken") is None


# ------------------------------------------------------------------ live

live = pytest.mark.skipif(not HAVE_TOOLS, reason="needs ffmpeg and tsp")


@pytest.fixture(scope="module")
def hd_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if not HAVE_TOOLS:
        pytest.skip("needs ffmpeg and tsp")
    out = tmp_path_factory.mktemp("prep") / "ch1.ts"
    subprocess.run(
        prepare_command("ffmpeg", QUALITIES["HD"], 1, out, seconds=4, preset="ultrafast"),
        check=True,
        timeout=300,
    )
    return out


class Rx:
    """Unicast receiver + analyzer on a thread."""

    def __init__(self, port: int) -> None:
        self.sock = UdpReceiver(port, None, "127.0.0.1", rcvbuf_bytes=4 << 20)
        self.a = StreamAnalyzer(1, clock_ns(), playback=False)
        self.ssrcs: set[int] = set()
        self.records: list[dict[str, Any]] = []
        self.halt = threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self) -> None:
        nxt = time.monotonic() + 1
        while not self.halt.is_set():
            p = self.sock.receive(0.05)
            if p:
                h = rtp_header.parse(p.data)
                if h:
                    self.ssrcs.add(h.ssrc)
                self.a.on_datagram(p.data, p.arrival_ns)
            if time.monotonic() >= nxt:
                nxt += 1
                rec = self.a.second(clock_ns())
                if rec:
                    self.records.append(rec)

    def close(self) -> None:
        self.halt.set()
        self.t.join()
        self.sock.close()


def tsp_pids() -> set[int]:
    return procs.pids("tsp")


def state(s: SenderSession) -> State:
    """Read fresh: the watch thread changes it."""
    return s.flow.state


def cfg(file: Path, port: int, **kw: Any) -> SenderConfig:
    return SenderConfig(1, file, "127.0.0.1", port, 10_000_000, ttl=1, **kw)


@live
def test_send_receive_clean(hd_file: Path, tmp_path: Path) -> None:
    port = next(_ports)
    rx = Rx(port)
    s = SenderSession(cfg(hd_file, port), tmp_path, EventBus())
    try:
        s.start()
        assert s.flow.state is State.RUNNING
        assert s.last_rate is not None and abs(s.last_rate - 10_000_000) < 100_000
        time.sleep(9)  # loops the 4 s file twice
        s.stop()
    finally:
        rx.close()
    assert state(s) is State.IDLE
    assert rx.a.measuring
    assert sum(r["lost"] for r in rx.records) == 0
    assert sum(r["p1"] for r in rx.records) == 0  # loop seams included
    assert {x >> 24 for x in rx.ssrcs} == {1}
    assert s._runner is not None and s._runner.pid not in tsp_pids()


def test_missing_file_is_snd001(tmp_path: Path) -> None:
    s = SenderSession(cfg(tmp_path / "none.ts", 1), tmp_path, EventBus())
    with pytest.raises(ZlError) as e:
        s.start()
    assert e.value.code == "ZL-SND-001" and s.flow.state is State.IDLE


@live
def test_not_stable_in_time_rolls_back(hd_file: Path, tmp_path: Path) -> None:
    got: list[Event] = []
    bus = EventBus()
    bus.subscribe(got.append)
    s = SenderSession(cfg(hd_file, next(_ports), start_limit_s=1.5), tmp_path, bus)
    with pytest.raises(ZlError) as e:
        s.start()
    assert e.value.code == "ZL-SND-019"
    assert s.flow.state is State.IDLE
    assert s._runner is not None and s._runner.pid not in tsp_pids()
    assert any(x.code == "ZL-SND-019" for x in got)


@live
def test_tsp_death_restarts_once_then_fault(hd_file: Path, tmp_path: Path) -> None:
    got: list[Event] = []
    bus = EventBus()
    bus.subscribe(got.append)
    s = SenderSession(cfg(hd_file, next(_ports)), tmp_path, bus)
    s.start()
    first = s._runner.pid  # type: ignore[union-attr]
    assert first is not None
    procs.kill(first)
    end = time.monotonic() + 20
    while (s.restarts == 0 or s._runner.pid == first) and time.monotonic() < end:  # type: ignore[union-attr]
        time.sleep(0.2)
    assert s.restarts == 1 and state(s) is State.RUNNING
    second = s._runner.pid  # type: ignore[union-attr]
    assert second is not None
    procs.kill(second)
    end = time.monotonic() + 10
    while state(s) is not State.FAULT and time.monotonic() < end:
        time.sleep(0.2)
    assert state(s) is State.FAULT
    assert [x.code for x in got].count("ZL-SND-005") == 2, [(x.code, x.text) for x in got]
    s.stop()
    assert s.flow.state is State.IDLE


def test_the_pace_log_is_closed_when_the_pacer_stops(tmp_path: Path) -> None:
    """2026-11-21 review: the pace log stayed open, so on Windows the restart could not
    delete it for the new log (WinError 32) and the tsp restart failed."""
    from modules.iptv.sender.session import _PaceLog

    s = SenderSession(cfg(tmp_path / "ch1.ts", 1), tmp_path, EventBus())
    log = tmp_path / "pace_ch1.log"
    log.write_bytes(b'{"pace": {"listening": 1}}\n')
    s._pace_log = _PaceLog(log)
    assert s._pace_log.new() == []  # it is open now
    assert s._stop_pacer()
    log.unlink()  # what the restart's _start_pacer does; Windows refused it before
    assert not log.exists()


class _BrokenLog:
    def new_rates(self) -> list[int]:
        raise OSError("the log went away")

    def close(self) -> None:
        return


class _Running:
    exit_code = None

    def poll(self) -> Any:
        return None


def test_an_unexpected_error_in_the_watch_is_said_once_and_it_goes_on(tmp_path: Path) -> None:
    """09 SND-027 (2026-11-21 review): the watch thread ended silently on any error that
    was not a ZlError; a later tsp death was then neither restarted nor told. Now it is
    said once and the watch goes on; the sending is left as it is (as on Linux before)."""
    got: list[Event] = []
    bus = EventBus()
    bus.subscribe(got.append)
    s = SenderSession(cfg(tmp_path / "ch1.ts", 1), tmp_path, bus)
    s.flow.move(State.STARTING)
    s.flow.move(State.RUNNING)
    s._runner, s._log = _Running(), _BrokenLog()  # type: ignore[assignment]
    t = threading.Thread(target=s._watch_loop, daemon=True)
    t.start()
    time.sleep(3.5)  # three looks, each failing
    assert t.is_alive() and state(s) is State.RUNNING
    s._halt.set()
    t.join(3)
    assert not t.is_alive()
    assert [x.code for x in got if x.code == "ZL-SND-027"] == ["ZL-SND-027"]


class _Rates:
    def __init__(self, *rates: list[int]) -> None:
        self.rates = list(rates)

    def new_rates(self) -> list[int]:
        return self.rates.pop(0) if self.rates else []

    def close(self) -> None:
        return


def test_a_slow_second_is_cleared_when_the_rate_is_right_again(tmp_path: Path) -> None:
    """2026-11-27 R20261127-011120: one slow second (34.5 of 35 Mb/s) stayed on the
    Problems board for the rest of the test and the report said "open at the end"."""
    from controller.problems import ProblemBoard

    got: list[Event] = []
    board = ProblemBoard()
    bus = EventBus()
    bus.subscribe(got.append)
    bus.subscribe(board)
    s = SenderSession(cfg(tmp_path / "ch1.ts", 1), tmp_path, bus)
    log = _Rates([10_000_000], [9_850_000], [9_860_000], [10_000_000], [10_000_000])
    s._runner, s._log = _Running(), log  # type: ignore[assignment]
    s._watch_pace = s._watch_shaper = lambda: None  # type: ignore[method-assign]
    for _ in range(5):
        assert s._watch_once()
    codes = [x.code for x in got]
    assert codes == ["ZL-SND-017", "ZL-SND-017", "ZL-INFO"]  # said once it is over
    assert got[-1].data["clears"] == ["ZL-SND-016", "ZL-SND-017"]
    row = next(p for p in board.snapshot()["problems"] if p["code"] == "ZL-SND-017")
    assert not row["active"] and row["count"] == 2


def test_a_slow_second_the_next_one_makes_up_is_the_monitors_window(tmp_path: Path) -> None:
    """2026-12-10 (R20261205-144516 CH2): 34.56 then 35.23 of 35.00 Mb/s while every
    receiver got its usual count; one SND-017 made the report say "Sending fell behind
    for a moment". tsp's monitor counts its own 1-second window; the pacer sends evenly."""
    got: list[Event] = []
    bus = EventBus()
    bus.subscribe(got.append)
    s = SenderSession(cfg(tmp_path / "ch1.ts", 1), tmp_path, bus)
    log = _Rates([10_000_000], [9_874_000], [10_066_000], [10_000_000])
    s._runner, s._log = _Running(), log  # type: ignore[assignment]
    s._watch_pace = s._watch_shaper = lambda: None  # type: ignore[method-assign]
    for _ in range(4):
        assert s._watch_once()
    assert got == []
    log.rates = [[9_850_000], [10_000_000]]  # not made up: told a second late
    for _ in range(2):
        assert s._watch_once()
    assert [x.code for x in got] == ["ZL-SND-017", "ZL-INFO"]
    assert "9.85 of 10.00 Mbps" in got[0].text


@live
@settings(max_examples=4, deadline=None)
@given(ops=st.lists(st.sampled_from(["start", "stop", "wait"]), max_size=6))
def test_monkey_start_stop(
    hd_file: Path, tmp_path_factory: pytest.TempPathFactory, ops: list[str]
) -> None:
    """Invariants: refused commands change nothing; after cleanup no tsp is left."""
    s = SenderSession(cfg(hd_file, next(_ports)), tmp_path_factory.mktemp("m"), EventBus())
    for op in ops:
        before = s.flow.state
        if op == "wait":
            time.sleep(0.5)
            continue
        try:
            s.start() if op == "start" else s.stop()
        except ZlError:
            assert s.flow.state is before
    if s.flow.state in (State.RUNNING, State.FAULT):
        s.stop()
    assert s.flow.state is State.IDLE
    assert s._runner is None or s._runner.pid not in tsp_pids()


def test_uhd_is_made_with_the_fastest_x265_preset() -> None:
    """2026-10-24: a 10-minute UHD clip took the ProBook two hours at "veryfast"."""
    from pathlib import Path

    from modules.iptv.sender.commands import QUALITIES, prepare_command

    uhd = prepare_command("ffmpeg", QUALITIES["UHD"], 1, Path("o.ts"), seconds=1)
    hd = prepare_command("ffmpeg", QUALITIES["HD"], 1, Path("o.ts"), seconds=1)
    assert uhd[uhd.index("-preset") + 1] == "ultrafast"
    assert hd[hd.index("-preset") + 1] == "veryfast"
    assert "strict-cbr=1:hrd=1:aq-mode=2:log-level=error" in uhd  # still forced


def test_a_primed_flows_events_say_whose_flow(tmp_path: Path) -> None:
    """2026-11-27: "CH1 sending fell behind" did not say which receiver's flow."""
    from dataclasses import replace

    got: list[Event] = []
    bus = EventBus()
    bus.subscribe(got.append)
    c = replace(cfg(tmp_path / "ch1.ts", 1), slot=1, label="flow 0 slot 1")
    SenderSession(c, tmp_path, bus)._event("ZL-SND-025", "warn", "CH1 sending fell behind")
    assert got[-1].text == "CH1 flow 0 slot 1 sending fell behind"
    assert got[-1].data["ch"] == 1 and got[-1].data["slot"] == 1
    SenderSession(cfg(tmp_path / "ch1.ts", 1), tmp_path, bus)._event("ZL-SND-025", "warn", "CH1 x")
    assert got[-1].text == "CH1 x" and "slot" not in got[-1].data  # multicast: the channel's


def test_a_late_second_is_cleared_when_the_pacing_is_on_time_again(tmp_path: Path) -> None:
    """2026-11-27 R20261127-112905: SND-025 at 6394 s (86 ms late, 27 not sent) stayed
    on the Problems board and the report said "open at the end"."""
    from controller.problems import ProblemBoard

    board = ProblemBoard()
    bus = EventBus()
    bus.subscribe(board)
    s = SenderSession(cfg(tmp_path / "ch1.ts", 1), tmp_path, bus)

    class Pace:
        def __init__(self) -> None:
            self.lines = [[{"late_us": 86_000, "dropped": 27}], [{"late_us": 300, "dropped": 0}]]

        def new(self) -> list[dict[str, int]]:
            return self.lines.pop(0) if self.lines else []

    s._pace_log = Pace()  # type: ignore[assignment]
    s._watch_pace()
    row = next(p for p in board.snapshot()["problems"] if p["code"] == "ZL-SND-025")
    assert row["active"]
    s._watch_pace()
    row = next(p for p in board.snapshot()["problems"] if p["code"] == "ZL-SND-025")
    assert not row["active"]
