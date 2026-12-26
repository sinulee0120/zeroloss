"""modules/iptv/receiver/tablet.py with a fake tablet: its records are written and
summarized like a PC receiver's, from the first second with packets and the PAT."""

from __future__ import annotations

import dataclasses
import json
import math
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest

from core.blocks.tablets import TabletError
from core.events.bus import Event, EventBus
from core.protocol.envelope import ZlError
from core.records.jsonl import read_jsonl
from modules.iptv.receiver.tablet import HeldWifi, TabletConfig, TabletReceiver

AP1, AP2 = "02:00:5e:00:00:01", "02:00:5e:00:00:02"


class FakeTablets:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        self.records: list[dict[str, Any]] = []
        self.away = False
        self.refuse = False
        self.started_app = 0
        self.paused: list[str] = []
        self.in_front = True
        self.counters: dict[str, int] = {"hd": 0, "nd": 0, "ne": 0, "ue": 5, "ub": 5}
        self.ssid: str | None = "TV"
        self.no_recorder = False
        self.recorded: list[int] = []
        self.held: list[str] = []
        self.rejoined: list[tuple[str, str, str]] = []
        self.app_alive = True  # TAB-003: the app's process (pidof)
        self.adb_gone = False  # the tablet itself is not reached (TAB-001)
        self.tapped: list[str] = []  # GAP-242: networks tapped in Settings

    def app_uids(self, serial: str) -> set[int]:
        return {10123}

    ap = AP1

    def wifi_status(self, serial: str) -> dict[str, Any]:
        return {"std": "11ax", "freq": 5745, "rx_mbps": 1201, "ssid": self.ssid, "bssid": self.ap}

    def random_mac(self, serial: str) -> bool:
        return False  # on its network with its own MAC (TAB-020)

    last: str | None = None  # GAP-242: the network of its last test
    tap_joins = False

    def last_wifi(self, serial: str) -> str | None:
        return self.last

    def tap_saved(self, serial: str, ssid: str) -> dict[str, Any]:
        self.tapped.append(ssid)
        if self.tap_joins:
            self.ssid = ssid
            return {"joined": True, "ssid": ssid, "ip": "10.0.0.5"}
        return {"joined": False, "why": "it was not in the Wi-Fi list on the screen"}

    def clear_leftovers(self, serial: str) -> None:
        self.cleared = True

    def screen_record(self, serial: str, out: Path, seconds: int) -> None:
        if self.no_recorder:
            raise TabletError("record the screen", "screenrecord: not found")
        self.recorded.append(seconds)
        out.write_bytes(b"mp4 of the screen")

    def log_slice(self, serial: str, out: Path) -> None:
        if self.away:
            raise TabletError("read the tablet's log", "not answering")
        out.write_text("# tablet clock 1 s, this PC 1 s\nWifiClientModeImpl: rx\n")

    def screenshot(self, serial: str, out: Path) -> None:
        if self.away:
            raise TabletError("take a screenshot", "not answering")
        out.write_bytes(b"PNG fake screen")

    def hold_wifi(self, serial: str, ssid: str) -> list[str]:
        self.held.append(ssid)
        return ["ipreach disconnect off"]

    def release_wifi(self, serial: str | None = None) -> list[dict[str, Any]]:
        out = [{"what": f"{serial} ipreach disconnect", "ok": True, "detail": "put back"}]
        self.held = []
        return out

    def rejoin(self, serial: str, ssid: str, security: str, password: str) -> dict[str, Any]:
        self.rejoined.append((ssid, security, password))
        self.ssid = ssid
        return {"joined": True}

    def net_counters(self, serial: str, port: int, uids: set[int]) -> dict[str, int]:
        if self.away:
            raise TabletError("read the receive counters", "not answering")
        return dict(self.counters)

    def pause_timer_scans(self, serial: str) -> list[str]:
        self.paused = ["com.samsung.android.mcfds"]
        return self.paused

    def resume_timer_scans(self, serial: str | None = None) -> list[dict[str, Any]]:
        self.paused = []
        return [{"what": "x", "ok": True, "detail": "put back"}]

    def ensure_app(self, serial: str) -> dict[str, Any]:
        return {"installed": False}

    def start_app(self, serial: str) -> dict[str, Any]:
        self.started_app += 1
        if not self.app_alive:  # started again: a new process, its numbering from 0
            self.app_alive, self.away, self.records = True, False, []
        return {"started": True}

    def app_running(self, serial: str) -> bool:
        if self.adb_gone:
            raise TabletError("read the app process", "adb: device 'R1' not found")
        return self.app_alive

    def start_receiving(self, serial: str, params: dict[str, Any]) -> None:
        self.call(serial, "POST", "/v1/receiver/start", params)

    def stop_receiving(self, serial: str) -> None:
        self.call(serial, "POST", "/v1/receiver/stop")

    def call(
        self, serial: str, method: str, path: str, params: dict[str, Any] | None = None
    ) -> Any:
        self.calls.append((method, path, params))
        if self.refuse and path == "/v1/receiver/start":
            raise TabletError("tablet app", "params.group is required")
        if self.away:
            raise TabletError("tablet app", "not answering")
        if path.startswith("/v1/records"):
            after = int(path.split("after=")[1])
            rows = [r for r in self.records if r["seq"] > after]
            return {"records": rows, "last_seq": self.records[-1]["seq"] if self.records else 0}
        if path == "/v1/status":
            return {"in_front": self.in_front}
        return {}


def rec(seq: int, rx: int = 3000, pat: int = 1, lost: int = 0) -> dict[str, Any]:
    return {"seq": seq, "type": "s", "e": seq - 1, "ch": 1, "rx": rx, "lost": lost, "dup": 0,
            "reo": 0, "jit": 1.0, "br": 32_000_000, "cc": 0, "p1": 0, "pat": pat, "pb": "ok",
            "pdr": 0, "pau": 0}  # fmt: skip


CFG = TabletConfig("R1", "tablet-1", "A1", 1, "239.1.1.1", 5004, "b", cell_s=10)


