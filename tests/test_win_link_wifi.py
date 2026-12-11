"""The Wi-Fi of a Windows card every second (core/blocks/win_link_wifi.py, 2026-11-28)."""

from __future__ import annotations

import sys
from typing import Any

import pytest

import core.blocks.win_link_wifi as wl
from core.blocks.link_monitor import Wifi, read_links


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_channel_and_rssi_each_second_the_connection_every_10_s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The current connection costs 12 ms (measured), channel and RSSI 0.1 ms."""
    clock = Clock()
    r = wl.LinkWifi(clock)
    chan, rssi, full = [36], [-57], []

    def query(api: Any, handle: Any, it: Any, opcode: int, kind: Any) -> Any:
        v = {wl.CHANNEL_NUMBER: chan[0], wl.RSSI: rssi[0]}[opcode]
        return kind(v)

    def connection(api: Any, handle: Any, it: Any, channel: int | None) -> Wifi:
        full.append(clock.t)
        return Wifi(bssid="02:00:00:00:00:01", band="5GHz", channel=channel, rx_mbps=1729.0)

    monkeypatch.setattr(wl, "_query", query)
    monkeypatch.setattr(r, "_connection", connection)
    it = type("It", (), {"desc": "card"})()
    seen = []
    for t in range(25):
        clock.t = float(t)
        rssi[0] = -50 - t
        if t == 13:
            chan[0] = 149  # the router moved: read the connection again at once
        w = r._card(None, None, it)
        assert w is not None
        seen.append((w.channel, w.rssi_dbm))
    assert full == [0.0, 10.0, 13.0, 23.0]
    assert seen[5] == (36, -55.0) and seen[13] == (149, -63.0)


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows Wi-Fi API")
def test_a_connected_card_on_this_pc_says_its_wifi() -> None:
    links = [x for x in read_links() if x.wireless and x.up]
    if not links:
        pytest.skip("no connected Wi-Fi card on this PC")
    w = links[0].wifi
    assert w is not None and w.channel and w.rssi_dbm is not None and -100 < w.rssi_dbm < 0
    assert w.bssid and len(w.bssid) == 17 and w.band in ("2.4GHz", "5GHz", "6GHz", None)


def test_a_missed_read_is_not_a_wifi_change() -> None:
    """2026-12-03: the Controller PC's Wi-Fi raised NET-016 "channel None -> 36" six times;
    a value one reading lacks is unknown, not a change. A real move still counts."""
    from core.blocks.link_monitor import Link, LinkWatch

    def link(channel: int | None, bssid: str | None = "02:00:00:00:00:01") -> Link:
        return Link(nic="Wi-Fi", ip="192.168.0.10", up=True, link_mbps=None, duplex=None,
                    carrier_changes=None, wireless=True,
                    wifi=Wifi(bssid=bssid, band="5GHz", channel=channel))  # fmt: skip

    watch = LinkWatch()
    assert watch.update([link(36)]) == []
    assert watch.update([link(None)]) == []  # the channel read missed
    assert watch.update([link(36)]) == []  # and came back: nothing changed
    assert watch.update([link(36, bssid=None)]) == []
    assert [c.kind for c in watch.update([link(149)])] == ["wifi"]
    assert [c.kind for c in watch.update([link(149, "02:00:00:00:00:02")])] == ["roam"]


def test_a_wifi_change_says_only_what_changed() -> None:
    """2026-12-04: "Wi-Fi Wi-Fi changed: channel 36 -> 1, None -> None MHz, 5GHz -> 2.4GHz"."""
    from core.blocks.link_monitor import Change, Link
    from core.node import link_event

    def link(channel: int, band: str) -> Link:
        return Link(nic="Wi-Fi", ip=None, up=True, link_mbps=None, duplex=None,
                    carrier_changes=None, wireless=True,
                    wifi=Wifi(bssid="02:00:00:00:00:01", band=band, channel=channel))  # fmt: skip

    ev = link_event(Change("Wi-Fi", "wifi", link(36, "5GHz"), link(1, "2.4GHz")))
    assert ev.text == "Wi-Fi changed: channel 36 -> 1, band 5GHz -> 2.4GHz"
    b = link(36, "5GHz")
    b = Link(**{**b.__dict__, "nic": "wlp4s0"})
    ev = link_event(Change("wlp4s0", "wifi", b, Link(**{**b.__dict__, "wifi": Wifi(
        bssid="02:00:00:00:00:01", band="5GHz", channel=149)})))  # fmt: skip
    assert ev.text == "wlp4s0 Wi-Fi changed: channel 36 -> 149"
