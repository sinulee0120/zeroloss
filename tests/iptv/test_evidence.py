"""F23 evidence (GAP-154): the packets around a trouble second, and its picture."""

from __future__ import annotations

import json
import struct
import time
from pathlib import Path
from typing import Any

import pytest

from core.records.recorder import record_run
from modules.iptv.receiver import evidence as ev

NS = ev.NS
TS = b"\x47" + bytes(187)


def rtp(seq: int) -> bytes:
    return struct.pack("!BBHII", 0x80, 33, seq & 0xFFFF, seq * 3000, 0x1234) + TS * 7


def read_pcap(data: bytes) -> tuple[tuple[int, ...], list[tuple[int, int, bytes]]]:
    head = struct.unpack("<IHHiIII", data[:24])
    out, i = [], 24
    while i < len(data):
        sec, nsec, incl, _ = struct.unpack("<IIII", data[i : i + 16])
        out.append((sec, nsec, data[i + 16 : i + 16 + incl]))
        i += 16 + incl
    return head, out


def test_which_seconds_deserve_evidence() -> None:
    assert ev.trouble({"lost": 1, "cc": 1, "p1": 1}) == ["lost 1", "CC errors 1"]
    assert ev.trouble({"p1": 2}) == ["TR 101 290 P1 2"]
    assert ev.trouble({"pb": "glitch"}) == ["playback glitch"]
    assert ev.trouble({"lost": 0, "cc": 0, "pb": "ok"}) == []


def test_the_pcap_is_what_was_received_with_its_arrival_times() -> None:
    pkts = [(rtp(n), 5 * NS + n * 1000) for n in range(3)]
    head, recs = read_pcap(ev.pcap_bytes(pkts, "239.1.1.1", 5004, to_real_ns=10 * NS))
    assert head[0] == 0xA1B23C4D and head[-1] == ev.LINKTYPE_IPV4  # nanosecond pcap
    assert [(s, n) for s, n, _ in recs] == [(15, 0), (15, 1000), (15, 2000)]
    ip = recs[1][2]
    assert ip[16:20] == bytes([239, 1, 1, 1]) and ip[9] == 17  # UDP to the group
    assert ev._checksum(ip[:10] + b"\0\0" + ip[12:20]) == struct.unpack("!H", ip[10:12])[0]
    assert struct.unpack("!HH", ip[20:24]) == (5004, 5004) and ip[28:] == rtp(1)  # exact


def test_the_video_is_the_ts_inside_the_rtp() -> None:
    assert ev.ts_bytes([(rtp(1), 0), (TS * 2, 0), (b"junk", 0)]) == TS * 7 + TS * 2


class Rig:
    def __init__(self, tmp: Path, free: int = 100_000, render: bool = True) -> None:
        self.drawn: list[tuple[Path, float]] = []
        self.t = 100 * NS
        self.seq = 0

        def draw(ts: Path, jpg: Path, at: float) -> None:
            self.drawn.append((ts, at))
            jpg.write_bytes(b"jpg")

        self.e = ev.Evidence(tmp, "R1", 1, "239.1.1.1", 5004, render=draw if render else None,
                             free_mb=lambda p: free, clock_ns=lambda: self.t)  # fmt: skip
        self.sec = 0

    def second(self, rec: dict[str, Any] | None = None) -> Path | None:
        for _ in range(10):  # 10 packets a second
            self.seq += 1
            self.t += NS // 10
            self.e.feed(rtp(self.seq), self.t)
        self.sec += 1
        written = self.e.on_second({"e": self.sec, **(rec or {})}, self.t)
        for t in self.e.drawing:
            t.join(5)
        return written


