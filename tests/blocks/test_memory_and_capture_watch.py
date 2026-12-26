"""SYS-001 and RCV-013: when each is said and when it is over (09, 20 GAP-318)."""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from core.blocks.capture_watch import CaptureWatch
from core.blocks.memory_watch import MemoryWatch


def minute(w: MemoryWatch, start: float, readings: Sequence[float | None]) -> list[str]:
    """One minute of readings, evenly spread; what the watch said."""
    step = 60.0 / len(readings)
    said = [w.update(r, start + i * step) for i, r in enumerate(readings)]
    return [s for s in said if s]


def test_low_stop_and_back_by_the_middle_reading_of_each_minute() -> None:
    w = MemoryWatch()
    assert w.update(50.0, 0.0) is None  # the first minute begins
    assert minute(w, 1.0, [50.0] * 60) == []
    assert minute(w, 61.0, [14.0] * 60) == ["low"] and w.free_pct == 14.0
    assert minute(w, 121.0, [14.9] * 60) == []  # still low: said once
    assert minute(w, 181.0, [15.0] * 60) == ["ok"]  # 15% itself is enough (09 "미만")
    assert minute(w, 241.0, [4.9] * 60) == ["stop"]
    assert minute(w, 301.0, [5.0] * 60) == ["low"]


def test_a_moment_without_memory_never_ends_a_test() -> None:
    """A 100-hour test must not stop for a few seconds of a program starting."""
    w = MemoryWatch()
    w.update(40.0, 0.0)
    for m in range(200):
        dip = [2.0] * 20 + [40.0] * 40
        random.Random(m).shuffle(dip)
        assert minute(w, 1.0 + 60 * m, dip) == []


def test_readings_the_pc_cannot_give_change_nothing() -> None:
    w = MemoryWatch()
    w.update(None, 0.0)
    assert minute(w, 1.0, [None] * 60) == [] and w.level == "ok"
    assert minute(w, 61.0, [*[None] * 59, 10.0]) == ["low"]  # the one reading there was
    assert minute(w, 121.0, [None] * 60) == [] and w.level == "low"


def test_the_end_of_the_test_ends_a_low_memory_and_forgets_its_readings() -> None:
    w = MemoryWatch()
    assert w.reset() is None
    w.update(10.0, 0.0)
    assert w.update(10.0, 60.0) == "low" and w.reset() == "ok" and w.reset() is None
    w.update(3.0, 100.0)  # the next test: judged after its own first minute
    assert w.update(3.0, 130.0) is None
    w.reset()
    assert w.update(50.0, 161.0) is None and w.update(50.0, 221.0) is None and w.level == "ok"


def test_a_capture_program_is_said_at_once_then_once_a_minute() -> None:
    now = {"names": {"bash", "tsp", "ffmpeg"}}
    looks: list[int] = []

    def names() -> set[str]:
        looks.append(1)
        return set(now["names"])

    w = CaptureWatch(names)
    assert w.update(1000.0) is None and len(looks) == 1  # looked at the test's start
    now["names"] |= {"wireshark"}
    assert w.update(1030.0) is None and len(looks) == 1  # not every second (G-10)
    assert w.update(1060.0) == "start" and w.running == ["wireshark"]
    assert w.update(1120.0) is None  # still the same one
    now["names"] |= {"dumpcap"}
    assert w.update(1180.0) == "start" and w.running == ["dumpcap", "wireshark"]  # one more
    now["names"] -= {"wireshark"}
    assert w.update(1240.0) is None and w.running == ["dumpcap"]  # one still runs
    now["names"] -= {"dumpcap"}
    assert w.update(1300.0) == "end" and w.running == []
    assert w.update(1360.0) is None


def test_the_next_test_looks_at_once_again() -> None:
    w = CaptureWatch(lambda: {"tcpdump"})
    assert w.update(50.0) == "start" and w.reset() == "end" and w.reset() is None
    assert w.update(51.0) == "start"


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="Windows and Linux only")
def test_a_real_program_of_that_name_is_found(tmp_path: Path) -> None:
    """The name as this PC's own system gives it, not as a test's /proc does."""
    if sys.platform == "win32":  # a harmless program under that name
        exe = tmp_path / "Tcpdump.exe"
        shutil.copy(Path(os.environ["SYSTEMROOT"]) / "System32" / "PING.EXE", exe)
        argv = [str(exe), "-n", "30", "127.0.0.1"]
    else:
        name = "open('/proc/self/comm', 'w').write('tcpdump'); import time; time.sleep(30)"
        argv = [sys.executable, "-c", name]
    w = CaptureWatch(every_s=0.0)  # looks every time
    w.update(0.0)
    if "tcpdump" in w.running:
        pytest.skip("a real tcpdump runs on this PC")
    child = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 5
        while "tcpdump" not in w.running and time.monotonic() < end:
            said = w.update(time.monotonic())
        assert said == "start" and "tcpdump" in w.running
    finally:
        child.kill()
        child.wait(5)
    assert w.update(time.monotonic()) in ("end", None) and "tcpdump" not in w.running


def test_random_programs_open_and_close_in_turn() -> None:
    """Whatever starts and stops: "end" only when none is left, and only after a "start"."""
    rnd = random.Random(318)
    have: set[str] = set()
    w = CaptureWatch(lambda: have | {"bash"})
    opened = False
    for i in range(2000):
        have ^= {rnd.choice(("wireshark", "dumpcap", "tshark", "tcpdump"))}
        said = w.update(60.0 * i)
        assert said in ("start", "end", None)
        if said == "end":
            assert opened and not have
        opened = bool(have)
        assert w.running == sorted(have)
