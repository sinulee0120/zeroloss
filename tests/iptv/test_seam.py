"""GAP-277: the loop seam of a made file meets exactly.

2026-12-18 R20261218-173832 (receiverPC): a made file was 600.086 s of bytes for 600.000 s
of pictures; the looped stream left 86~119 ms with no picture and no sound at every seam
and the T460's player froze with clean packets.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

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


def _kept(tmp_path: Path, extra_s: float = 0.086) -> tuple[Any, Path, list[Any]]:
    import json

    from core.events.bus import EventBus
    from modules.iptv.sender.prepare import Preparer, generated_path

    bus, seen = EventBus(), list[Any]()
    bus.subscribe(seen.append)
    prep = Preparer(tmp_path / "cache", bus, tmp_path / "procs")
    ts = generated_path(prep.folder, "UHD", 1, RATE)
    _made(ts, 240, extra_s)
    desc = {"key": prep._key("UHD", 1, RATE), "check": [], "bytes": ts.stat().st_size}
    ts.with_suffix(".json").write_text(json.dumps(desc), encoding="utf-8")
    return prep, ts, seen


@pytest.mark.parametrize("cut", ["half written", "before the description"])
def test_a_fit_cut_off_half_way_is_finished_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    """GAP-281 (2026-12-25 audit, on a copy of a real movie): the power went half way
    through the write in place; the next start sent the torn file as good."""
    from core.events.bus import EventBus
    from modules.iptv.sender.prepare import Preparer

    prep, ts, _ = _kept(tmp_path)
    whole = tmp_path / "whole.ts"
    whole.write_bytes(ts.read_bytes())
    seam.fit(whole, RATE)
    good = whole.read_bytes()

    def torn(path: Path, at: int, data: bytes) -> None:
        with path.open("r+b") as f:
            f.seek(at)
            f.write(data[: len(data) // 2] if cut == "half written" else data)
            if cut != "half written":
                f.truncate()
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(seam, "_apply", torn)
        with pytest.raises(KeyboardInterrupt):
            prep.ready("UHD", 1, RATE)
    assert ts.read_bytes() != good or cut != "half written"
    again = Preparer(tmp_path / "cache", EventBus(), tmp_path / "procs")
    assert again.ready("UHD", 1, RATE) == ts
    assert ts.read_bytes() == good
    assert [p.name for p in ts.parent.iterdir() if ".seam" in p.name] == []


def test_a_fit_that_cannot_be_saved_leaves_the_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-281: a full or read-only disk: the movie is sent as it was, said once."""
    prep, ts, seen = _kept(tmp_path)
    before = ts.read_bytes()
    real = Path.open

    def full(self: Path, mode: str = "r", *a: object, **k: object) -> object:
        if "w" in mode:
            raise OSError(28, "No space left on device")
        return real(self, mode, *a, **k)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "open", full)
    for _ in range(3):
        assert prep.ready("UHD", 1, RATE) == ts
    monkeypatch.undo()
    assert ts.read_bytes() == before
    assert len(seen) == 1 and "could not be fitted" in seen[0].text


def test_nulls_from_further_back_when_the_end_has_none(tmp_path: Path) -> None:
    """GAP-283: a movie that ends on a hard scene has no null packets in its last seconds."""
    path = tmp_path / "made.ts"
    _made(path, 240, 0.086)
    data = bytearray(path.read_bytes())
    n = len(data) // seam.TS
    for i in range(n - int(3.5 / PKT_S), n):  # the last 3.5 s: no nulls, private data
        if seam._pid(data[i * seam.TS : i * seam.TS + 4]) == seam.NULL_PID:
            data[i * seam.TS + 1 : i * seam.TS + 3] = bytes([0x01, 0x23])
    path.write_bytes(bytes(data))
    seam.fit(path, RATE)
    assert seam.gap_packets(path, RATE)[0] == 0


# --- 2026-12-25 review of the change in place (GAP-294, GAP-295, GAP-301)