def test_a_trouble_second_keeps_10_s_before_and_5_s_after(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    for _ in range(30):
        r.second()
    assert r.second({"lost": 1, "cc": 1}) is None  # e31: the window opens
    got = [r.second() for _ in range(5)]
    path = next(p for p in got if p is not None)
    info = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "R1_ev_e000031_ch1.json" and info["why"] == ["lost 1", "CC errors 1"]
    assert info["pcap"] == "R1_ev_e000031_ch1.pcap" and info["picture"] == "R1_ev_e000031_ch1.jpg"
    _, recs = read_pcap((tmp_path / info["pcap"]).read_bytes())
    assert len(recs) == info["packets"] and 159 <= len(recs) <= 161  # 11 s + 5 s
    ((ts, at),) = r.drawn
    assert not ts.exists()  # the temporary video went with the drawing
    assert 10.0 <= at <= 10.2  # the trouble second starts 10 s into the clip
    assert all(record_run(p.name) == ("R1", None) for p in tmp_path.iterdir())


def test_s30_off_keeps_the_packets_and_no_picture(tmp_path: Path) -> None:
    r = Rig(tmp_path, render=False)
    r.second({"pb": "freeze"})
    path = next(p for p in (r.second() for _ in range(6)) if p is not None)
    info = json.loads(path.read_text(encoding="utf-8"))
    assert info["pcap"] and info["picture"] is None and r.drawn == []


def test_twenty_events_an_hour_then_the_json_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ev, "MIN_GAP_S", 0.0)  # the hour's limit alone
    r = Rig(tmp_path)
    infos = []
    for _ in range(22):
        r.second({"lost": 1})
        infos += [
            json.loads(p.read_text(encoding="utf-8")) for p in (r.second() for _ in range(6)) if p
        ]
    kept = [i for i in infos if i["pcap"]]
    assert len(infos) == 22 and len(kept) == ev.PER_HOUR
    assert "20 events this hour already" in infos[-1]["kept_less"]


def test_a_full_disk_keeps_the_json_only(tmp_path: Path) -> None:
    r = Rig(tmp_path, free=100)
    r.second({"lost": 3})
    info = json.loads(
        next(p for p in (r.second() for _ in range(6)) if p).read_text(encoding="utf-8")
    )
    assert info["pcap"] is None and "100 MB free" in info["kept_less"]


