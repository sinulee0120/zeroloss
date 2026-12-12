"""modules/iptv/receiver/tablet.py with a fake tablet: its records are written and
summarized like a PC receiver's, from the first second with packets and the PAT."""

from __future__ import annotations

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
from modules.iptv.receiver.tablet import TabletConfig, TabletReceiver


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

    def wifi_status(self, serial: str) -> dict[str, Any]:
        return {"std": "11ax", "freq": 5745, "rx_mbps": 1201, "ssid": self.ssid}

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