class OnAir:
    """A tablet that measures on a Wi-Fi channel; ``second`` gives the next second."""

    def __init__(self, tmp_path: Path, held: HeldWifi | None = None) -> None:
        self.fake, self.events = FakeTablets(), []  # type: tuple[FakeTablets, list[Event]]
        bus = EventBus()
        bus.subscribe(self.events.append)
        self.r = TabletReceiver(CFG, tmp_path, bus, self.fake, wait=lambda s: True,  # type: ignore[arg-type]
                                held=held)  # fmt: skip
        self.r.start()
        self.r._read_wifi()  # every 10 s in the pull loop, the first time at once
        for _ in range(6):
            self.send(36)

    def send(self, ch: int | None, band: str = "5GHz") -> None:
        r = rec(len(self.fake.records) + 1)
        if ch is not None:  # the app's own Wi-Fi keys (WifiKeys.kt); none while it is off
            r |= {"wch": ch, "wbd": band, "rssi": -50, "wlm": 900}
        self.fake.records.append(r)
        self.r._pull()

    def second(self, ch: int | None, band: str = "5GHz") -> dict[str, Any]:
        self.send(ch, band)
        assert self.r.last_1s is not None  # measuring
        return self.r.last_1s

    def moves(self) -> list[tuple[str, Any, Any]]:
        """(code, (channel, access point) before, after) of each move said, then forgotten."""
        said = [e for e in self.events if e.code in ("ZL-NET-016", "ZL-NET-017")]
        self.events.clear()
        assert all(e.level == "warn" and e.data["device"] == "tablet-1" for e in said)
        out: list[tuple[str, Any, Any]] = []
        for e in said:
            a, b = e.data["before"]["wifi"], e.data["after"]["wifi"]
            out.append((e.code, (a["channel"], a["bssid"]), (b["channel"], b["bssid"])))
        return out


def test_a_tablets_channel_and_access_point_moves_are_said(tmp_path: Path) -> None:
    """GAP-307 (09 NET-016/017, 10 "태블릿·무선 PC 각각"): the app marked the second it was on
    another channel and nobody read the mark: no problem, no R-20, no history."""
    t = OnAir(tmp_path)
    assert t.r.measuring and t.moves() == []
    t.fake.ap = AP2
    now = t.second(149)  # within the second, its access point read at once
    assert t.moves() == [("ZL-NET-017", (36, AP1), (149, AP2)),
                         ("ZL-NET-016", (36, AP1), (149, AP2))]  # fmt: skip
    assert now["wcc"] == 1 and now["wbc"] == 1
    now = t.second(149)
    assert t.moves() == [] and "wcc" not in now and "wbc" not in now
    t.fake.ap = AP1  # the same channel: found by the reading every 10 s
    t.r._read_wifi()
    now = t.second(149)
    assert t.moves() == [("ZL-NET-017", (149, AP2), (149, AP1))]
    assert now["wbc"] == 1 and "wcc" not in now
    t.r.stop()
    (box,) = [c["wifi"] for c in t.r.take_summaries() if c["partial"]]
    assert (box["channel_changes"], box["bssid_changes"], box["bssid"]) == (1, 2, AP1)


def test_a_move_while_the_tablet_was_off_the_air_is_said_when_it_is_back(tmp_path: Path) -> None:
    """GAP-133's rule for a PC: compared with the last reading before the drop."""
    t = OnAir(tmp_path)
    t.second(None)
    t.second(None)
    assert t.moves() == []
    t.second(6, "2.4GHz")
    assert t.moves() == [("ZL-NET-016", (36, AP1), (6, AP1))]


def test_a_tablet_off_the_wifi_is_a_lost_link(tmp_path: Path) -> None:
    """GAP-311 (09 NET-015, one code for every link): a PC's dropped Wi-Fi was told; a
    tablet's left only lost packets, and R-21 (the stream waits after it) never saw one."""
    t = OnAir(tmp_path)
    t.events.clear()
    t.second(None)
    t.second(None)
    (down,) = t.events  # once
    assert (down.code, down.level, down.data["device"]) == ("ZL-NET-015", "error", "tablet-1")
    assert down.text == "tablet-1: Link Wi-Fi went down"
    assert down.data["before"]["wifi"]["channel"] == 36  # a Wi-Fi's: never a cable's (R-19)
    t.events.clear()
    t.second(36)
    (up,) = t.events
    assert up.level == "info" and up.data["clears"] == ["ZL-NET-015"]
    assert up.data["device"] == "tablet-1" and "channel 36" in up.text


def test_the_link_is_back_only_on_the_tests_network(tmp_path: Path) -> None:
    """GAP-311 with TAB-019: on another network the test's link is still lost."""
    t = OnAir(tmp_path, held=HeldWifi("TV", "", ""))
    t.fake.ssid = None
    t.second(None)
    t.r._read_wifi()  # the reading every 10 s: "now on no network"
    t.fake.ssid, t.fake.ap = "Home", AP2
    t.second(1, "2.4GHz")
    assert [e.code for e in t.events if e.level != "info"] == ["ZL-NET-015", "ZL-TAB-019"]
    assert not any("ZL-NET-015" in (e.data.get("clears") or []) for e in t.events)
    t.events.clear()
    t.second(None)
    t.fake.ssid, t.fake.ap = "TV", AP1
    t.second(36)  # read at once, not at the next 10 s: R-21 counts from here
    assert [e.data.get("clears") for e in t.events] == [["ZL-TAB-019"], ["ZL-NET-015"]]
    assert t.moves() == []


def test_another_network_is_not_the_routers_move(tmp_path: Path) -> None:
    """TAB-019 says that Android left the test's network: its channel is not the router's."""
    t = OnAir(tmp_path, held=HeldWifi("TV", "", ""))
    t.fake.ssid, t.fake.ap = "Home", AP2
    t.second(1, "2.4GHz")
    assert [e.code for e in t.events if e.level == "warn"] == ["ZL-TAB-019"]
    assert t.moves() == []
    t.fake.ssid, t.fake.ap = "TV", AP1
    t.r._read_wifi()
    t.second(36)
    assert t.moves() == []  # back where it was


def receiver(tmp_path: Path, fake: FakeTablets) -> TabletReceiver:
    cfg = TabletConfig("R1", "tablet-1", "A1", 1, "239.1.1.1", 5004, "b", cell_s=10, buffer_ms=3000)
    return TabletReceiver(cfg, tmp_path, EventBus(), fake, wait=lambda s: True)  # type: ignore[arg-type]


