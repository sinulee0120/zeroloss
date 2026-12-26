"""Does the router ask for a receiver's address and get no answer? (docs/07-network.md 6-3,
20 GAP-322)

2026-12-26 R20261226-163211: tablet-1 got nothing for 13 s. The router had asked by
broadcast "who has tablet-1's address?" (ARP) once a second, 16 times. tablet-2 heard all
of them and tablet-1 none; 4 s after the first one the router stopped sending to tablet-1,
and the stream came back in the second in which tablet-1 itself spoke to the router. A
broadcast comes to every PC on the router's LAN ports too, so a PC on its cable can tell
this for a receiver of any make.

One job: hear on one wired card how often the router asks for the addresses it was given.
An answer goes straight to the router and is never seen here; the sign is the repetition:
who answers is asked once (a router asks at most once a second, RFC 1122 2.3.2.1).
``ROW`` questions or more without a pause of ``PAUSE_S`` = no answer. It only listens
(CAP_NET_RAW, 06 4.3): nothing is sent and nothing is changed.
"""

from __future__ import annotations

import os
import socket
import struct
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from core.blocks.arp_probe import ETH_P_ARP
from core.blocks.time_sync import KEEP_ENV

ROW = 3  # questions in a row: the ones before the last had no answer
PAUSE_S = 2.5  # longer than this since the last question: the row is over
READ_S = 0.5  # how often it looks whether the row or the test is over


@dataclass(frozen=True)
class Asked:
    """A row of the router's questions for one receiver (times of ``time.monotonic``)."""

    name: str
    address: str
    times: int
    first: float
    last: float
    over: bool  # False: it goes on (told once, at the ``ROW``-th question)


class Frames(Protocol):
    def read(self, timeout_s: float) -> bytes | None:
        """One ARP frame, None on timeout."""

    def close(self) -> None: ...


class ArpFrames:
    """The ARP frames one card gets (Linux packet socket; nothing else is copied)."""

    def __init__(self, nic: str) -> None:
        self._sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ARP))
        try:
            self._sock.bind((nic, 0))
        except OSError:
            self._sock.close()
            raise

    def read(self, timeout_s: float) -> bytes | None:
        self._sock.settimeout(timeout_s)
        try:
            return self._sock.recv(2048)
        except TimeoutError:
            return None

    def close(self) -> None:
        self._sock.close()


def question(frame: bytes) -> tuple[str, str] | None:
    """(who asks, for which address) of an ARP question; None for anything else: an answer,
    a probe (from 0.0.0.0) or an announcement (it asks for its own address)."""
    if len(frame) < 42 or frame[12:14] != struct.pack("!H", ETH_P_ARP):
        return None
    _, ptype, _, _, op, _, asks, _, wanted = struct.unpack("!HHBBH6s4s6s4s", frame[14:42])
    if op != 1 or ptype != 0x0800 or asks in (b"\0" * 4, wanted):
        return None
    return socket.inet_ntoa(asks), socket.inet_ntoa(wanted)


class AskWatch:
    def __init__(
        self,
        tell: Callable[[Asked], None],
        frames: Callable[[str], Frames] = ArpFrames,
        platform: str = sys.platform,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.tell = tell  # called on the listening thread
        self._frames, self._clock = frames, clock
        self.supported = platform.startswith("linux")
        self._lock = threading.Lock()
        self._names: dict[str, str] = {}  # address -> the receiver's name
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def listen(self, nic: str, router: str, address: str, name: str) -> str | None:
        """Hear on ``nic`` how often ``router`` asks for ``name`` at ``address``, until
        ``close``. The first call opens the card, the next ones add their receiver.
        None, or why it cannot."""
        if not self.supported or os.environ.get(KEEP_ENV) == "1":
            return None  # automatic tests open no card of this PC
        with self._lock:
            if self._thread is not None:
                self._names[address] = name
                return None
            try:
                source = self._frames(nic)
            except OSError as e:
                return f"cannot listen on {nic}: {e}"
            self._names, self._stop = {address: name}, threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(source, router, self._names, self._stop),
                name="ask-watch", daemon=True)  # fmt: skip
            self._thread.start()
        return None

    def close(self, wait_s: float = 0.0) -> None:
        """The test is over: a row that still goes on is told as it is. The thread ends by
        itself within ``READ_S``; a next test listens anew and does not wait for it."""
        with self._lock:
            thread, self._thread = self._thread, None
            self._stop.set()
        if thread is not None and wait_s:
            thread.join(wait_s)

    def _run(
        self, source: Frames, router: str, names: dict[str, str], stop: threading.Event
    ) -> None:
        rows: dict[str, Asked] = {}
        try:
            while not stop.is_set():
                try:
                    frame = source.read(READ_S)
                except OSError:  # the cable was pulled: the card is heard again later
                    frame = None
                    stop.wait(READ_S)
                now = self._clock()
                for address in [a for a, r in rows.items() if now - r.last > PAUSE_S]:
                    self._over(rows.pop(address))
                asked = question(frame) if frame else None
                if asked is None or asked[0] != router or asked[1] not in names:
                    continue
                address, was = asked[1], rows.get(asked[1])
                row = Asked(names[address], address, was.times + 1 if was else 1,
                            was.first if was else now, now, False)  # fmt: skip
                rows[address] = row
                if row.times == ROW:
                    self.tell(row)
        finally:
            source.close()
            for row in rows.values():
                self._over(row)

    def _over(self, row: Asked) -> None:
        if row.times >= ROW:
            self.tell(Asked(row.name, row.address, row.times, row.first, row.last, True))
