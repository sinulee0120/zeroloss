"""Evidence of trouble (docs/03-features.md F23, S-30; 20 GAP-154).

2026-10-10 user: "engineers believe it when they see it broken", "a pcap shows whether a
CC was lost". When a measured second has trouble (lost packets, CC or P1 errors, a
playback glitch, freeze or drop), this keeps what this PC received around it:

- ``<run>_ev_e<second>_ch<ch>.json`` (always): the second, why, the files, the clip times.
- ``<run>_ev_e<second>_ch<ch>.pcap`` (always, F23 "packet clip"): every datagram from
  ``PRE_S`` before that second to ``POST_S`` after it, byte for byte with its arrival
  time (nanoseconds). IP and UDP headers are written from the stream's group and port
  (no sender address is kept per packet); Wireshark shows the RTP sequence numbers and
  each TS packet's CC.
- ``<run>_ev_e<second>_ch<ch>.jpg`` (S-30 On, the screen): the same packets' video
  rendered after the window closed (ffmpeg, lowest priority), 1 s before the trouble to
  3 s after, 4 frames a second in a grid: what the picture was, glitches included,
  wherever the player window was. (F23 planned player snapshots; rendering the received
  packets needs no screen and no player, GAP-154.)

F23 limits: at most ``PER_HOUR`` events an hour keep files (later ones the json only),
pcaps together at most ``PCAP_BUDGET_MB``, the json only when the disk has less than
``FREE_MIN_MB``. The files sit with the 1-second records, so the records retrieval
(02 2-13) brings them to the report folder.

A second whose packets only came out of order keeps files too (GAP-287), but never in the
place of a loss (GAP-296): its clip does not count against a loss's limits, it has half of
the pcaps' room at most, and a loss inside its window makes the event the loss's.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import re
import shutil
import struct
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.blocks import rtp_header
from modules.iptv import record_keys as k

NS = 1_000_000_000
PRE_S = 10.0  # before the second with trouble (F23: 10 s before ~ 5 s after)
POST_S = 5.0  # after it
PER_HOUR = 20
# 2026-10-16 night: 25 events in 2.5 min, each a 72 MB pcap + a UHD software render, filled
# the T460's 4 threads and it dropped 64,038 packets itself. Files at most this often,
# one picture at a time (the next waits its turn or is left out).
MIN_GAP_S = 60.0
PCAP_BUDGET_MB = 5 * 1024  # F23: the evidence folder's limit
FREE_MIN_MB = 2048
BAD_PLAYBACK = ("glitch", "freeze", "drop")
LINKTYPE_IPV4 = 228

Render = Callable[[Path, Path, float], None]  # (ts file, jpg, seconds into the clip)
# 2026-12-12 (R20261212-005704): a UHD evidence picture's ffmpeg took 468% of the T460 (nice
# 19 does not keep it off idle cores); with the desktop's update-manager the PC was "busy"
# (SYS-003, RCV-016) and the run "not trustworthy" from the tool's own evidence work. At
# most this many threads, decoding and filtering
EVIDENCE_THREADS = ["-threads", "2", "-filter_threads", "1"]


def trouble(rec: dict[str, Any]) -> list[str]:
    """Why a 1-second record deserves evidence (empty: it does not)."""
    why = []
    if rec.get(k.LOST):
        why.append(f"lost {rec[k.LOST]}")
    if rec.get(k.REORDERED):  # the router's error too (GAP-271, 287), or this PC's (321)
        own = " (another network card of this PC)" if rec.get(k.OTHER_CARD_REORDERED) else ""
        why.append(f"reordered {rec[k.REORDERED]}{own}")
    if rec.get(k.CC_ERRORS):
        why.append(f"CC errors {rec[k.CC_ERRORS]}")
    if rec.get(k.P1_ERRORS) and not rec.get(k.CC_ERRORS):
        why.append(f"TR 101 290 P1 {rec[k.P1_ERRORS]}")
    if rec.get(k.PLAYBACK) in BAD_PLAYBACK:
        why.append(f"playback {rec[k.PLAYBACK]}")
    return why


def only_reordered(why: list[str]) -> bool:
    """Every packet came, some out of order (nothing lost)."""
    return bool(why) and all(w.startswith("reordered") for w in why)


HELD_FACTOR = 3.0  # a pause this many times the usual time between arrivals
# 2026-12-11 (R20261211-200116, air capture on t460-rx): after each ~20 ms pause about 70
# packets came within 2 ms, the whole pause's worth at once, one packet short; the router
# had sent on all along. A held stream let go at once: by the receiver's card or by the
# router, the clip cannot tell which (user: "패턴만 알림")
RELEASE_MS = 2.0  # the arrivals this soon after the pause ends
RELEASE_SHARE = 0.5  # at least this share of the packets the pause should have had
RELEASE_MIN = 10  # and at least this many


WORK_S = 0.002  # a clip's work goes on at most this long ...
REST_S = 0.002  # ... then rests this long (receiverPC 2026-10-23; by time 2026-12-10)
CLOCK_EVERY = 32  # packets between looks at the clock
_rest = threading.local()


def _breathe(i: int) -> None:
    """A clip is ~53 k packets of Python work; without rests it held the interpreter
    ~1 s and the receiver's 1-second counts went uneven for ~10 s after each save.

    2026-12-10 (R20261205-165529 .. -231659, the T460): a rest of 0.5 ms every 500 packets
    still left each clip's second 7 short by 650-1700 packets, the next one over by as
    many (no loss). On the T460 500 packets are ~30 ms of work; the receive thread gets
    the interpreter back only every 5 ms switch then (one packet each), and 0.5 ms drains
    a few dozen: it fell behind by half while the clip was made. Rests by time, whatever
    the CPU: 2 ms of work, 2 ms for the receiving and the counting to catch up."""
    if i % CLOCK_EVERY:
        return
    now = time.perf_counter()
    since = getattr(_rest, "since", None)
    if i == 0 or since is None:
        _rest.since = now
    elif now - since >= WORK_S:
        time.sleep(REST_S)
        _rest.since = time.perf_counter()


def _behind() -> None:
    """This thread below the receiving ones (Linux: per-thread nice); never raises."""
    if hasattr(os, "setpriority") and hasattr(threading, "get_native_id"):
        with contextlib.suppress(OSError):
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)


def reading(packets: list[tuple[bytes, int]], mark_ns: int) -> dict[str, Any] | None:
    """What the packet clip shows, in words (2026-10-16 user "ㅇㅇ" to: the report should
    say which packet went missing and how the arrivals paused, without Wireshark).
    Missing RTP numbers with the pause around each, out-of-order and duplicates. None:
    not RTP."""
    seqs: list[tuple[int, int]] = []
    for i, (data, t) in enumerate(packets):
        _breathe(i)
        h = rtp_header.parse(data)
        if h is not None:
            seqs.append((h.seq, t))
    if len(seqs) < 2:
        return None
    # between arrival groups (Wi-Fi delivers an aggregate at one instant; 0.1 ms and up)
    steps = [b[1] - a[1] for a, b in itertools.pairwise(seqs) if b[1] - a[1] >= 100_000]
    usual = sorted(steps)[len(steps) // 2] / 1e6 if steps else 0.0
    seen: set[int] = {seqs[0][0]}
    # each jump past the highest number so far, with the numbers it skipped still not come
    # (2026-11-27 R20261127-011120 e1338: 51570-51571 came after 51575, and the old
    # reading, stepping from the last packet, called 51570-51575 lost: none was)
    gaps: list[tuple[int, set[int], dict[str, Any]]] = []
    top, t_top = seqs[0]
    dups = back = 0
    span = (seqs[-1][1] - seqs[0][1]) / 1e9
    rate = (len(seqs) - 1) / span if span > 0 else 0.0  # packets a second in the clip
    for i, (s1, t1) in enumerate(seqs[1:], 1):
        d = (s1 - top) & 0xFFFF
        if s1 in seen:
            dups += 1
        elif d == 0 or d > 0x8000:
            back += 1
            for _, skipped, _ in gaps:
                skipped.discard(s1)
        else:
            if d > 1:
                gap = (t1 - t_top) / 1e6
                came = _came_within(seqs, i, int(RELEASE_MS * 1e6))
                owed = rate * gap / 1000
                gaps.append(((top + 1) & 0xFFFF, {(top + k) & 0xFFFF for k in range(1, d)},
                             {"at_s": round((t_top - mark_ns) / NS, 3), "gap_ms": round(gap, 2),
                              "held": bool(usual and gap >= HELD_FACTOR * usual),
                              "after": came,
                              "released": bool(owed >= RELEASE_MIN
                                               and came >= RELEASE_SHARE * owed)}))  # fmt: skip
            top, t_top = s1, t1
        seen.add(s1)
    missing: list[dict[str, Any]] = []
    for start, skipped, how in gaps:
        for first, count in _runs(skipped, start):
            missing.append({"seq": first, "count": count, **how})
    lines = []
    for m in missing[:5]:
        n = f"RTP {m['seq']}" + (
            f"-{(int(m['seq']) + int(m['count']) - 1) & 0xFFFF}" if m["count"] > 1 else ""
        )
        if m["held"] and m["released"]:
            lines.append(f"{n} never came: nothing arrived for {m['gap_ms']:g} ms, then "
                         f"{m['after']} packets within {RELEASE_MS:g} ms, the pause's worth at "
                         f"once: the stream was held and let go {m['count']} packet(s) short. The "
                         "receiver's Wi-Fi card or the router held it; an air capture tells "
                         "which (the router sending on meanwhile: the card).")  # fmt: skip
        elif m["held"]:
            lines.append(f"{n} never came: nothing arrived for {m['gap_ms']:g} ms (usually "
                         f"{usual:.1f} ms between arrivals), then the next one. The link held "
                         "and gave up on it (radio retries).")  # fmt: skip
        else:
            lines.append(f"{n} never came, with no pause in the arrivals ({m['gap_ms']:g} ms): "
                         "it was gone before the last link.")  # fmt: skip
    if back:
        lines.append(f"{back} packet(s) came out of order.")
    if dups:
        lines.append(f"{dups} packet(s) came twice.")
    return {
        "missing": missing,
        "usual_ms": round(usual, 2),
        "out_of_order": back,
        "duplicates": dups,
        "text": " ".join(lines) or "Every RTP packet in the clip came.",
    }


def _came_within(seqs: list[tuple[int, int]], i: int, ns: int) -> int:
    """How many arrivals from ``seqs[i]`` on came within ``ns`` of it."""
    n, t0 = 0, seqs[i][1]
    for _, t in seqs[i:]:
        if t - t0 > ns:
            break
        n += 1
    return n


def _runs(nums: set[int], start: int) -> list[tuple[int, int]]:
    """Consecutive RTP numbers (mod 2^16) as (first, count), in order from ``start``, the
    first number the jump skipped (all of them come after it, at most 0x7FFF)."""
    order = sorted(nums, key=lambda n: (n - start) & 0xFFFF)
    out: list[tuple[int, int]] = []
    for n in order:
        if out and (out[-1][0] + out[-1][1]) & 0xFFFF == n:
            out[-1] = (out[-1][0], out[-1][1] + 1)
        else:
            out.append((n, 1))
    return out


def _checksum(header: bytes) -> int:
    s: int = sum(struct.unpack("!10H", header))
    s = (s & 0xFFFF) + (s >> 16)
    s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def pcap_bytes(
    packets: list[tuple[bytes, int]],
    group: str,
    port: int,
    to_real_ns: int = 0,
    src: str = "0.0.0.0",
    src_port: int | None = None,
) -> bytes:
    """A nanosecond pcap (LINKTYPE_IPV4) of UDP datagrams to ``group:port`` (a primed
    run: to this PC's address and receive port, from the sender's, iptv 4.5)."""
    dst = bytes(int(x) for x in group.split("."))
    srcb = bytes(int(x) for x in src.split("."))
    sport = port if src_port is None else src_port
    out = [struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, LINKTYPE_IPV4)]
    for ident, (data, t) in enumerate(packets):
        _breathe(ident)
        udp = struct.pack("!HHHH", sport, port, 8 + len(data), 0) + data
        ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), ident & 0xFFFF, 0, 16, 17,
                         0, srcb, dst)  # fmt: skip
        ip = ip[:10] + struct.pack("!H", _checksum(ip)) + ip[12:]
        real = t + to_real_ns
        frame = ip + udp
        out.append(struct.pack("<IIII", real // NS, real % NS, len(frame), len(frame)) + frame)
    return b"".join(out)


def ts_bytes(packets: list[tuple[bytes, int]]) -> bytes:
    """The MPEG-TS inside the datagrams (RTP stripped; TS over UDP as it is)."""
    out = []
    for i, (data, _) in enumerate(packets):
        _breathe(i)
        h = rtp_header.parse(data)
        if h is not None:
            out.append(data[h.payload_offset : h.payload_end])
        elif data[:1] == b"\x47":
            out.append(data)
    return b"".join(out)


class Evidence:
    def __init__(
        self,
        folder: Path,
        run_id: str,
        ch: int,
        group: str,
        port: int,
        render: Render | None = None,
        free_mb: Callable[[Path], int] | None = None,
        clock_ns: Callable[[], int] = time.monotonic_ns,
        sender: tuple[str, int] | None = None,
    ) -> None:
        self.folder, self.run_id, self.ch, self.group, self.port = folder, run_id, ch, group, port
        # primed (iptv 4.5): the stream came unicast from the sender's (address, port P)
        self.sender = sender
        self._render = render
        self._free_mb = free_mb or (lambda p: shutil.disk_usage(p).free // (1 << 20))
        self._clock = clock_ns
        self._ring: deque[tuple[bytes, int]] = deque()
        self._open: dict[str, Any] | None = None  # a window waiting for its POST_S
        # this hour's events with files: (when, only out of order)
        self._hour: list[tuple[int, bool]] = []
        self.taken = 0
        self.pcap_bytes = 0
        self._order_bytes = 0  # of these, the clips of packets only out of order
        self.drawing: list[threading.Thread] = []
        self._order_picture: threading.Thread | None = None  # the last such clip's picture

    def feed(self, data: bytes, arrival_ns: int) -> None:
        self._ring.append((data, arrival_ns))
        keep_from = arrival_ns - int((PRE_S + 1 + POST_S + 1) * NS)
        while self._ring and self._ring[0][1] < keep_from:
            self._ring.popleft()

    def on_second(self, rec: dict[str, Any], now_ns: int) -> Path | None:
        """Call after each measured second with its record. Returns the json written."""
        written = None
        if self._open is not None and now_ns >= self._open["until"]:
            # off the measuring thread (2026-10-16): writing a 72 MB pcap here made the
            # node's 1-second loop ~0.7 s late
            written = self._write(self._open, background=True)
            self._open = None
        why = trouble(rec)
        e, order = int(rec.get(k.ELAPSED, 0)), only_reordered(why)
        had_files = False
        if why and not order and self._open is not None and self._open["order"]:
            # the loss that came with the packets out of order (it is counted a second
            # later): one event, timed at the loss, its clip around it (GAP-296)
            first, self._open = self._open, None
            had_files = not first["less"]
            why = [*(f"{w} ({e - first['e']} s before)" for w in first["why"]), *why]
        if why and self._open is None:  # trouble inside an open window is in its clip
            less = self._less(now_ns, order)
            self._open = {"e": e, "why": why, "order": order, "less": "" if had_files else less,
                          "start": now_ns - int((1 + PRE_S) * NS), "mark": now_ns - NS,
                          "until": now_ns + int(POST_S * NS)}  # fmt: skip
        return written

    def flush(self) -> Path | None:
        """The test stops or the channel changes: an open window is written as it is."""
        if self._open is None:
            return None
        o, self._open = self._open, None
        return self._write(o)

    def _less(self, now_ns: int, order: bool) -> str:
        """Why this event keeps the json only ("": files too). A loss counts the losses'
        clips; one only out of order (``order``) counts them all (GAP-296)."""
        self._hour = [h for h in self._hour if now_ns - h[0] < 3600 * NS]
        counted = [t for t, was_order in self._hour if order or not was_order]
        if counted and now_ns - counted[-1] < MIN_GAP_S * NS:
            return f"the last clip was less than {MIN_GAP_S:g} s ago"
        if len(counted) >= PER_HOUR:
            return f"{PER_HOUR} events this hour already"
        try:
            free = self._free_mb(self.folder)
        except OSError:
            free = 0
        if free < FREE_MIN_MB:
            return f"{free} MB free (needs {FREE_MIN_MB})"
        self._hour.append((now_ns, order))
        return ""

    def _write(self, o: dict[str, Any], background: bool = False) -> Path:
        packets = [p for p in self._ring if o["start"] <= p[1] <= o["until"]]
        stem = f"{self.run_id}_ev_e{o['e']:06d}_ch{self.ch}"
        to_real = time.time_ns() - self._clock()
        path = self.folder / f"{stem}.json"
        if not background:
            self._files(o, packets, stem, to_real)
            return path
        t = threading.Thread(target=self._files, args=(o, packets, stem, to_real),
                             name="iptv-evidence-write", daemon=True)  # fmt: skip
        self._start(t)
        return path

    def _start(self, t: threading.Thread) -> None:
        self.drawing = [*(x for x in self.drawing if x.is_alive()), t]
        t.start()

    def _files(self, o: dict[str, Any], packets: list[tuple[bytes, int]], stem: str,
               to_real: int) -> None:  # fmt: skip
        _behind()  # after the receiving and the counting (a background thread)
        self.folder.mkdir(parents=True, exist_ok=True)
        info: dict[str, Any] = {
            "e": o["e"], "ch": self.ch, "why": o["why"], "packets": len(packets),
            "from_s": -PRE_S - 1, "to_s": POST_S, "group": f"{self.group}:{self.port}",
            **({"path": "primed unicast", "from": f"{self.sender[0]}:{self.sender[1]}"}
               if self.sender else {}),
            "pcap": None, "picture": None, "kept_less": o["less"] or None,
            # one only out of order, with no files: its "why" says it all, and a router that
            # does it all the time would keep this PC reading clips (GAP-296)
            "reading": (reading(packets, o["mark"])
                        if packets and not (o["order"] and o["less"]) else None),
        }  # fmt: skip
        self.taken += 1
        files = not o["less"] and bool(packets)
        if files:
            src, sport = self.sender or ("0.0.0.0", None)
            data = pcap_bytes(packets, self.group, self.port, to_real, src, sport)
            room = (PCAP_BUDGET_MB << 20) - self.pcap_bytes
            if o["order"]:  # half is left for losses (GAP-296)
                room = min(room, (PCAP_BUDGET_MB << 19) - self._order_bytes)
            if len(data) <= room:
                pcap = self.folder / f"{stem}.pcap"
                pcap.write_bytes(data)
                info["pcap"] = pcap.name
                self.pcap_bytes += len(data)
                self._order_bytes += len(data) if o["order"] else 0
            else:
                most = PCAP_BUDGET_MB // 2 if o["order"] else PCAP_BUDGET_MB
                info["kept_less"] = f"pcaps reached {most} MB"
        # one picture at a time; a loss's waits for that of a clip only out of order
        wait = None if o["order"] else self._order_picture
        drawing = any(t.is_alive() for t in self.drawing
                      if t.name == "iptv-evidence" and t is not wait)  # fmt: skip
        if files and self._render is not None and drawing:
            info["kept_less"] = "no picture: the one before was still being made"
        elif files and self._render is not None:
            ts = self.folder / f".{stem}.ts"
            ts.write_bytes(ts_bytes(packets))
            jpg = self.folder / f"{stem}.jpg"
            at = (o["mark"] - packets[0][1]) / NS  # the trouble second's start in the clip
            info["picture"] = jpg.name
            t = threading.Thread(target=self._draw, args=(ts, jpg, at, wait),
                                 name="iptv-evidence", daemon=True)  # fmt: skip
            if o["order"]:
                self._order_picture = t
            self._start(t)
        path = self.folder / f"{stem}.json"
        tmp = path.with_name(path.name + ".tmp")  # the records fetch never sees half a file
        tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def _draw(self, ts: Path, jpg: Path, at_s: float, after: threading.Thread | None) -> None:
        try:
            if after is not None:
                after.join()
            assert self._render is not None
            self._render(ts, jpg, at_s)
        except Exception:  # a picture that cannot be made leaves the pcap and the json
            pass
        finally:
            ts.unlink(missing_ok=True)


def ffmpeg_render(procs_dir: Path, ffmpeg: str = "ffmpeg", seconds: float = 4.0,
                  before: float = 1.0, crop: str = "") -> Render:  # fmt: skip
    """1 s before the trouble to 3 s after, 4 frames a second, 4 x 4 grid, 960 px each
    (a tablet's screen video: its whole ``seconds`` spread over the 16, ``crop`` to the
    picture). Run through process_runner (12 4-3), at the lowest priority on Linux."""
    import sys

    from core.blocks.process_runner import ProcessRunner, ProcState

    def render(ts: Path, jpg: Path, at_s: float) -> None:
        start = max(0.0, at_s - before)
        vf = f"fps={16 / seconds:g},{crop + ',' if crop else ''}scale=960:-2,tile=4x4:padding=4"
        argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *EVIDENCE_THREADS,
                "-ss", f"{start:.2f}", "-i", str(ts), "-t", f"{seconds:g}", "-vf", vf,
                "-frames:v", "1", "-q:v", "3", str(jpg)]  # fmt: skip
        if sys.platform.startswith("linux"):
            argv = ["nice", "-n", "19", *argv]  # the measuring comes first
        runner = ProcessRunner("ffmpeg_evidence", argv, procs_dir)
        runner.start()
        end = time.monotonic() + 120
        while runner.poll() is ProcState.RUNNING and time.monotonic() < end:
            time.sleep(0.2)
        runner.stop()

    return render


FREEZE_NOISE_DB = -60  # freezedetect: below this difference two frames are the same
FREEZE_MIN_S = 0.4  # a held picture this long counts (a 30 fps screen repeats none)
FROZEN_BORDER = "drawbox=x=0:y=0:w=iw:h=ih:color=red@0.9:t=28"
_FREEZE = re.compile(r"freeze_(start|end): ([\d.]+)")
_DURATION = re.compile(r"Duration: (\d+):(\d+):([\d.]+)")

# 2026-12-05 (R20261205-113841 tablet-2: "screen frozen 5.3 s" over a still studio logo
# fading to black, packets clean): a still scene is a held picture to freezedetect. The
# frame marker (bottom-left, digits and the bit row, iptv 3.4) changes every frame, so a
# stretch is frozen only when this corner is still too. A source without the marker
# loses nothing: the corner is then picture, still whenever the whole is
MARKER_CORNER = "crop=iw*0.25:ih*0.12:0:ih*0.88"

ScreenRender = Callable[[Path, Path, float], dict[str, Any]]


def both(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The stretches inside one of ``a`` and one of ``b`` at once (FREEZE_MIN_S or longer)."""
    out = [(max(x0, y0), min(x1, y1)) for x0, x1 in a for y0, y1 in b]
    return [(s, e) for s, e in out if e - s >= FREEZE_MIN_S]