def test_an_unexpected_error_in_the_pull_is_said_and_faults(tmp_path: Path) -> None:
    """09 RCV-018 (2026-11-21 review): an error that was not the tablet's (a reading the
    code did not expect, a record file that could not be written) ended the pull thread
    silently; the tablet's cells only went grey."""
    fake = FakeTablets()
    seen: list[Any] = []
    bus = EventBus()
    bus.subscribe(seen.append)
    waits = iter([False, True])
    r = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda s: next(waits))  # type: ignore[arg-type]

    def broken(*a: Any, **k: Any) -> Any:
        raise ValueError("records: 'seq' is not a number")

    fake.call = broken  # type: ignore[method-assign]
    r.state = "RUNNING"
    r._pull_loop()  # returns: the thread would end here
    assert r.state == "FAULT"
    assert [e.code for e in seen if e.code == "ZL-RCV-018"] == ["ZL-RCV-018"]


def test_start_tells_the_app_the_channel_and_buffer(tmp_path: Path) -> None:
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    method, path, params = next(c for c in fake.calls if c[0] == "POST")
    assert (method, path) == ("POST", "/v1/receiver/start")
    assert params == {"group": "239.1.1.1", "port": 5004, "ch": 1, "play": True, "buffer_ms": 3000}
    assert fake.started_app == 1  # the app in front first, so the picture shows
    assert fake.paused == ["com.samsung.android.mcfds"]  # TAB-018: paused for the test
    r.stop()


def test_measuring_starts_at_packets_and_pat_and_cells_close(tmp_path: Path) -> None:
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    fake.records = [rec(1, rx=0, pat=0), rec(2, pat=0)] + [rec(i) for i in range(3, 26)]
    fake.records[10]["lost"] = 4
    r._pull()
    assert r.measuring and r.last_1s is not None and r.last_1s["e"] == 21  # 2 ok s settle it
    assert r.lost_total == 4
    cells = r.take_summaries()
    assert [c["index"] for c in cells] == [0, 1]  # two full 10 s cells, the third still open
    assert cells[0]["loss"]["lost"] == 4
    r.stop()
    assert fake.paused == []  # put back at the stop
    assert [c["partial"] for c in r.take_summaries()] == [True]  # the open cell at stop
    assert list((tmp_path / "raw" / "tablet-1").glob("*.jsonl"))


def test_records_from_before_this_start_are_not_taken(tmp_path: Path) -> None:
    fake = FakeTablets()
    fake.records = [rec(i) for i in range(1, 6)]  # an earlier run on the same app
    r = receiver(tmp_path, fake)
    r.start()
    r._pull()
    assert not r.measuring
    r.stop()


def test_a_refused_start_is_tab_017(tmp_path: Path) -> None:
    fake = FakeTablets()
    fake.refuse = True
    with pytest.raises(ZlError) as e:
        receiver(tmp_path, fake).start()
    assert e.value.code == "ZL-TAB-017" and "group is required" in e.value.why


def test_a_failed_start_puts_back_the_scans_and_the_held_wifi(tmp_path: Path) -> None:
    """2026-12-11 review: the scans stayed paused and the Wi-Fi held until Reset All."""
    from modules.iptv.receiver.tablet import HeldWifi

    fake = FakeTablets()
    fake.refuse = True
    t = TabletReceiver(CFG, tmp_path, EventBus(), fake, wait=lambda _s: True,  # type: ignore[arg-type]
                       held=HeldWifi("TV", "WPA2", "secret"))  # fmt: skip
    with pytest.raises(ZlError):
        t.start()
    assert fake.paused == [] and fake.held == []


def test_an_app_behind_another_screen_is_brought_back_once(tmp_path: Path) -> None:
    """TAB-016: behind another screen the app measures on but shows no picture."""
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    fake.in_front = False
    r._keep_in_front()
    r._keep_in_front()
    assert fake.started_app == 2  # at start, then once when it went behind
    fake.in_front = True
    r._keep_in_front()
    fake.in_front = False
    r._keep_in_front()
    assert fake.started_app == 3  # went behind again: brought back again
    r.stop()


def test_start_waits_for_a_just_launched_app(tmp_path: Path) -> None:
    """2026-10-24: the app was updated and launched; its API answered a few seconds later."""
    fake = FakeTablets()
    late = {"n": 3}
    real = fake.call

    def call(serial: str, method: str, path: str, params: dict[str, Any] | None = None) -> Any:
        if path == "/v1/health" and late["n"] > 0:
            late["n"] -= 1
            raise TabletError("tablet app", "not answering")
        return real(serial, method, path, params)

    fake.call = call  # type: ignore[method-assign]
    r = receiver(tmp_path, fake)
    r._sleep = lambda s: None
    r.start()
    assert late["n"] == 0 and r.state == "RUNNING"
    r.stop()


def test_measuring_starts_after_playback_settles(tmp_path: Path) -> None:
    """05 2.1-2 as on a PC: the player's start (none, then freeze while its buffer fills)
    is warm-up, not a playback problem (2026-10-24, both tablets' first cell)."""
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    pbs = ["none", "freeze", "freeze", "ok", "ok", "ok", "ok"]
    fake.records = [{**rec(i + 1), "pb": pb} for i, pb in enumerate(pbs)]
    r._pull()
    assert r.measuring and r.last_1s is not None
    assert r.last_1s["e"] == 2  # measured from the second "ok" in a row: e0..e2 = 3 s
    r.stop()


def test_the_delay_window_starts_at_measuring(tmp_path: Path) -> None:
    """2026-11-27 R20261127-011120: the app's 10 s window still held the warm-up seconds
    (dpw 111 ms in e0-e6 on seconds of ~16 ms), and cell 0 went yellow on both tablets."""
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    warm = [{**rec(i + 1), "pb": "freeze", "dlo": 0.0, "dhi": 111.0, "dpw": 111.0}
            for i in range(3)]  # fmt: skip
    ok = [{**rec(i + 4), "dlo": -92.0, "dhi": -76.0 + i, "dpw": 111.0} for i in range(12)]
    ok[11]["dpw"] = 5.0  # the app started over at a new source: its window is the shorter
    fake.records = warm + ok
    r._pull()
    got = [x["dpw"] for x in r._recent]
    assert got[0] == 17.0 and max(got[:-1]) == 26.0 and got[-1] == 5.0  # from ok[1] (settled)
    assert all(x["jitter"]["pdv_window_ms"] < 100 for x in r.take_summaries())
    r.stop()


def test_a_player_that_never_settles_is_measured_after_5_s(tmp_path: Path) -> None:
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    fake.records = [{**rec(i + 1), "pb": "freeze"} for i in range(8)]
    r._pull()
    assert r.measuring  # the playback problem then shows in the cells
    r.stop()


def _dark(first: int, last: int, **kw: Any) -> list[dict[str, Any]]:
    """Seconds with the channel and no picture at all."""
    return [{**rec(i, **kw), "pb": "none"} for i in range(first, last + 1)]


