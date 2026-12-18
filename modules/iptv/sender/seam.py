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
"""

from __future__ import annotations

from pathlib import Path

TS = 188
NULL_PID = 0x1FFF
NULL = bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184
PTS_HZ = 90_000
PCR_HZ = 27_000_000
FRAME_TICKS = 3000  # one picture at the made 30 fps (prepare_command -r 30)
HEAD_S = 3.0  # the first pictures are in this much of the start
TAIL_S = 3.0  # nulls are taken out of (or put into) this much of the end
SEAM_VERSION = 1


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
    """Make the file's bytes last as long as its pictures; returns the gap it had (s)."""
    extra, gap_s = gap_packets(path, muxrate_bps)
    if extra == 0:
        return gap_s
    n = path.stat().st_size // TS
    tail_n = min(n, int(TAIL_S * muxrate_bps / 8 / TS))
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
    with path.open("r+b") as f:
        f.seek((start + anchor) * TS)
        f.write(out)
        f.truncate()
    return gap_s