def screen_freezes(text: str, length_s: float) -> list[tuple[float, float]]:
    """freezedetect's lines -> (start, end) seconds; one still frozen at the end ends
    with the video (its length from ffmpeg's own "Duration:" line when ``length_s`` is 0:
    receiverPC 2026-11-01 found "screen frozen -1.7 s" from an open freeze closed at 0)."""
    if length_s <= 0 and (m := _DURATION.search(text)):
        length_s = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    out: list[tuple[float, float]] = []
    start: float | None = None
    for kind, value in _FREEZE.findall(text):
        if kind == "start":
            start = float(value)
        elif start is not None:
            out.append((start, float(value)))
            start = None
    if start is not None and length_s > start:
        out.append((start, length_s))
    # one freeze can come in adjacent pieces (receiverPC 2026-10-31: 1.24-2.27, 2.27-4.93,
    # 4.93-5.97 on one tablet): pieces that touch are one
    merged: list[tuple[float, float]] = []
    for a, b in out:
        if merged and a - merged[-1][1] <= 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def screen_render(procs_dir: Path, ffmpeg: str, crop: str, length_s: float = 0.0
                  ) -> ScreenRender:  # fmt: skip
    """A tablet's screen video as the PCs' grid, with every frame of a frozen stretch in a
    red border (2026-10-31 user: "같은 화면이 보였다는걸 어떻게 알려주면 좋을까": a freeze is
    as big a problem as a glitch, but sixteen near-identical tiles hide it). The frozen
    stretches come from ffmpeg's freezedetect on the picture only; returned as seconds
    into the video."""
    import subprocess
    import sys

    from core.blocks.process_runner import NO_WINDOW

    def freezes(vf: str, video: Path) -> list[tuple[float, float]] | None:
        argv = [ffmpeg, "-hide_banner", "-nostats", *EVIDENCE_THREADS, "-i", str(video), "-vf",
                f"{vf},freezedetect=n={FREEZE_NOISE_DB}dB:d={FREEZE_MIN_S}", "-map", "0:v",
                "-f", "null", "-"]  # fmt: skip
        if sys.platform.startswith("linux"):
            argv = ["nice", "-n", "19", *argv]
        try:
            done = subprocess.run(argv, capture_output=True, text=True,
                                  errors="replace", timeout=120,
                                  check=False, creationflags=NO_WINDOW)  # fmt: skip
            return screen_freezes(done.stderr, length_s)
        except (OSError, subprocess.SubprocessError):
            return None

    def render(video: Path, jpg: Path, at_s: float) -> dict[str, Any]:
        whole = freezes(crop, video) or []
        corner = freezes(f"{crop},{MARKER_CORNER}", video) if whole else []
        # the corner pass failed: keep the whole picture's (no freeze is lost to it)
        frozen = whole if corner is None else both(whole, corner)
        start = max(0.0, at_s - 1.0)  # the grid's own window (ffmpeg_render)
        boxes = ",".join(f"{FROZEN_BORDER}:enable='between(t,{a - start:.2f},{b - start:.2f})'"
                         for a, b in frozen if b > start)  # fmt: skip
        grid_crop = f"{crop},{boxes}" if boxes else crop
        ffmpeg_render(procs_dir, ffmpeg, crop=grid_crop)(video, jpg, at_s)
        return {"frozen": [[round(a, 2), round(b, 2)] for a, b in frozen]}

    return render