def test_a_stop_writes_the_open_window(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    r.second({"lost": 1})
    path = r.e.flush()
    assert path is not None and json.loads(path.read_text(encoding="utf-8"))["pcap"]
    assert r.e.flush() is None


def test_the_clip_says_which_packet_went_missing_and_how_the_arrivals_paused() -> None:
    """2026-10-16 night run, read by hand from the pcap: groups of ~10 every ~3.3 ms, then
    16.8 ms of nothing and 42554 next -- 42553 never came. The report says it now."""
    ms = 1_000_000
    pk, t = [], 0
    for seq in range(42500, 42553):
        t += 3 * ms if seq % 10 == 0 else 1000  # an aggregate every ~3 ms
        pk.append((rtp(seq), t))
    t += 17 * ms
    pk += [(rtp(42554), t), (rtp(42555), t + 1000)]
    r = ev.reading(pk, mark_ns=t)
    assert r is not None and [m["seq"] for m in r["missing"]] == [42553]
    assert r["missing"][0]["held"] and "RTP 42553 never came" in r["text"]
    assert "17 ms" in r["text"] and "radio retries" in r["text"]
    steady = [(rtp(s), s * ms) for s in (1, 2, 4, 5)]  # a hole with no pause
    r = ev.reading(steady, mark_ns=0)
    assert r is not None and "no pause" in r["text"] and not r["missing"][0]["held"]
    assert ev.reading([(b"not rtp", 1), (b"x", 2)], 0) is None


def test_a_late_packet_is_out_of_order_not_missing() -> None:
    """2026-11-27 R20261127-011120 e1338 (the real order): 51570-51571 came after 51575.
    The receiver counted 2 reordered and 0 lost; the clip said 51570-51575 never came."""
    order = [*range(51560, 51570), 51572, 51573, 51574, 51575, 51570, 51571, 51576, 51577]
    r = ev.reading([(rtp(s), i * 300_000) for i, s in enumerate(order)], mark_ns=0)
    assert r is not None and r["missing"] == [] and r["out_of_order"] == 2
    assert "never came" not in r["text"] and "2 packet(s) came out of order" in r["text"]
    # one of three skipped comes late, across the 16-bit wrap: the other two stay missing
    order = [65533, 65534, 1, 0, 2]
    r = ev.reading([(rtp(s), i * 300_000) for i, s in enumerate(order)], mark_ns=0)
    assert r is not None and [(m["seq"], m["count"]) for m in r["missing"]] == [(65535, 1)]
    order = [10, 14, 12, 15]
    r = ev.reading([(rtp(s), i * 300_000) for i, s in enumerate(order)], mark_ns=0)
    assert r is not None and [(m["seq"], m["count"]) for m in r["missing"]] == [(11, 1), (13, 1)]
    assert r["out_of_order"] == 1
    # the runs in order whatever the set's own order (13 before 11 would read backwards)
    for skipped in ({11, 13}, {65535, 1}, {200, 100, 150}):
        start = min(skipped) if skipped != {65535, 1} else 65535
        got = ev._runs(skipped, start)
        assert got == sorted(got, key=lambda x: (x[0] - start) & 0xFFFF)
    assert ev._runs({65535, 1, 0}, 65535) == [(65535, 3)]


def test_files_at_most_once_a_minute(tmp_path: Path) -> None:
    """2026-10-16 night: 25 clips in 2.5 min (pcap + UHD render each) filled the T460's
    CPU and it dropped 64,038 packets itself. Trouble within a minute: the json only."""
    r = Rig(tmp_path)
    infos = []
    for _ in range(4):  # trouble every 7 s
        r.second({"lost": 1})
        infos += [
            json.loads(p.read_text(encoding="utf-8")) for p in (r.second() for _ in range(6)) if p
        ]
    kept = [i for i in infos if i["pcap"]]
    assert len(infos) == 4 and len(kept) == 1
    assert "less than 60 s ago" in infos[-1]["kept_less"]


def _infos(r: Rig, recs: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    paths = [p for p in (r.second(rec) for rec in recs) if p]
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths]


def test_only_packets_out_of_order_is_told_from_a_loss() -> None:
    assert ev.only_reordered(ev.trouble({"reo": 3, "lost": 0}))
    assert not ev.only_reordered(ev.trouble({"reo": 3, "lost": 1}))
    assert not ev.only_reordered(ev.trouble({"cc": 1})) and not ev.only_reordered([])


def test_a_loss_after_packets_out_of_order_keeps_its_clip(tmp_path: Path) -> None:
    """GAP-296: a second only out of order took the minute's one clip: the loss 20 s later
    had no packets and no picture."""
    r = Rig(tmp_path)
    got = _infos(r, [{"reo": 3}, *[None] * 19, {"lost": 40}, *[None] * 6, {"reo": 1}, *[None] * 6])
    assert [(i["why"], bool(i["pcap"]), bool(i["picture"])) for i in got] == [
        (["reordered 3"], True, True),
        (["lost 40"], True, True),
        (["reordered 1"], False, False),  # it waits its minute, whoever had the last clip
    ]
    assert got[2]["reading"] is None and "less than 60 s ago" in got[2]["kept_less"]


def test_a_loss_inside_that_window_makes_the_event_the_losss(tmp_path: Path) -> None:
    """The loss is counted a second after its packets came out of order: one event, timed at
    the loss, with 10 s before and 5 s after it."""
    r = Rig(tmp_path)
    (info,) = _infos(r, [*[None] * 20, {"reo": 3}, None, {"lost": 40}, *[None] * 6])
    assert info["e"] == 23 and info["why"] == ["reordered 3 (2 s before)", "lost 40"]
    assert info["pcap"] and info["picture"] and 159 <= info["packets"] <= 161
    ((_, at),) = r.drawn
    assert 10.0 <= at <= 10.2


def test_packets_out_of_order_never_use_up_the_losses_clips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ev, "MIN_GAP_S", 0.0)
    r = Rig(tmp_path)
    got = _infos(r, [{"reo": 1}, *[None] * 6] * (ev.PER_HOUR + 2) + [{"lost": 1}, *[None] * 6])
    assert [bool(i["pcap"]) for i in got] == [True] * ev.PER_HOUR + [False] * 2 + [True]
    r.e._hour, r.e._order_bytes = [], ev.PCAP_BUDGET_MB << 19  # half of the room is the losses'
    order, loss = _infos(r, [{"reo": 1}, *[None] * 6, {"lost": 1}, *[None] * 6])
    assert order["pcap"] is None and "pcaps reached" in order["kept_less"] and loss["pcap"]


def test_a_losss_picture_waits_for_one_only_out_of_order(tmp_path: Path) -> None:
    import threading

    r = Rig(tmp_path)
    go, drawn = threading.Event(), list[str]()

    def slow(ts: Path, jpg: Path, at: float) -> None:
        assert go.wait(10)
        drawn.append(jpg.name)
        jpg.write_bytes(b"jpg")

    r.e._render = slow
    paths = []
    for rec in [{"reo": 1}, *[None] * 6, {"lost": 1}, *[None] * 6]:
        r.t += NS
        r.sec += 1
        r.e.feed(rtp(r.sec), r.t)
        paths.append(r.e.on_second({"e": r.sec, **(rec or {})}, r.t))
        for t in r.e.drawing:
            if t.name == "iptv-evidence-write":
                t.join(5)
    go.set()
    for t in r.e.drawing:
        t.join(5)
    assert drawn == ["R1_ev_e000001_ch1.jpg", "R1_ev_e000008_ch1.jpg"]
    assert json.loads(next(p for p in reversed(paths) if p).read_text())["kept_less"] is None


