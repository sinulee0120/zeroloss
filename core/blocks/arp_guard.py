"""Each card of this PC answers for its own address only, while a test runs
(docs/07-network.md 6-2, 20 GAP-321).

2026-12-26: a receiver PC can be on the router twice, by cable (control) and by Wi-Fi (the
test). Linux answers "who has <the Wi-Fi address>?" on both cards (``arp_ignore`` 0), so
now and then the router took the cable for the Wi-Fi address and sent the stream there for
up to 52 s: at 65 of 66 renewals of its DHCP lease. The first packets by cable overtook
those still waiting for the air, and the router was blamed for "packets out of order" (97
of the T460's 102). What was measured in those seconds was the cable.

One job, like the time-sync guard: ``hold`` writes the old values down first, then sets
``arp_ignore`` 1 (answer only for an address of the card that was asked) and
``arp_announce`` 2 (ask with that card's own address) on the cards it is given;
``release`` puts back what was written down, also after a crash (it runs at node start).
Only files under ``/proc/sys/net``: nothing is saved in the PC's settings and no link goes
down. The node's CAP_NET_ADMIN is enough to write them (06 4.3). Windows answers for a
card's own address only, by itself: nothing to do there.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
from pathlib import Path

from core.blocks.time_sync import KEEP_ENV

CONF = Path("/proc/sys/net/ipv4/conf")
WANTED = {"arp_ignore": 1, "arp_announce": 2}  # the kernel's ip-sysctl document
OWN_ONLY = "own address only"
AS_BEFORE = "as before"


class ArpGuard:
    def __init__(self, custody: Path, conf: Path = CONF, platform: str = sys.platform) -> None:
        self.custody = custody  # {"cards": {card: {setting: its value before}}} while held
        self.conf = conf
        self.supported = platform.startswith("linux")
        self._lock = threading.Lock()

    def held(self) -> dict[str, dict[str, int]]:
        try:
            cards = json.loads(self.custody.read_text(encoding="utf-8"))["cards"]
            return {str(c): {n: int(v[n]) for n in WANTED if n in v} for c, v in cards.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def hold(self, cards: list[str]) -> dict[str, str]:
        """``{card: OWN_ONLY}`` for each card changed now, or why not. One that is held or
        as strict already is left alone and not named."""
        if not self.supported or os.environ.get(KEEP_ENV) == "1":
            return {}  # automatic tests never change this PC
        with self._lock:
            held, out = self.held(), {}
            new: dict[str, dict[str, int]] = {}
            for card in cards:
                if card in held:
                    continue
                try:
                    now = {name: self._read(card, name) for name in WANTED}
                except (OSError, ValueError) as e:
                    out[card] = f"cannot read it: {e}"
                    continue
                if before := {n: v for n, v in now.items() if v < WANTED[n]}:
                    new[card] = before
            if not new:
                return out
            try:
                self._keep({**held, **new})
            except OSError as e:
                return {**out, **{c: f"cannot keep the record: {e}" for c in new}}
            for card, before in new.items():
                try:
                    for name in before:
                        self._write(card, name, WANTED[name])
                    out[card] = OWN_ONLY
                except OSError as e:
                    out[card] = f"cannot set it: {e}"
                    if self._back(card, before) is None:
                        continue  # as it was: nothing of this card to put back
                held[card] = before
            if len(held) < len(self.held()):
                with contextlib.suppress(OSError):  # written down still: only set again
                    self._keep(held)
            return out

    def release(self) -> dict[str, str]:
        """Every card held (now or before a crash) back as it was; ``{card: AS_BEFORE}`` or
        why not. One that did not go back stays written down for the next try."""
        with self._lock:
            out: dict[str, str] = {}
            left: dict[str, dict[str, int]] = {}
            held = self.held()
            for card, before in held.items():
                if not (self.conf / card).is_dir():
                    continue  # the card was unplugged and its settings went with it
                why = self._back(card, before)
                out[card] = why or AS_BEFORE
                if why:
                    left[card] = before
            if held:
                with contextlib.suppress(OSError):  # written down still: only set again
                    self._keep(left)
            return out

    def _back(self, card: str, before: dict[str, int]) -> str | None:
        """None when done. A value someone else changed meanwhile is theirs."""
        try:
            for name, was in before.items():
                if self._read(card, name) == WANTED[name]:
                    self._write(card, name, was)
        except (OSError, ValueError) as e:
            return f"cannot put it back: {e}"
        return None

    def _read(self, card: str, name: str) -> int:
        return int((self.conf / card / name).read_text(encoding="ascii"))

    def _write(self, card: str, name: str, value: int) -> None:
        (self.conf / card / name).write_text(f"{value}\n", encoding="ascii")

    def _keep(self, cards: dict[str, dict[str, int]]) -> None:
        """The record whole or as it was (GAP-298)."""
        if not cards:
            self.custody.unlink(missing_ok=True)
            return
        self.custody.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.custody.with_name(self.custody.name + ".tmp")
        tmp.write_text(json.dumps({"cards": cards}), encoding="utf-8")
        tmp.replace(self.custody)
