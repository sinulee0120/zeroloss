"""GAP-277: the loop seam of a made file meets exactly.

2026-12-18 R20261218-173832 (receiverPC): a made file was 600.086 s of bytes for 600.000 s
of pictures; the looped stream left 86~119 ms with no picture and no sound at every seam
and the T460's player froze with clean packets.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from modules.iptv.sender import seam

RATE = 1_000_000
PKT_S = seam.TS * 8 / RATE
VIDEO = 0x100


def _pes(pts: int) -> bytes:
    b = bytes([0x21 | ((pts >> 29) & 0x0E), (pts >> 22) & 0xFF, ((pts >> 14) & 0xFE) | 1,
               (pts >> 7) & 0xFF, ((pts << 1) & 0xFE) | 1])  # fmt: skip
    head = bytes([0x47, 0x40 | VIDEO >> 8, VIDEO & 0xFF, 0x10])
    pes = b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05" + b
    return head + pes + b"\xaa" * (184 - len(pes))


def _pcr(pcr: int) -> bytes:
    p = bytearray([0x47, VIDEO >> 8, VIDEO & 0xFF, 0x30, 7, 0x10, 0, 0, 0, 0, 0, 0])
    seam._set_pcr(p, pcr)
    return bytes(p) + b"\xbb" * (188 - len(p))


def _made(path: Path, frames: int, extra_s: float) -> None:
    """A stream: a PCR every 10 packets at its byte position, a picture every 1/30 s sent
    0.5 s ahead, nulls between; ``extra_s`` more bytes than pictures (or fewer)."""
    pictures_s = frames / 30
    n = round((pictures_s + extra_s) / PKT_S)
    starts = {}
    for k in range(frames):
        at = round((k / 30) * 0.95 / PKT_S)  # all inside a shorter file too
        starts[at + 1 if at % 10 == 0 else at] = k  # not on a PCR packet
    out = bytearray()
    for i in range(n):
        if i % 10 == 0:
            out += _pcr(round(i * PKT_S * seam.PCR_HZ))
        elif i in starts:
            out += _pes(round((0.5 + starts[i] / 30) * seam.PTS_HZ))
        else:
            out += seam.NULL
    path.write_bytes(bytes(out))


def _times(path: Path) -> tuple[list[int], list[tuple[int, int]]]:
    data = path.read_bytes()
    pts, pcr = [], []
    for i in range(0, len(data), seam.TS):
        p = data[i : i + seam.TS]
        if (t := seam._video_pts(p)) is not None:
            pts.append(t)
        if seam._has_pcr(p) and seam._pid(p) == VIDEO:
            pcr.append((i // seam.TS, seam._get_pcr(p)))
    return pts, pcr


@pytest.mark.parametrize("extra_s", [0.086, -0.04])
def test_the_bytes_last_as_long_as_the_pictures(tmp_path: Path, extra_s: float) -> None:
    path = tmp_path / "made.ts"
    _made(path, 240, extra_s)  # 8 s of pictures
    before_pts, _ = _times(path)
    gap = seam.fit(path, RATE)
    assert gap == pytest.approx(extra_s, abs=PKT_S)
    assert seam.gap_packets(path, RATE)[0] == 0
    n = path.stat().st_size // seam.TS
    assert n * PKT_S == pytest.approx(8.0, abs=PKT_S)  # the next loop's first picture is next
    pts, pcr = _times(path)
    assert pts == before_pts  # every picture kept, at its time
    for i, value in pcr:  # each PCR at its byte position
        assert value == pytest.approx(i * PKT_S * seam.PCR_HZ, abs=seam.PCR_HZ * 1e-6)


def test_a_fitted_file_is_left_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / "made.ts"
    _made(path, 240, 0.0)
    data = path.read_bytes()
    seam.fit(path, RATE)
    assert path.read_bytes() == data


def test_no_pictures_is_said(tmp_path: Path) -> None:
    path = tmp_path / "made.ts"
    path.write_bytes(seam.NULL * 3000)
    with pytest.raises(seam.SeamError):
        seam.fit(path, RATE)


def test_a_file_made_before_is_fitted_once_when_used(tmp_path: Path) -> None:
    """GAP-277: the sender PC's movies were made before the fit (hours of making each);
    the first use fits them in place and says so, and the next use leaves them."""
    import json

    from core.events.bus import Event, EventBus
    from modules.iptv.sender.prepare import Preparer, generated_path

    bus, seen = EventBus(), list[Event]()
    bus.subscribe(seen.append)
    prep = Preparer(tmp_path / "cache", bus, tmp_path / "procs")
    ts = generated_path(prep.folder, "UHD", 1, RATE)
    _made(ts, 240, 0.086)
    desc = {"key": prep._key("UHD", 1, RATE), "check": [], "bytes": ts.stat().st_size,
            "sha256": "old"}  # fmt: skip
    ts.with_suffix(".json").write_text(json.dumps(desc), encoding="utf-8")
    assert prep.ready("UHD", 1, RATE) == ts
    assert seam.gap_packets(ts, RATE)[0] == 0
    now = json.loads(ts.with_suffix(".json").read_text(encoding="utf-8"))
    assert now["seam"] == seam.SEAM_VERSION and now["bytes"] == ts.stat().st_size
    assert now["sha256"] is None and now["seam_gap_ms"] == pytest.approx(86, abs=2)
    assert [e.code for e in seen] == ["ZL-INFO"] and "loop seam fitted" in seen[0].text
    data = ts.read_bytes()
    assert prep.ready("UHD", 1, RATE) == ts  # used again: left as it is
    assert ts.read_bytes() == data and len(seen) == 1