def _started(tmp_path: Path, fake: FakeTablets, **kw: Any) -> tuple[TabletReceiver, list[Any]]:
    """A receiver told to start, its own pull thread ended, and what it says."""
    bus = EventBus()
    seen = _said(bus)
    cfg = dataclasses.replace(CFG, **kw)
    r = TabletReceiver(cfg, tmp_path, bus, fake, wait=lambda s: True)  # type: ignore[arg-type]
    r.start()
    assert r._thread is not None
    r._thread.join(5)
    return r, seen


def test_a_tablet_that_shows_no_picture_is_tab_015(tmp_path: Path) -> None:
    """GAP-304 (09 TAB-015): the channel came whole and the player showed nothing, as behind
    a lock screen (R20261203-201043). Nothing said so: the Controller called it "no video
    after warm-up", the router's."""
    fake = FakeTablets()
    r, seen = _started(tmp_path, fake)
    fake.records = _dark(1, 14)
    r._pull()
    assert not r.measuring and not [e for e in seen if e.code == "ZL-TAB-015"]
    fake.records = _dark(1, 17)  # S-28: 15 s, as a PC receiver's warm-up
    r._pull()
    said = [e for e in seen if e.code == "ZL-TAB-015"]
    assert [(e.level, e.data["device"]) for e in said] == [("error", "tablet-1")]
    assert said[0].text.startswith("Player did not start on tablet-1: no picture")
    assert r.measuring and r.last_1s is not None  # a test that is on goes on measuring
    assert (r.last_1s["e"], r.last_1s["pb"]) == (2, "none")
    r.stop()


def test_a_tablet_that_keeps_losing_packets_is_the_networks(tmp_path: Path) -> None:
    fake = FakeTablets()
    r, seen = _started(tmp_path, fake)
    fake.records = _dark(1, 30, lost=40)
    r._pull()
    assert not r.measuring and not [e for e in seen if e.code == "ZL-TAB-015"]
    r.stop()


def test_a_channel_that_came_late_leaves_the_player_its_time(tmp_path: Path) -> None:
    """First packets after 9 s: the player has had them for 6 s when S-28 is up."""
    fake = FakeTablets()
    r, seen = _started(tmp_path, fake)
    fake.records = [rec(i, rx=0, pat=0) for i in range(1, 10)] + _dark(10, 18)
    r._pull()
    assert not [e for e in seen if e.code == "ZL-TAB-015"]
    fake.records += _dark(19, 19)
    r._pull()
    assert [e.code for e in seen if e.level == "error"] == ["ZL-TAB-015"]
    r.stop()


def test_a_short_start_up_wait_is_kept(tmp_path: Path) -> None:
    fake = FakeTablets()
    r, seen = _started(tmp_path, fake, warmup_max_s=5)  # S-28's least
    fake.records = _dark(1, 5)
    r._pull()
    assert [e.code for e in seen if e.level == "error"] == ["ZL-TAB-015"]
    r.stop()


def test_a_test_being_stopped_says_nothing_of_the_picture(tmp_path: Path) -> None:
    """The start again primed (S-18 Auto) stops this one first: its last seconds must not
    fail the new start."""
    fake = FakeTablets()
    r, seen = _started(tmp_path, fake)
    fake.records = _dark(1, 20)
    r.stop()  # takes the app's last seconds
    assert not [e for e in seen if e.code == "ZL-TAB-015"]


def test_an_app_started_again_without_a_picture_is_measured_on(tmp_path: Path) -> None:
    """GAP-304: after TAB-003 in a running test a player that stayed dark left the tablet
    unmeasured to the end, and nothing said why (09 TAB-016: measuring goes on)."""
    fake = FakeTablets()
    r, seen = _started(tmp_path, fake)
    fake.records = [rec(i) for i in range(1, 6)]
    r._pull()
    assert r.measuring
    r._app_stopped("the app is not running on the tablet")  # started again at once
    fake.records += _dark(6, 25, lost=1)  # whatever the network does: the test is on
    r._pull()
    assert [(e.code, e.level) for e in seen if e.code in ("ZL-TAB-015", "ZL-TAB-016")] == [
        ("ZL-TAB-016", "warn")]  # fmt: skip
    assert r.last_1s is not None and r.last_1s["pb"] == "none" and r.lost_total >= 5
    r.stop()


def test_a_dark_tablet_is_looked_at_soon(tmp_path: Path) -> None:
    """TAB-016: the app's screen is asked for every 10 s; without a picture after 5 s it is
    asked at once, so the start is not over before the app is back in front."""
    fake = FakeTablets()
    r, _ = _started(tmp_path, fake)
    fake.in_front = False
    for last, fronts in ((4, 1), (5, 2)):
        fake.records = _dark(1, last)
        waits = iter([False, True])
        r._wait = lambda s: next(waits)  # noqa: B023  (called in this round only)
        r._pull_rounds()
        assert fake.started_app == fronts
    r.stop()


def test_the_tablets_own_drops_go_on_the_second_and_the_cell(tmp_path: Path) -> None:
    """iptv R-25 (2026-10-24, a production M2U router): one packet lost on a tablet. The
    tablet's socket and Wi-Fi counters, read with each pull, say whether it dropped it."""
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    fake.records = [rec(1), rec(2), rec(3)]
    r._pull()  # warm-up done; the counters' first read is the base
    fake.records.append(rec(4, lost=1))
    fake.counters = {**fake.counters, "hd": 1, "ub": 6}  # the app's socket overflowed
    r._pull()
    assert r.last_1s is not None
    assert (r.last_1s["lost"], r.last_1s["hd"], r.last_1s["ub"], r.last_1s["nd"]) == (1, 1, 1, 0)
    fake.records.append(rec(5))
    r._pull()
    assert r.last_1s is not None and r.last_1s["hd"] == 0  # written as 0: measured
    fake.counters = {**fake.counters, "hd": 0}  # the socket was made again: starts over
    fake.records.append(rec(6))
    r._pull()
    assert r.last_1s is not None and r.last_1s["hd"] == 0
    fake.counters = {**fake.counters, "hd": 4}
    fake.records.append(rec(7))
    r._pull()
    del fake.counters["hd"]  # no socket for a moment
    fake.records.append(rec(8))
    r._pull()
    fake.counters = {**fake.counters, "hd": 2}  # made again: 2 of its own since (2026-12-11)
    fake.records.append(rec(9))
    r._pull()
    assert r.last_1s is not None and r.last_1s["hd"] == 2
    r.stop()
    cells = r.take_summaries()
    assert cells[0]["receiver"]["host_drops"] == 1 + 4 + 2


