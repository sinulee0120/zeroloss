"""Hands packets on in sequence order, holding the ones after a gap for the reorder window.

2026-12-05 (R20261205-041321 .. -144516): the TS analysis was fed in arrival order, so a
datagram the router only swapped with its neighbour (``reo``, not an error: 05 2.1, CLAUDE.md
"정렬 창 1,000 ms 안에서 정리된 순서 뒤바뀜은 오류 아님") made CC errors -- every one of 34
seconds with reordering had CC/P1 errors and no loss, a yellow cell and an evidence capture
each. The checks that read the order inside the packets (TS continuity) get them here, after
the same window the sequence tracker waits for a gap (``seq_tracker``).

- ``push`` takes a packet the sequence tracker kept (``SeqTracker.last_ext``); a gap holds
  every later one until it is filled or the window since the first held one ran out (the gap
  is lost: the tracker finalizes it at that same time), then they go on in order.
- A packet older than what was already handed on is dropped (it can only be one the tracker
  had given up: counted late, not fed again).
- ``flush`` hands on everything held, in order (end of measurement, or a new SSRC).

Pure logic: arrival times come from the caller.
"""

from __future__ import annotations

NS_PER_MS = 1_000_000


class InOrder[T]:
    def __init__(self, window_ms: int = 1000) -> None:
        self._window_ns = window_ms * NS_PER_MS
        self._next: int | None = None
        self._held: dict[int, tuple[int, T]] = {}  # ext seq -> (arrival ns, item), by arrival

    @property
    def held(self) -> int:
        return len(self._held)

    def push(self, ext: int, item: T, arrival_ns: int) -> list[T]:
        """Items now in order, this one among them when nothing before it is missing."""
        if self._next is None:
            self._next = ext
        if ext < self._next or ext in self._held:
            return []
        self._held[ext] = (arrival_ns, item)
        return self.release(arrival_ns)

    def release(self, now_ns: int) -> list[T]:
        """Items in order; a gap whose window ran out by ``now_ns`` is skipped."""
        out: list[T] = []
        while self._held and self._next is not None:
            got = self._held.pop(self._next, None)
            if got is not None:
                out.append(got[1])
                self._next += 1
                continue
            oldest = next(iter(self._held.values()))[0]
            if oldest + self._window_ns > now_ns:
                break
            self._next = min(self._held)  # the gap is lost: go on after it
        return out

    def flush(self) -> list[T]:
        """Everything held, in order; the next packet starts a new sequence."""
        out = [self._held[ext][1] for ext in sorted(self._held)]
        self._held.clear()
        self._next = None
        return out