def test_a_primed_clip_says_the_unicast_it_was() -> None:
    """2026-11-27: a primed run's clips said UDP 5004 -> 239.1.1.1:5004 from 0.0.0.0, a
    multicast that never was; the stream came from the sender's port P to this PC's R."""
    pkts = [(rtp(n), 5 * NS + n * 1000) for n in range(2)]
    _, recs = read_pcap(ev.pcap_bytes(pkts, "172.30.1.11", 5104, 0, "100.64.0.1", 5144))
    ip = recs[0][2]
    assert ip[12:16] == bytes([100, 64, 0, 1]) and ip[16:20] == bytes([172, 30, 1, 11])
    assert struct.unpack("!HH", ip[20:24]) == (5144, 5104)
    assert ev._checksum(ip[:10] + b"\0\0" + ip[12:20]) == struct.unpack("!H", ip[10:12])[0]


def test_a_clips_work_rests_by_time_whatever_the_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-10: 0.5 ms every 500 packets was ~30 ms of work between rests on the T460,
    and its receiving fell behind by half while a clip was made. Now 2 ms, then 2 ms."""
    clock = [0.0]
    rests: list[float] = []

    def look() -> float:
        clock[0] += 0.0011  # a slow CPU: 1.1 ms of work between two looks at the clock
        return clock[0]

    monkeypatch.setattr(time, "perf_counter", look)
    monkeypatch.setattr(time, "sleep", rests.append)
    for i in range(32 * 9):
        ev._breathe(i)
    assert rests == [ev.REST_S] * 4  # every 2 ms of work
    assert ev.WORK_S <= 0.002 and ev.REST_S >= ev.WORK_S


def test_a_pause_let_go_at_once_is_said_as_held_by_the_card_or_the_router() -> None:
    """2026-12-11 (R20261211-200116, air capture on t460-rx; user "패턴만 알림"): ~20 ms of
    nothing, then ~70 packets within 2 ms, one short; the router had sent on all along.
    The clip alone cannot tell the card from the router holding it: said, not judged."""
    us = 1000
    pk = [(rtp(s), s * 300 * us) for s in range(1000)]  # 3,333 a second, evenly
    t = pk[-1][1] + 20_000 * us  # 20 ms of nothing; 1000 never comes
    pk += [(rtp(s), t + (s - 1001) * 25 * us) for s in range(1001, 1068)]  # 67 in 1.7 ms
    t = pk[-1][1]
    pk += [(rtp(s), t + (s - 1067) * 300 * us) for s in range(1068, 1500)]
    r = ev.reading(pk, mark_ns=0)
    assert r is not None and [m["seq"] for m in r["missing"]] == [1000]
    m = r["missing"][0]
    assert m["held"] and m["released"] and m["after"] == 68  # and the next steady one
    assert "then 68 packets within 2 ms" in r["text"] and "1 packet(s) short" in r["text"]
    assert "an air capture tells which" in r["text"] and "radio retries" not in r["text"]
    slow = pk[:1000] + [(rtp(s), pk[999][1] + 20_000 * us + (s - 1001) * 300 * us)
                        for s in range(1001, 1500)]  # fmt: skip
    m = ev.reading(slow, mark_ns=0)["missing"][0]  # type: ignore[index]
    assert m["held"] and not m["released"]  # the stream went on as it came: not let go


def test_the_evidence_ffmpeg_takes_two_threads_at_most(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-12 (R20261212-005704): a UHD evidence picture's ffmpeg took 468% of the T460
    (nice does not keep it off idle cores) and the run was "not trustworthy" (PC busy)."""
    from core.blocks import process_runner

    seen: list[list[str]] = []

    class Runner:
        def __init__(self, name: str, argv: list[str], *_a: Any) -> None:
            seen.append(argv)

        def start(self) -> None:
            pass

        def poll(self) -> Any:
            return None

        def stop(self) -> None:
            pass

    monkeypatch.setattr(process_runner, "ProcessRunner", Runner)
    ev.ffmpeg_render(tmp_path, "ffmpeg")(tmp_path / "a.ts", tmp_path / "a.jpg", 9.0)
    argv = seen[0]
    i = argv.index("-threads")
    assert argv[i + 1] == "2" and argv.index("-filter_threads") < argv.index("-i")
