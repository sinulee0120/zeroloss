"""The loop seam of a made file meets exactly (GAP-277, iptv 4.2).

2026-12-18 R20261218-173832 (receiverPC): the T460's player froze with clean packets at
the loop seam. The sender loops the file (``tsp --infinite``) and ``pcradjust`` stamps
the PCR by byte position, moving the PTS by the same amount, so the next loop's first
picture comes one file of *bytes* after the last loop's first. A made 10-minute file was
600.086 s of bytes at its muxrate for 600.000 s of pictures (the muxer sends the last
pictures less far ahead than the first): every seam left 86~119 ms with no picture and
no sound, and the player's sound ran dry ("Audio device underrun") and its picture stopped.

``fit`` makes the bytes last exactly as long as the pictures: it takes out (or puts in)
that many null packets spread over the last seconds and stamps those seconds' PCR at
their new byte positions. Only the tail changes; the pictures' times stay as they are
(the moved data comes that much earlier, as far ahead as the file's start sends it).

A kept file (``fit_kept``) is changed in place, so the new tail is first written whole
beside it (``.seam``): a power cut half way is finished by ``resume`` (GAP-281). It says
which movie it is for (its size and the bytes before the change), so it is never written
into another one of the same name (GAP-294).
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

TS = 188
NULL_PID = 0x1FFF
NULL = bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184
PTS_HZ = 90_000
PCR_HZ = 27_000_000
FRAME_TICKS = 3000  # one picture at the made 30 fps (prepare_command -r 30)
HEAD_S = 3.0  # the first pictures are in this much of the start
TAIL_S = 3.0  # nulls are taken out of (or put into) this much of the end
TAILS_S = (TAIL_S, 10.0, 30.0)  # further back when a hard ending has no nulls (GAP-283)
JOURNAL_MAGIC = b"ZLSEAM2\n"
MARK_BYTES = 64 * 1024  # a journal knows its movie by these bytes before the change
# 2 (GAP-295): a file version 1 could not fit from its last 3 s gets the longer tails
SEAM_VERSION = 2


class SeamError(Exception):
    pass


def _pid(p: bytes | bytearray | memoryview) -> int:
    return ((p[1] & 0x1F) << 8) | p[2]


def _payload_at(p: bytes | bytearray | memoryview) -> int | None:
    afc = (p[3] >> 4) & 3
    if not afc & 1:
        return None
    return 4 if afc == 1 else 5 + p[4]


def _video_pts(p: bytes | bytearray | memoryview) -> int | None:
    """The PTS of a video PES that starts in this packet (90 kHz)."""
    if not p[1] & 0x40:
        return None
    off = _payload_at(p)
    if off is None or off + 14 > TS or bytes(p[off : off + 3]) != b"\x00\x00\x01":
        return None
    if not 0xE0 <= p[off + 3] <= 0xEF or not p[off + 7] & 0x80:
        return None
    b = p[off + 9 : off + 14]
    return ((b[0] >> 1) & 7) << 30 | b[1] << 22 | (b[2] >> 1) << 15 | b[3] << 7 | b[4] >> 1


def _has_pcr(p: bytes | bytearray | memoryview) -> bool:
    return bool(p[3] & 0x20 and p[4] >= 7 and p[5] & 0x10)


def _get_pcr(p: bytes | bytearray | memoryview) -> int:
    base = (p[6] << 25) | (p[7] << 17) | (p[8] << 9) | (p[9] << 1) | (p[10] >> 7)
    return base * 300 + (((p[10] & 1) << 8) | p[11])


def _set_pcr(p: bytearray, pcr: int) -> None:
    base, ext = divmod(pcr, 300)
    base &= (1 << 33) - 1
    p[6:12] = bytes([(base >> 25) & 0xFF, (base >> 17) & 0xFF, (base >> 9) & 0xFF,
                     (base >> 1) & 0xFF, ((base & 1) << 7) | 0x7E | (ext >> 8),
                     ext & 0xFF])  # fmt: skip


def _packets(buf: bytes) -> list[bytes]:
    return [buf[i : i + TS] for i in range(0, len(buf) - TS + 1, TS)]


def gap_packets(path: Path, muxrate_bps: int) -> tuple[int, float]:
    """(packets too many: > 0 take out, < 0 put in; the seam's gap in seconds)."""
    n = path.stat().st_size // TS
    head_n = min(n, int(HEAD_S * muxrate_bps / 8 / TS))
    tail_n = min(n, int(TAIL_S * muxrate_bps / 8 / TS))
    with path.open("rb") as f:
        head = f.read(head_n * TS)
        f.seek((n - tail_n) * TS)
        tail = f.read(tail_n * TS)
    first = [t for p in _packets(head) if (t := _video_pts(p)) is not None]
    last = [t for p in _packets(tail) if (t := _video_pts(p)) is not None]
    if not first or not last:
        raise SeamError("no pictures found at the start or the end")
    pictures_s = (max(last) + FRAME_TICKS - min(first)) / PTS_HZ
    want = round(pictures_s * muxrate_bps / 8 / TS)
    return n - want, n * TS * 8 / muxrate_bps - pictures_s


def fit(path: Path, muxrate_bps: int) -> float:
    """Make the file's bytes last as long as its pictures; returns the gap it had (s).
    For a file still being made: a crash throws that away anyway."""
    gap_s, change = _plan(path, muxrate_bps)
    if change is not None:
        _apply(path, *change)
    return gap_s


def fit_kept(path: Path, muxrate_bps: int) -> float:
    """``fit`` for a finished file. The caller saves the file's new size and then calls
    ``done``; until then ``resume`` can finish the change."""
    gap_s, change = _plan(path, muxrate_bps)
    if change is not None:
        at, data = change
        with path.open("r+b"):  # not ours to write: known before a journal says "half changed"
            pass
        size = path.stat().st_size
        body = at.to_bytes(8, "big") + size.to_bytes(8, "big") + _mark(path, at) + data
        journal = _journal(path)
        try:
            with journal.open("wb") as f:  # a half one is told by its digest (resume)
                f.write(JOURNAL_MAGIC + hashlib.sha256(body).digest() + body)
                f.flush()
                os.fsync(f.fileno())
            _sync_folder(journal.parent)
        except OSError:  # nothing was changed yet
            journal.unlink(missing_ok=True)
            raise
        _apply(path, at, data)
    return gap_s


def _mark(path: Path, at: int) -> bytes:
    """Which movie this is: the bytes just before the change, which it never touches."""
    start = max(0, at - MARK_BYTES)
    with path.open("rb") as f:
        f.seek(start)
        return hashlib.sha256(f.read(at - start)).digest()


def _sync_folder(folder: Path) -> None:
    """The journal's name on the disk before the movie is touched: with only its bytes
    there, a power cut left a torn movie and no journal (GAP-294). Windows cannot flush a
    folder; there a new file's own flush writes its name too."""
    if sys.platform == "win32":
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _journal(path: Path) -> Path:
    return path.with_name(path.name + ".seam")


def pending(path: Path) -> bool:
    return _journal(path).exists()


def resume(path: Path) -> bool:
    """Finish a change that was cut off (the same bytes again). False: there was none, or
    it was for a movie that is no longer here (GAP-294)."""
    try:
        raw = _journal(path).read_bytes()
    except FileNotFoundError:
        return False
    k = len(JOURNAL_MAGIC)
    digest, body = raw[k : k + 32], raw[k + 32 :]
    if raw[:k] != JOURNAL_MAGIC or hashlib.sha256(body).digest() != digest:
        done(path)  # never whole, so the file was not touched yet
        return False
    at, size = int.from_bytes(body[:8], "big"), int.from_bytes(body[8:16], "big")
    mark, data = body[16:48], body[48:]
    sizes = sorted((size, at + len(data)))  # before the change, after it, or on the way
    if not path.exists() or not sizes[0] <= path.stat().st_size <= sizes[1] or (
            _mark(path, at) != mark):  # fmt: skip
        done(path)  # deleted, or another movie has its name now
        return False
    _apply(path, at, data)
    return True


def done(path: Path) -> None:
    _journal(path).unlink(missing_ok=True)


def _apply(path: Path, at: int, data: bytes) -> None:
    with path.open("r+b") as f:
        f.seek(at)
        f.write(data)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def _plan(path: Path, muxrate_bps: int) -> tuple[float, tuple[int, bytes] | None]:
    """(the gap it has, the byte offset and the new bytes from there; None = nothing)."""
    extra, gap_s = gap_packets(path, muxrate_bps)
    if extra == 0:
        return gap_s, None
    for tail_s in TAILS_S:
        try:
            return gap_s, _new_tail(path, muxrate_bps, extra, tail_s)
        except SeamError:
            if tail_s == TAILS_S[-1]:
                raise
    raise AssertionError("not reached")


def _new_tail(path: Path, muxrate_bps: int, extra: int, tail_s: float) -> tuple[int, bytes]:
    n = path.stat().st_size // TS
    tail_n = min(n, int(tail_s * muxrate_bps / 8 / TS))
    start = n - tail_n
    with path.open("rb") as f:
        f.seek(start * TS)
        tail = _packets(f.read(tail_n * TS))
    anchor = next((i for i, p in enumerate(tail) if _has_pcr(p) and _pid(p) != NULL_PID), None)
    if anchor is None:
        raise SeamError("no PCR in the last seconds")
    pcr_pid, pcr0 = _pid(tail[anchor]), _get_pcr(tail[anchor])
    rest = tail[anchor + 1 :]
    if extra > 0:
        nulls = [i for i, p in enumerate(rest) if _pid(p) == NULL_PID]
        if len(nulls) < extra:
            raise SeamError(f"{extra} null packets to take out, {len(nulls)} in the end")
        step = len(nulls) / extra
        drop = {nulls[int(k * step)] for k in range(extra)}
        rest = [p for i, p in enumerate(rest) if i not in drop]
    else:
        step = len(rest) / -extra
        at = {int(k * step) for k in range(-extra)}
        grown: list[bytes] = []
        for i, p in enumerate(rest):
            if i in at:
                grown.append(NULL)
            grown.append(p)
        rest = grown
    out = bytearray()
    for i, p in enumerate([tail[anchor], *rest]):
        q = bytearray(p)
        if i and _pid(q) == pcr_pid and _has_pcr(q):  # its new byte position (GAP-277)
            _set_pcr(q, pcr0 + round(i * TS * 8 * PCR_HZ / muxrate_bps))
        out += q
    return (start + anchor) * TS, bytes(out)