def _cut_off(prep: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The power goes just before the movie is written: only the journal is there."""

    def dead(path: Path, at: int, data: bytes) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(seam, "_apply", dead)
        with pytest.raises(KeyboardInterrupt):
            prep.ready("UHD", 1, RATE)


@pytest.mark.parametrize("left", ["a longer cut", "a shorter one", "as long", "deleted"])
def test_a_journal_is_never_written_into_another_movie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: str
) -> None:
    """GAP-294: the person put another movie there under the same name; the next use wrote the
    old one's tail into it and cut it off there."""
    prep, ts, _ = _kept(tmp_path)
    _cut_off(prep, monkeypatch)
    assert seam.pending(ts)
    if left == "deleted":
        ts.unlink()
    elif left == "as long":
        ts.write_bytes(ts.read_bytes().replace(b"\xff" * 100, b"\xfe" * 100))
    else:  # the same bytes as far as they go
        _made(ts, 300 if left == "a longer cut" else 30, 0.0)
    other = ts.read_bytes() if ts.exists() else None
    assert seam.resume(ts) is False and not seam.pending(ts)
    assert (ts.read_bytes() if ts.exists() else None) == other


def test_a_half_written_journal_is_dropped_and_the_movie_is_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-294: it has its last name from the start (no .tmp that a start-up deletes as
    rubbish); its digest tells a half one, and then the movie was not touched yet."""
    prep, ts, _ = _kept(tmp_path)
    before = ts.read_bytes()
    _cut_off(prep, monkeypatch)
    journal = ts.with_name(ts.name + ".seam")
    assert [p.name for p in ts.parent.iterdir() if ".seam" in p.name] == [journal.name]
    journal.write_bytes(journal.read_bytes()[:-100])
    assert seam.resume(ts) is False and not journal.exists()
    assert ts.read_bytes() == before
    assert prep.ready("UHD", 1, RATE) == ts and seam.gap_packets(ts, RATE)[0] == 0


def test_a_movie_this_account_may_not_write_is_sent_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-294: ``sudo cp`` of the offline kit leaves the movie root's (mode 644). The journal
    was written first, so it counted as half changed for good and was never sent."""
    prep, ts, seen = _kept(tmp_path)
    before = ts.read_bytes()
    real = Path.open

    def not_ours(self: Path, mode: str = "r", *a: Any, **k: Any) -> Any:
        if self == ts and ("+" in mode or "w" in mode):
            raise PermissionError(13, "Permission denied")
        return real(self, mode, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(Path, "open", not_ours)
        for _ in range(3):
            assert prep.ready("UHD", 1, RATE) == ts
    assert ts.read_bytes() == before and not seam.pending(ts)
    assert [e.code for e in seen] == ["ZL-SND-030"]
    # GAP-295: the disk's refusal is not the movie's: fitted once it is ours to write
    assert prep.ready("UHD", 1, RATE) == ts and seam.gap_packets(ts, RATE)[0] == 0


def test_one_that_version_1_could_not_fit_gets_the_longer_tails(tmp_path: Path) -> None:
    """GAP-295: its description said "done" (seam 1) and the reason; a fitted one stays."""
    import json

    prep, ts, _ = _kept(tmp_path)
    desc_path = ts.with_suffix(".json")
    desc = json.loads(desc_path.read_text(encoding="utf-8"))
    old = desc | {"seam": 1, "seam_error": "5 null packets to take out, 0 in the end"}
    desc_path.write_text(json.dumps(old), encoding="utf-8")
    assert prep.ready("UHD", 1, RATE, fit=False) is None  # there is work left
    assert prep.ready("UHD", 1, RATE) == ts and seam.gap_packets(ts, RATE)[0] == 0
    now = json.loads(desc_path.read_text(encoding="utf-8"))
    assert now["seam"] == seam.SEAM_VERSION and now["seam_error"] is None
    data = ts.read_bytes()
    desc_path.write_text(json.dumps(now | {"seam": 1}), encoding="utf-8")
    assert prep.ready("UHD", 1, RATE, fit=False) == ts and ts.read_bytes() == data


def test_one_that_cannot_be_fitted_is_said_once_and_never_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prep, ts, seen = _kept(tmp_path)
    tries = []

    def never(path: Path, muxrate_bps: int) -> float:
        tries.append(path)
        raise seam.SeamError("7 null packets to take out, 0 in the end")

    monkeypatch.setattr(seam, "fit_kept", never)
    for _ in range(3):
        assert prep.ready("UHD", 1, RATE) == ts
    assert len(tries) == 1 and [e.code for e in seen] == ["ZL-SND-030"]


def test_a_half_changed_movie_is_not_sent_not_listed_and_said_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-281, GAP-294: the disk refuses the rest. It is no file to send, and used as a
    source it is not made into another one either."""
    prep, ts, seen = _kept(tmp_path)
    whole = tmp_path / "whole.ts"
    whole.write_bytes(ts.read_bytes())
    seam.fit(whole, RATE)

    def torn(path: Path, at: int, data: bytes) -> None:
        with path.open("r+b") as f:
            f.seek(at)
            f.write(data[: len(data) // 2])
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as m:
        m.setattr(seam, "_apply", torn)
        for _ in range(3):
            assert prep.ready("UHD", 1, RATE) is None
        assert prep.made() == [] and prep.made_as_is(ts) is None
        assert [e.code for e in seen] == ["ZL-SND-030"] and "not sent" in seen[0].text
        assert prep.request("UHD", RATE, [2], {2: ts}) == [{"ch": 2, "state": "queued"}]
        prep._worker.join(20)
        (job,) = prep.status()["channels"]
        assert job["state"] == "failed" and seen[-1].code == "ZL-SND-020"
        assert "half written" in seen[-1].text
    assert prep.ready("UHD", 1, RATE) == ts  # the disk works again
    assert ts.read_bytes() == whole.read_bytes()
    assert [m["ch"] for m in prep.made()] == [1]


def test_a_start_never_waits_for_a_fit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GAP-301: three movies' fits under the lock took longer than the Controller waits (10 s):
    "Cannot reach the sender" and the Start rolled back, and no heartbeat meanwhile."""
    import threading
    import time

    prep, ts, _ = _kept(tmp_path)
    gate, real = threading.Event(), seam.fit_kept

    def slow(path: Path, muxrate_bps: int) -> float:
        assert gate.wait(20)
        return real(path, muxrate_bps)

    monkeypatch.setattr(seam, "fit_kept", slow)
    began = time.monotonic()
    assert prep.request("UHD", RATE, [1]) == [{"ch": 1, "state": "queued"}]
    assert prep.status()["busy"] and time.monotonic() - began < 5
    gate.set()
    prep._worker.join(20)
    (job,) = prep.status()["channels"]
    assert job["state"] == "ready" and seam.gap_packets(ts, RATE)[0] == 0
    assert prep.request("UHD", RATE, [1]) == [{"ch": 1, "state": "ready"}]


def test_a_new_video_that_cannot_be_fitted_is_said_and_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-283: hours of making ended in "failed" for a gap that a file made before may have."""
    from core.events.bus import EventBus
    from modules.iptv.sender import prepare

    def encode(self: Any, job: Any, q: Any, part: Path, progress: Path) -> float:
        _made(part, 240, 0.086)
        return 8.0

    def never(path: Path, muxrate_bps: int) -> float:
        raise seam.SeamError("7754 null packets to take out, 0 in the end")

    monkeypatch.setattr(prepare.Preparer, "_encode", encode)
    monkeypatch.setattr(prepare.Preparer, "_check_markers", lambda *a: [])
    monkeypatch.setattr(prepare, "check_prepared", lambda *a: [])
    monkeypatch.setattr(prepare, "end_problems", lambda *a: [])
    monkeypatch.setattr(seam, "fit", never)
    bus, seen = EventBus(), list[Any]()
    bus.subscribe(seen.append)
    prep = prepare.Preparer(tmp_path / "cache", bus, tmp_path / "procs")
    prep.request("UHD", RATE, [1])
    assert prep._worker is not None
    prep._worker.join(20)
    assert [j["state"] for j in prep.status()["channels"]] == ["ready"]
    assert [(e.code, e.level) for e in seen] == [("ZL-SND-030", "warn"), ("ZL-INFO", "info")]
    ts = prep.ready("UHD", 1, RATE)  # and it is not tried again at every Start
    assert ts is not None and seam.gap_packets(ts, RATE)[0] != 0 and len(seen) == 2


def test_the_tails_are_what_the_specification_says() -> None:
    """G-16: docs/modules/iptv.md 4.2 names the seconds that are looked through."""
    text = Path("docs/modules/iptv.md").read_text(encoding="utf-8")
    assert " → ".join(f"{t:g}초" for t in seam.TAILS_S) in text
