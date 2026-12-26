"""Test-wide settings.

- Players run without a window or sound (iptv 3.2, tests only).
- Nodes never start the ISP role by themselves (tests use their own fake NICs), never
  turn this PC's time sync off and never take its Wi-Fi down.
- A test Controller never opens the real results web port 10993 (2026-10-09: a test
  run held it while the real Controller started, so its live page stayed closed).
- A node that does not answer is never searched from this PC's real addresses
  (source_pick, GAP-153): a test passes its own address list.
- At the end of the whole session no program started by ZeroLoss may still run
  (12 4-3, 20 GAP-48): any live process carrying the run token fails the session.
  Only **this test session's** programs count (they inherit ``SESSION_ENV``): a real
  ZeroLoss service running on the same PC (the lab dev PC is also a receiver node,
  2026-09-26) is not the tests' leftover (G-18: the checker picks its target exactly).
"""

import os
import sys
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

os.environ.setdefault("ZEROLOSS_PLAYER_HEADLESS", "1")
os.environ["ZEROLOSS_WAN_AUTO"] = "0"  # no test node touches this PC's real NICs (07 3.2 B)
os.environ["ZEROLOSS_NO_ROUTE_CHANGES"] = "1"  # tests never change this PC's routes
# nor its time sync or Wi-Fi, also in the frozen nodes they start (GAP-257: they turned the
# T460's NTP off through polkit); the guards' own tests clear it
os.environ["ZEROLOSS_KEEP_PC_SETTINGS"] = "1"
os.environ["ZEROLOSS_IDLE_WATCH"] = "0"  # no test Controller asks devices by itself (GAP-153)
SESSION_ENV = "ZEROLOSS_TEST_SESSION"
os.environ[SESSION_ENV] = uuid.uuid4().hex  # inherited by every program the tests start


@pytest.fixture(scope="session", autouse=True)
def no_real_web_port() -> Iterator[None]:
    from controller.service import ControllerService

    init = ControllerService.__init__
    before = init.__defaults__
    assert before is not None and before[-1] == 10993
    init.__defaults__ = (*before[:-1], 0)  # any free port
    yield
    init.__defaults__ = before


def _no_os_change(argv: list[str]) -> tuple[int, str]:
    return 1, "tests never change this PC's settings"


@pytest.fixture(scope="session", autouse=True)
def no_real_time_sync_or_wifi() -> Iterator[None]:
    """A node built by a test never turns this PC's time sync off (2026-12-12, receiverPC:
    a test node held the T460's NTP off through polkit and a failed test never put it
    back -- the clock ran 6.6 s off) and never takes its Wi-Fi down (GAP-253). Their own
    tests pass their own ``run``."""
    from core.blocks.spare_wifi import SpareWifi
    from core.blocks.time_sync import TimeSyncGuard

    kept = []
    for cls in (TimeSyncGuard, SpareWifi):
        before = cls.__init__.__defaults__
        assert before is not None and callable(before[0])
        cls.__init__.__defaults__ = (_no_os_change, *before[1:])
        kept.append((cls, before))
    yield
    for cls, before in kept:
        cls.__init__.__defaults__ = before


@pytest.fixture(scope="session", autouse=True)
def no_real_memory_or_programs() -> Iterator[None]:
    """A node built by a test does not judge the PC that runs it (SYS-001, RCV-013): little
    free memory or a Wireshark left open there would make its boxes yellow or stop its test.
    Tests of the two pass their own readings."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("core.node.mem_free_pct", lambda: 50.0)
        patch.setattr("core.node.program_names", set)
        yield


def _no_real_adb(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    if list(argv[1:2]) == ["devices"]:
        return 0, "List of devices attached\n"  # no tablets on a test node
    return 1, "tests never use this PC's adb"


@pytest.fixture(scope="session", autouse=True)
def no_real_adb() -> Iterator[None]:
    """A node built by a test never runs this PC's adb (2026-12-17, receiverPC: after the
    suite the T460's adb server belonged to the test user, started during the run, and the
    node's tablet calls went through it). Tests of adb itself pass their own runner."""
    from core.blocks.adb import Adb

    before = Adb.__init__.__defaults__
    assert before is not None and callable(before[0])
    Adb.__init__.__defaults__ = (_no_real_adb, *before[1:])
    yield
    Adb.__init__.__defaults__ = before


@pytest.fixture(autouse=True)
def no_real_video_folder(monkeypatch: pytest.MonkeyPatch,
                         tmp_path_factory: pytest.TempPathFactory) -> None:  # fmt: skip
    """A node's Windows default video folder (the C: drive's ZeroLoss Media, GAP-195): tests never
    make it on the PC that runs them. Every node keeps its videos in its own ``<data>/media``
    as on Ubuntu, where the tests put them (tests/iptv/test_videos.py checks the real rule)."""
    from modules.iptv.sender import videos

    monkeypatch.setattr(videos, "WINDOWS_DEFAULT", tmp_path_factory.mktemp("Media"))
    monkeypatch.setattr(videos, "default_folder",
                        lambda data_dir, platform="": Path(data_dir) / "media")  # fmt: skip


@pytest.fixture(autouse=True)
def no_router_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test run never asks the PC's real networks for the router's UPnP description
    (controller/dut_info.py; tests/controller/test_dut_info.py checks it with fakes)."""
    import controller.run

    monkeypatch.setattr(controller.run, "dut_info", lambda hosts: None)


@pytest.fixture(autouse=True)
def no_real_source_search(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from core.protocol import source_pick

    source_pick.reset()
    monkeypatch.setattr(source_pick, "local_addresses", lambda: [])
    yield
    source_pick.reset()


def _ours_alive() -> list[str]:
    if not sys.platform.startswith("linux"):
        return []  # Windows relies on the Job Object (V18)
    from core.blocks.process_runner import TOKEN_ENV

    found = []
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) == os.getpid():
            continue
        try:
            with open(f"/proc/{d}/environ", "rb") as f:
                env = f.read()
            mine = f"{SESSION_ENV}={os.environ[SESSION_ENV]}".encode()
            if TOKEN_ENV.encode() + b"=" not in env or mine not in env.split(b"\0"):
                continue
            with open(f"/proc/{d}/stat") as f:
                if f.read().split(")")[-1].split()[0] == "Z":
                    continue
            with open(f"/proc/{d}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace")
            found.append(f"{d}: {cmd[:120]}")
        except OSError:
            continue
    return found


@pytest.fixture(scope="session", autouse=True)
def no_program_outlives_the_tests() -> Iterator[None]:
    yield
    left = _ours_alive()
    assert not left, "programs started by ZeroLoss are still running:\n" + "\n".join(left)