def test_two_seconds_in_one_pull_both_carry_the_counters(tmp_path: Path) -> None:
    """2026-12-05 (R20261205-165529): the app's second and this side's pull drift, so a
    pull now and then brings two seconds; the first had no hd nd ne ue ub at all (231 of
    3,604 seconds "not measured"). Both carry them, the rise on the last one."""
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    fake.records = [rec(1), rec(2), rec(3)]
    r._pull()
    fake.records += [rec(4), rec(5, lost=1)]
    fake.counters = {**fake.counters, "hd": 1}
    r._pull()
    r.stop()
    rows = [x for x in read_jsonl(next(tmp_path.rglob("*_h000.jsonl"))) if x["type"] == "s"]
    assert all(all(key in x for key in ("hd", "nd", "ne", "ue", "ub")) for x in rows)
    assert [x["hd"] for x in rows[-2:]] == [0, 1]


def test_the_wifi_standard_and_width_go_on_every_second(tmp_path: Path) -> None:
    """2026-10-24 user: "11ax로 붙었는지 bandwidth는 80Mhz인지 … 정보가 하나도 없네"."""
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()
    r._read_wifi()
    fake.records = [rec(1), rec(2), rec(3)]
    r._pull()
    assert r.last_1s is not None
    assert (r.last_1s["wst"], r.last_1s["wbw"]) == ("11ax", 80)
    r.stop()


def test_the_held_wifi_is_kept_watched_joined_again_and_put_back(tmp_path: Path) -> None:
    """TAB-019 (2026-10-31 user: "설정에서 내가 일부러 IPTV로 설정 바꿨으면 그대로 테스트동안
    유지하도록 adb로 고쳐"): kept for the test, off it said once and joined again when
    ZeroLoss joined it, put back at the stop."""
    from modules.iptv.receiver.tablet import HeldWifi

    fake = FakeTablets()
    bus = EventBus()
    seen: list[str] = []
    events: list[Event] = []
    bus.subscribe(lambda e: seen.append(f"{e.code} {e.text}"))
    bus.subscribe(events.append)
    t = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda _s: True,  # type: ignore[arg-type]
                       held=HeldWifi("TV", "WPA2", "secret"))  # fmt: skip
    t.start()
    assert fake.held == ["TV"]
    fake.ssid = "Home"
    t._read_wifi()
    t._read_wifi()
    assert fake.rejoined == [("TV", "WPA2", "secret")]  # joined at once, back on the next read
    left = [x for x in seen if x.startswith("ZL-TAB-019")]
    assert len(left) == 1 and "now on Home" in left[0] and "joining it again" in left[0]
    assert any("back on Wi-Fi TV" in x for x in seen)
    # the Controller takes a node's info only with clears: "left" would stay open
    assert [e.data.get("clears") for e in events if "back on Wi-Fi" in e.text] == [["ZL-TAB-019"]]
    t.stop()
    assert fake.held == [] and any("Wi-Fi setting put back" in x for x in seen)
    assert "secret" not in repr(HeldWifi("TV", "WPA2", "secret"))


def test_a_network_joined_by_hand_is_watched_but_not_joined_again(tmp_path: Path) -> None:
    from modules.iptv.receiver.tablet import HeldWifi

    fake = FakeTablets()
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe(lambda e: seen.append(f"{e.code} {e.text}"))
    t = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda _s: True,  # type: ignore[arg-type]
                       held=HeldWifi("TV"))  # fmt: skip
    t.start()
    fake.ssid = None
    t._read_wifi()
    assert fake.rejoined == []
    assert any("left Wi-Fi TV, now on no network; put it back on TV on the tablet" in x
               for x in seen)  # fmt: skip
    t.stop()


def test_keep_holds_the_network_it_is_on_and_an_open_one_can_be_joined_again() -> None:
    """TAB-019 with "Wi-Fi: keep": the network at Start is held; an open one (the router's
    TV SSID) is joined again with no password, one with a password only watched."""
    from types import SimpleNamespace

    from modules.iptv.module import IptvModule

    class Keep(FakeTablets):
        kinds: ClassVar[dict[str, str]] = {"TV": "Open", "Home": "WPA2"}

        def saved_security(self, serial: str, ssid: str) -> str | None:
            return self.kinds.get(ssid)

    fake = Keep()
    m = IptvModule()
    bus = EventBus()
    said: list[Event] = []
    bus.subscribe(said.append)
    m.node = SimpleNamespace(tablets=fake, bus=bus)
    held = m._join_wifi("tablet-1", "A1", None)
    assert held is not None and (held.ssid, held.security) == ("TV", "Open")
    fake.ssid = "Home"
    held = m._join_wifi("tablet-1", "A1", [])
    assert held is not None and (held.ssid, held.security) == ("Home", None)
    fake.ssid = None
    assert m._join_wifi("tablet-1", "A1", None) is None  # on no network: nothing to hold
    # 2026-12-10 R20261210-205154: it was "no video after warm-up" with no cause
    off = [e for e in said if e.code == "ZL-TAB-005"]
    assert len(off) == 1 and "not connected to any Wi-Fi" in off[0].text
    assert off[0].device == "tablet-1"
    # the Controller names a node's event by data.device (R20261210-221153: it went under
    # t460-rx, and R-01 still blamed the router)
    assert off[0].data["device"] == "tablet-1"
    assert fake.tapped == []  # never held anywhere: nothing to tap
    # 2026-12-11 (user "다 해", GAP-242): Android had stopped joining the saved test network
    # by itself; the network of its last test is tapped once in Settings
    fake.last, fake.tapped = "TV", []
    said.clear()
    assert m._join_wifi("tablet-1", "A1", None) is None  # the tap did not join
    assert fake.tapped == ["TV"]
    off = [e for e in said if e.code == "ZL-TAB-005"]
    assert "Tried TV (its last test's network): it was not in the Wi-Fi list" in off[0].text
    fake.tap_joins = True
    said.clear()
    held = m._join_wifi("tablet-1", "A1", None)
    assert held is not None and (held.ssid, held.security) == ("TV", "Open")
    assert not [e for e in said if e.code == "ZL-TAB-005"]
    assert any("joined TV again" in e.text and e.device == "tablet-1" for e in said)


