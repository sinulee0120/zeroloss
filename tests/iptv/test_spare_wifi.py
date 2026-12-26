"""GAP-253: the sender PC's spare Wi-Fi down while it sends, back on after (2026-12-12 user:
"앱이 끄고 켜게해"; R20261212-093722: its ath9k reset for 17 s and held up all sending)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.blocks.spare_wifi import SpareWifi, spare_cards


@pytest.fixture(autouse=True)
def guard_tested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZEROLOSS_KEEP_PC_SETTINGS", raising=False)  # this guard is tested


LINKS = [
    {"nic": "enp37s0", "ip": "100.64.0.1", "up": True, "link_mbps": 1000, "duplex": "full"},
    {"nic": "wlo1", "ip": "192.168.0.27", "up": True, "wifi": None},  # reading failed
    {"nic": "wlx0", "ip": None, "up": False, "wifi": None},  # not connected: left
    {"nic": "wlp4s0", "ip": "10.0.0.5", "up": True, "wifi": {"band": "5GHz"}},
]


def test_only_wireless_cards_with_an_address_not_kept_are_spare() -> None:
    assert spare_cards(LINKS, ["100.64.0.1"]) == ["wlo1", "wlp4s0"]
    assert spare_cards(LINKS, ["100.64.0.1", "10.0.0.5"]) == ["wlo1"]  # the test's Wi-Fi


def test_written_down_before_it_is_touched_and_only_those_come_back(tmp_path: Path) -> None:
    custody = tmp_path / "spare-wifi.json"
    calls: list[list[str]] = []

    def run(argv: list[str]) -> tuple[int, str]:
        assert argv[-1] != "down" or json.loads(custody.read_text())["cards"]  # record first
        calls.append(argv)
        return 0, ""

    guard = SpareWifi(custody, run, platform="linux")
    assert guard.off(["wlo1"]) == {"wlo1": "off"}
    assert calls == [["ip", "link", "set", "dev", "wlo1", "down"]]
    assert guard.off(["wlo1"]) == {}  # a second channel: nothing again
    # a crash: a new guard (node start) brings back what the record says
    again = SpareWifi(custody, run, platform="linux")
    assert again.restore_all() == {"wlo1": "on"} and not custody.exists()
    assert calls[-1] == ["ip", "link", "set", "dev", "wlo1", "up"]
    assert again.restore_all() == {}  # nothing taken down: nothing touched
    assert len(calls) == 2


def test_a_card_that_failed_stays_written_down(tmp_path: Path) -> None:
    custody = tmp_path / "spare-wifi.json"
    answers = iter([(0, ""), (2, "RTNETLINK answers: Operation not permitted"), (0, "")])
    guard = SpareWifi(custody, lambda argv: next(answers), platform="linux")
    guard.off(["wlo1"])
    assert guard.restore_all() == {"wlo1": "RTNETLINK answers: Operation not permitted"}
    assert guard.held() == ["wlo1"]  # Reset All tries again
    assert guard.restore_all() == {"wlo1": "on"} and guard.held() == []
    # a card that could not be taken down is not written down
    nope = SpareWifi(tmp_path / "b.json", lambda argv: (1, "no"), platform="linux")
    assert nope.off(["wlo1"]) == {"wlo1": "no"} and nope.held() == []
    # one unplugged meanwhile is not looked for again
    gone = SpareWifi(tmp_path / "c.json", lambda argv: (0, ""), platform="linux")
    gone.off(["wlx1"])
    gone.run = lambda argv: (1, 'Cannot find device "wlx1"')
    assert gone.restore_all() == {"wlx1": 'Cannot find device "wlx1"'} and gone.held() == []


def test_a_full_disk_never_forgets_a_card_that_is_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-298: the record was emptied first and then not written: the card stayed down."""
    custody = tmp_path / "spare-wifi.json"
    guard = SpareWifi(custody, lambda argv: (0, ""), platform="linux")
    guard.off(["wlo1"])
    real = Path.write_text

    def full(self: Path, text: str, *a: Any, **k: Any) -> int:
        real(self, "", *a, **k)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", full)
    assert "cannot keep the record" in guard.off(["wlx1"])["wlx1"]
    assert guard.held() == ["wlo1"]
    assert guard.restore_all() == {"wlo1": "on"} and guard.held() == []


def _recorder(calls: list[list[str]]) -> Any:
    def run(argv: list[str]) -> tuple[int, str]:
        calls.append(argv)
        return 0, ""

    return run


def test_windows_uses_netsh(tmp_path: Path) -> None:
    calls: list[list[str]] = []
    guard = SpareWifi(tmp_path / "w.json", _recorder(calls), platform="win32")  # fmt: skip
    guard.off(["Wi-Fi"])
    guard.restore_all()
    assert calls == [
        ["netsh", "interface", "set", "interface", "name=Wi-Fi", "admin=disabled"],
        ["netsh", "interface", "set", "interface", "name=Wi-Fi", "admin=enabled"],
    ]


def test_the_sender_turns_it_off_when_it_sends_and_on_when_the_last_channel_stops(
    tmp_path: Path,
) -> None:
    from modules.iptv.module import IptvModule

    said: list[tuple[str, str]] = []
    calls: list[list[str]] = []
    m: Any = object.__new__(IptvModule)
    m.node = SimpleNamespace(links=LINKS, bus=SimpleNamespace(
        publish=lambda e: said.append((e.code, e.text))))  # fmt: skip
    m.spare = SpareWifi(tmp_path / "s.json", _recorder(calls), platform="linux")  # fmt: skip
    m._spare_off(["100.64.0.1", "10.0.0.5"])
    assert calls == [["ip", "link", "set", "dev", "wlo1", "down"]]
    assert said[-1][0] == "ZL-INFO" and "Wi-Fi wlo1 turned off" in said[-1][1]
    assert m._spare_back() == {"wlo1": "on"} and "Wi-Fi wlo1 back on" in said[-1][1]
    # cannot: NET-025 (its popup asks the person), and not back: NET-024 with the command
    m.spare = SpareWifi(tmp_path / "t.json", lambda a: (1, "denied"), platform="linux")
    m._spare_off(["100.64.0.1", "10.0.0.5"])
    assert said[-1][0] == "ZL-NET-025" and "could not be turned off (denied)" in said[-1][1]
    m.spare._write(["wlo1"])
    m._spare_back()
    assert said[-1][0] == "ZL-NET-024" and "ip link set dev wlo1 up" in said[-1][1]