def test_a_trouble_second_keeps_the_tablets_screen_as_evidence(tmp_path: Path) -> None:
    """F23 for tablets, as a PC's (2026-10-31 user: "PC처럼 하라고"): the screen recorded for
    the buffer + 5 s from when the trouble second arrives, the PCs' 4 x 4 grid from 1 s
    before it is on the screen (buffer less the arrival), the video kept, the loss counted
    a second later in "why"; one a minute at most."""
    import json
    import threading

    from core.records.recorder import record_run

    fake = FakeTablets()
    cfg = TabletConfig("R1", "tablet-1", "A1", 1, "239.1.1.1", 5004, "b", cell_s=10,
                       buffer_ms=3000)  # fmt: skip
    drawn: list[tuple[str, float]] = []

    def render(src: Path, jpg: Path, at_s: float) -> None:
        drawn.append((src.suffix, at_s))
        jpg.write_bytes(b"grid")

    r = TabletReceiver(cfg, tmp_path, EventBus(), fake, wait=lambda s: True,  # type: ignore[arg-type]
                       render=render)  # fmt: skip
    r.start()
    fake.records = [rec(i) for i in range(1, 10)]
    fake.records[5]["cc"] = 4  # the CC errors come first ...
    fake.records[6]["lost"] = 15  # ... the loss is counted a second later
    fake.records[7]["pb"] = "glitch"  # within a minute of the first: not kept again
    r._pull()
    for t in threading.enumerate():
        if t.name.endswith("-screen"):
            t.join(5)
    folder = tmp_path / "raw" / "tablet-1"
    kept = sorted(p.suffix for p in folder.glob("*_ev_e*"))
    assert kept == [".jpg", ".json", ".mp4", ".txt"] and fake.recorded == [8]  # 3 s buffer + 5 s
    assert all(record_run(p.name) == ("R1", None) for p in folder.glob("*_ev_e*"))
    info = json.loads(next(folder.glob("*_ev_e*.json")).read_text(encoding="utf-8"))
    assert info["why"] == ["CC errors 4", "lost 15 in that and the next 5 s"]
    assert info["picture"].endswith(".jpg")
    assert info["video"].endswith(".mp4") and info["recorded_utc"]
    assert drawn[0][0] == ".mp4" and abs(drawn[0][1] - 1.7) < 1e-9  # 3 s buffer - 1.3 s
    assert info["log"].endswith(".txt")  # the tablet's Wi-Fi lines: they roll over in ~2 h
    r.stop()


class Shots:
    """A tablet receiver whose screen recordings last as long as the test wants."""

    def __init__(self, tmp_path: Path) -> None:
        import threading

        self.fake = FakeTablets()
        self.recording, self.let_go = threading.Semaphore(0), threading.Semaphore(0)

        def record(serial: str, out: Path, seconds: int) -> None:
            self.recording.release()
            assert self.let_go.acquire(timeout=10)
            out.write_bytes(b"mp4")

        self.fake.screen_record = record  # type: ignore[method-assign]
        self.drawn: list[tuple[str, float]] = []
        cfg = TabletConfig("R1", "tablet-1", "A1", 1, "239.1.1.1", 5004, "b", cell_s=10,
                           buffer_ms=3000)  # fmt: skip

        def render(src: Path, jpg: Path, at_s: float) -> None:
            self.drawn.append((src.name, round(at_s, 1)))
            jpg.write_bytes(b"grid")

        self.r = TabletReceiver(cfg, tmp_path, EventBus(), self.fake,  # type: ignore[arg-type]
                                wait=lambda s: True, render=render)  # fmt: skip
        self.r.records_dir.mkdir(parents=True, exist_ok=True)

    def done(self) -> list[dict[str, Any]]:
        """Every recording let go and over: what each one kept."""
        import threading

        for _ in range(9):
            self.let_go.release()
        for t in threading.enumerate():
            if t.name.endswith("-screen"):
                t.join(5)
        files = sorted(self.r.records_dir.glob("*_ev_e*.json"))
        return [json.loads(p.read_text(encoding="utf-8")) for p in files]


def test_a_loss_after_packets_out_of_order_keeps_its_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-296: a second that was only out of order took the minute's one recording, and the
    loss after it had none."""
    s = Shots(tmp_path)
    s.r._screenshot(10, ["reordered 3"])
    assert s.recording.acquire(timeout=5)
    s.r._screenshot(12, ["lost 40"])  # on the same video, 2 s later
    s.r._screenshot(13, ["lost 1"])  # a minute has not passed since that loss
    (one,) = s.done()
    assert one["e"] == 10 and one["why"] == ["reordered 3", "lost 40 (2 s later)"]
    assert s.drawn == [("R1_ev_e000010_ch1.mp4", 3.7)]  # 3 s buffer - 1.3 s + 2 s
    # the recording is over: a loss gets its own
    s = Shots(tmp_path / "b")
    s.r._screenshot(10, ["reordered 3"])
    s.done()
    s.r._screenshot(30, ["lost 40"])
    s.r._screenshot(40, ["reordered 1"])  # not again within a minute
    assert [(x["e"], x["why"]) for x in s.done()] == [(10, ["reordered 3"]), (30, ["lost 40"])]


def test_packets_out_of_order_never_use_up_the_losses_screens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from modules.iptv.receiver import tablet
    from modules.iptv.receiver.evidence import PER_HOUR

    monkeypatch.setattr(tablet, "MIN_GAP_S", 0.0)
    monkeypatch.setattr(tablet, "SCREEN_BUDGET_MB", 1)
    s = Shots(tmp_path)
    s.done()  # nothing waits from here on
    for e in range(PER_HOUR + 3):
        s.r._screenshot(e, ["reordered 1"])
        s.done()
    assert len(s.done()) == PER_HOUR
    s.r._screenshot(100, ["lost 1"])
    assert s.done()[-1]["why"] == ["lost 1"]
    s.r._shots, s.r._order_bytes = [], 600_000  # half of the room is the losses'
    s.r._screenshot(200, ["reordered 1"])
    s.r._screenshot(300, ["lost 2"])
    assert [x["e"] for x in s.done()][-2:] == [100, 300]


def test_a_tablet_that_cannot_record_its_screen_keeps_one_frame(tmp_path: Path) -> None:
    import threading

    fake = FakeTablets()
    fake.no_recorder = True
    r = receiver(tmp_path, fake)
    r.start()
    fake.records = [rec(i) for i in range(1, 8)]
    fake.records[5]["lost"] = 2
    r._pull()
    for t in threading.enumerate():
        if t.name.endswith("-screen"):
            t.join(5)
    kept = sorted(p.suffix for p in (tmp_path / "raw" / "tablet-1").glob("*_ev_e*"))
    assert kept == [".json", ".png", ".txt"]
    r.stop()


def test_a_primed_start_gives_the_app_the_prime(tmp_path: Path) -> None:
    """2026-11-26 (a router without IGMP proxy): the app primes the sender from its
    receive port and gets the channel as unicast (iptv 4.5); the payloads name the run."""
    fake = FakeTablets()
    cfg = TabletConfig("R1", "tablet-1", "A1", 1, "239.1.1.1", 5146, "b", cell_s=10,
                       prime={"sender_ip": "100.64.0.1", "p": 5144, "q": 5145})  # fmt: skip
    r = TabletReceiver(cfg, tmp_path, EventBus(), fake, wait=lambda s: True)  # type: ignore[arg-type]
    r.start()
    _, _, params = next(c for c in fake.calls if c[0] == "POST" and c[1] == "/v1/receiver/start")
    assert params is not None and params["port"] == 5146
    want = {"sender_ip": "100.64.0.1", "p": 5144, "q": 5145, "payload": "ZLPRIME R1 1 0",
            "stop": "ZLPRIME R1 1 0 STOP"}  # fmt: skip
    assert params["prime"] == want
    r.stop()


def test_primed_flows_of_two_receivers_on_one_channel_are_apart() -> None:
    from modules.iptv.module import _prime_flow, _tablet_prime

    a, b = _prime_flow({"flow": 0, "p": 5104, "q": 5105}, "R1"), _prime_flow(
        {"flow": 0, "p": 5124, "q": 5125, "slot": 1}, "R1")  # fmt: skip
    assert a is not None and b is not None and (a.slot, b.slot) == (0, 1)
    with pytest.raises(ZlError):
        _prime_flow({"flow": 0, "p": 5104, "q": 5105, "slot": "x"}, "R1")
    assert _tablet_prime(None) is None
    assert _tablet_prime({"sender_ip": "100.64.0.1", "p": 5144, "q": 5145}) == {
        "sender_ip": "100.64.0.1", "p": 5144, "q": 5145}  # fmt: skip
    with pytest.raises(ZlError):
        _tablet_prime({"p": 5144, "q": 5145})


def test_a_tablet_back_on_usb_clears_its_tab_001(tmp_path: Path) -> None:
    """2026-12-03 (R20261128-133034: 18 TAB-001, not one "answers again" in the run's log):
    the Controller takes a node's info only when it says what it clears, so every absence
    stayed open on the Problems board and in the report."""
    fake = FakeTablets()
    seen: list[Any] = []
    bus = EventBus()
    bus.subscribe(seen.append)
    waits = iter([False, False, False, True])
    r = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda s: next(waits))  # type: ignore[arg-type]
    answers = iter([False, False, True])

    def pull() -> None:
        if not next(answers):
            raise TabletError("tablet app", "adb: device 'R1' not found")

    r._pull = pull  # type: ignore[method-assign]
    r._pull_rounds()
    said = [(e.code, (e.data or {}).get("clears")) for e in seen]
    assert said == [("ZL-TAB-001", None), ("ZL-INFO", ["ZL-TAB-001"])]  # once each
    assert not r._away


def _said(bus: EventBus) -> list[Any]:
    seen: list[Any] = []
    bus.subscribe(seen.append)
    return seen


def test_an_app_that_stopped_is_started_again_and_warms_up_anew(tmp_path: Path) -> None:
    """09 TAB-003 (2026-12-04 kill test, R20261204-223004): the app force-stopped 3 min in
    stayed down for the rest of the test, said as "the tablet does not answer"."""
    fake = FakeTablets()
    bus = EventBus()
    seen = _said(bus)
    r = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda s: True)  # type: ignore[arg-type]
    r.start()
    assert r._thread is not None
    r._thread.join(5)  # start's own pull thread ends at once
    fake.records = [rec(i) for i in range(1, 6)]
    r._pull()
    measured = r._e
    assert r.measuring and measured > 0
    fake.away, fake.app_alive = True, False  # am force-stop
    r._took_at = time.monotonic() - 20  # the last second was taken 20 s ago
    posts = sum(1 for c in fake.calls if c[0] == "POST")
    r._restart_tried = -math.inf
    pulls = 0

    def pull() -> None:
        nonlocal pulls
        pulls += 1
        if pulls == 2:  # the app started again has the stream: numbering from 1
            fake.records = [rec(i) for i in range(1, 6)]
        TabletReceiver._pull(r)

    r._pull = pull  # type: ignore[method-assign]
    waits = iter([False] * 8 + [True])
    r._wait = lambda s: next(waits)
    r._pull_rounds()
    codes = [(e.code, e.level, (e.data or {}).get("clears")) for e in seen]
    assert ("ZL-TAB-001", "error", None) not in codes  # not the tablet's absence
    assert ("ZL-TAB-003", "warn", None) in codes
    assert ("ZL-INFO", "info", ["ZL-TAB-003", "ZL-TAB-001"]) in codes
    assert fake.started_app == 2
    assert sum(1 for c in fake.calls if c[0] == "POST") == posts + 1  # same start again
    assert r._e >= measured + 19  # the 20 s it was down are not squeezed out of the timeline
    assert r.last_1s is not None and r.last_1s["e"] == r._e - 1
    took = [json.loads(x) for x in next((tmp_path / "raw" / "tablet-1").glob("*.jsonl"))
            .read_text(encoding="utf-8").splitlines()[1:]]  # fmt: skip
    assert [x.get("dn") for x in took if x.get("dn")] == [19]  # once, on its first second back
    r.stop()


def test_an_app_android_started_anew_is_told_to_receive_again(tmp_path: Path) -> None:
    """TAB-003/004: Android brings a crashed app's service back (START_STICKY): it answers
    but receives nothing, and its record numbering begins again."""
    fake = FakeTablets()
    bus = EventBus()
    seen = _said(bus)
    r = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda s: True)  # type: ignore[arg-type]
    r.start()
    fake.records = [rec(i) for i in range(1, 9)]
    r._pull()
    assert r._thread is not None
    r._thread.join(5)
    fake.records = [rec(1, rx=0, pat=0)]  # the new process: numbering from 1, no stream
    waits = iter([False, True])
    r._wait = lambda s: next(waits)
    r._pull_rounds()
    assert [e.code for e in seen if e.code == "ZL-TAB-003"] == ["ZL-TAB-003"]
    assert fake.started_app == 2 and r._rewarm
    r.stop()


def test_a_tablet_adb_cannot_reach_is_tab_001_not_an_app_restart(tmp_path: Path) -> None:
    fake = FakeTablets()
    bus = EventBus()
    seen = _said(bus)
    r = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda s: True)  # type: ignore[arg-type]
    r.start()
    assert r._thread is not None
    r._thread.join(5)
    fake.away, fake.adb_gone = True, True
    waits = iter([False, False, True])
    r._wait = lambda s: next(waits)
    r._pull_rounds()
    assert [e.code for e in seen if e.code.startswith("ZL-TAB")] == ["ZL-TAB-001"]
    assert fake.started_app == 1
    r.stop()


def test_a_restart_that_stop_overtakes_leaves_the_app_stopped(tmp_path: Path) -> None:
    """TAB-003: Stop waits 10 s for the pull thread, a restart can wait 20 s for the app;
    an app started after the test stopped would go on receiving."""
    fake = FakeTablets()
    bus = EventBus()
    seen = _said(bus)
    r = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda s: True)  # type: ignore[arg-type]
    r.start()
    assert r._thread is not None
    r._thread.join(5)
    fake.away, fake.app_alive = True, False
    r._halt.set()  # Stop pressed while the app is started again
    r._app_stopped("the app is not running on the tablet")
    paths = [p for m, p, _ in fake.calls if m == "POST"]
    assert paths[-2:] == ["/v1/receiver/start", "/v1/receiver/stop"]
    assert [e.level for e in seen if e.code == "ZL-TAB-003"] == ["warn"]  # no "could not"


def test_a_stop_while_android_started_the_app_anew_still_puts_everything_back(
    tmp_path: Path,
) -> None:
    """2026-12-11 review: Android had started the app anew (its numbering began again) and
    the restart waits up to 30 s; a Stop then ended with that error: the last summaries
    were not kept and the Wi-Fi hold and the paused scans stayed for Reset All."""
    from modules.iptv.receiver.tablet import HeldWifi

    fake = FakeTablets()
    r = TabletReceiver(CFG, tmp_path, EventBus(), fake, wait=lambda s: True,  # type: ignore[arg-type]
                       held=HeldWifi("TV", "Open"))  # fmt: skip
    r.start()
    assert r._thread is not None
    r._thread.join(5)
    fake.records = [rec(i) for i in range(1, 9)]
    r._pull()
    fake.records = [rec(1, rx=0, pat=0)]  # the new process: numbering from 1
    r.stop()  # no error
    assert r.state == "IDLE" and fake.held == [] and fake.paused == []
    assert [p for m, p, _ in fake.calls if m == "POST"][-1] == "/v1/receiver/stop"


@pytest.mark.parametrize("how", ["stop command", "safe stop"])
def test_a_faulted_tablet_is_still_told_to_stop_and_put_back(tmp_path: Path, how: str) -> None:
    """20 GAP-290 (2026-12-25 audit): records that could not be written (a full disk) put the
    tablet's part in FAULT; its stop was then skipped, so the app went on receiving and the
    paused scans and the held Wi-Fi stayed so until Reset All."""
    from types import SimpleNamespace

    from modules.iptv.module import IptvModule

    fake = FakeTablets()
    fake.records = [rec(1)]
    r = TabletReceiver(CFG, tmp_path, EventBus(), fake, wait=lambda s: False,  # type: ignore[arg-type]
                       held=HeldWifi("TV"))  # fmt: skip

    def full(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    r._pull = full  # type: ignore[method-assign]
    r.start()
    assert r._thread is not None
    r._thread.join(5)
    assert r.state == "FAULT" and fake.paused and fake.held
    m: Any = IptvModule()
    m.node = SimpleNamespace(flow=SimpleNamespace(state=None, move=lambda *a, **k: None))
    m.tablet_rx = {CFG.device: r}
    if how == "stop command":
        assert m.tablet_stop(SimpleNamespace(params={"device": CFG.device}))["stopped"]
    else:
        m.safe_stop("test")
    assert ("POST", "/v1/receiver/stop") in [c[:2] for c in fake.calls]
    assert fake.paused == [] and fake.held == [] and r.state == "IDLE"


def test_a_stop_whose_last_seconds_cannot_be_written_still_puts_all_back(tmp_path: Path) -> None:
    """GAP-290: the disk fills at the very end."""
    fake = FakeTablets()
    r = receiver(tmp_path, fake)
    r.start()

    def full(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device")

    r._pull = full  # type: ignore[method-assign]
    r.stop()
    assert ("POST", "/v1/receiver/stop") in [c[:2] for c in fake.calls]
    assert fake.paused == [] and r.state == "IDLE"


def test_a_lost_answer_at_the_end_still_tells_the_tablet_to_stop(tmp_path: Path) -> None:
    """GAP-300: the last pull was not answered and the app was never told to stop: it went
    on receiving, and the router sent it the channel in later tests."""
    fake, bus, seen = FakeTablets(), EventBus(), list[Event]()
    bus.subscribe(seen.append)
    r = TabletReceiver(CFG, tmp_path, bus, fake, wait=lambda s: True)  # type: ignore[arg-type]
    r.start()

    def lost(*_: Any, **__: Any) -> None:
        raise TabletError("tablet app", "timed out")

    r._pull = lost  # type: ignore[method-assign]
    r.stop()
    assert ("POST", "/v1/receiver/stop") in [c[:2] for c in fake.calls]
    assert r.state == "IDLE" and "ZL-TAB-017" not in {e.code for e in seen}
    r.start()
    fake.away = True  # nor the stop: said once
    r.stop()
    assert [e.code for e in seen if e.level == "warn"] == ["ZL-TAB-017"]


def test_a_failed_start_tells_the_tablet_to_stop(tmp_path: Path) -> None:
    """GAP-300: the app had started, only its answer (or the next question's) was lost."""
    fake = FakeTablets()
    real = fake.call

    def call(serial: str, method: str, path: str, params: Any = None) -> Any:
        got = real(serial, method, path, params)
        if path.startswith("/v1/records"):
            raise TabletError("tablet app", "timed out")
        return got

    fake.call = call  # type: ignore[method-assign]
    with pytest.raises(ZlError):
        receiver(tmp_path, fake).start()
    assert ("POST", "/v1/receiver/stop") in [c[:2] for c in fake.calls]
