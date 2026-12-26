"""Take the sender PC's spare Wi-Fi down while it sends, and put it back after (GAP-253).

2026-12-12 (R20261212-093722): the ProBook's home-internet Wi-Fi (ath9k, wlo1) reset for
17 s and held up all sending on its wired test card; 2026-10-22 the same storm held the
stream 4.8 s. NET-025 only advised turning it off. 2026-12-12 user: "앱이 끄고 켜게해" --
the app turns it off when the sending starts and back on when it ends.

One job, like the time-sync guard: ``off`` writes the cards down on disk first, then takes
each one down; ``restore_all`` brings back only the cards written down (also after a crash:
it runs at node start). Linux: ``ip link set dev <card> down/up`` -- the node account has
CAP_NET_ADMIN (06 4.3); nmcli and rfkill need a desktop session or root there. Network
Manager joins the network again by itself once the card is up. Windows: ``netsh interface
set interface <name> admin=disabled/enabled`` (the service runs as LocalSystem). Short OS
calls with a time limit only.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.blocks.process_runner import NO_WINDOW
from core.blocks.time_sync import KEEP_ENV

TIMEOUT_S = 10.0

Run = Callable[[list[str]], tuple[int, str]]


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True,
                              errors="replace", timeout=TIMEOUT_S,
                              check=False, creationflags=NO_WINDOW)  # fmt: skip
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return done.returncode, (done.stdout + done.stderr).strip()


def spare_cards(links: list[Any], keep: list[str]) -> list[str]:
    """Wireless cards with an address that is none of ``keep`` (the test card's, the one
    the Controller reaches this PC on). A link is a ``Link`` or its dict."""
    out = []
    for x in links:
        d = x if isinstance(x, dict) else x.to_dict()
        ip = d.get("ip")
        if "wifi" in d and ip and str(ip) not in keep and d.get("nic"):
            out.append(str(d["nic"]))
    return out


class SpareWifi:
    def __init__(self, custody: Path, run: Run = _run, platform: str = sys.platform) -> None:
        self.custody = custody  # {"cards": [...]} while this guard holds them down
        self.run = run
        self.platform = platform
        self._lock = threading.Lock()

    def _argv(self, nic: str, on: bool) -> list[str]:
        if self.platform == "win32":
            return ["netsh", "interface", "set", "interface", f"name={nic}",
                    f"admin={'enabled' if on else 'disabled'}"]  # fmt: skip
        return ["ip", "link", "set", "dev", nic, "up" if on else "down"]

    def held(self) -> list[str]:
        try:
            cards = json.loads(self.custody.read_text(encoding="utf-8")).get("cards")
        except (OSError, ValueError, AttributeError):
            return []
        return [str(c) for c in cards] if isinstance(cards, list) else []

    def off(self, nics: list[str]) -> dict[str, str]:
        """Each card down; ``{card: "off"}`` or why not. Written down before it is touched,
        so a crash in between still brings it back."""
        if os.environ.get(KEEP_ENV) == "1":
            return {}  # automatic tests never change this PC
        with self._lock:
            held = self.held()
            new = [n for n in nics if n not in held]
            if not new:
                return {}
            try:
                self._write(held + new)
            except OSError as e:
                return {n: f"cannot keep the record: {e}" for n in new}
            out = {}
            for nic in new:
                rc, text = self.run(self._argv(nic, False))
                out[nic] = "off" if rc == 0 else (text[-200:] or f"exit {rc}")
            left = [n for n in held + new if n in held or out.get(n) == "off"]
            if left != held + new:
                with contextlib.suppress(OSError):  # still written down: only told "up" again
                    self._write(left)
            return out

    def restore_all(self) -> dict[str, str]:
        """Every card this guard took down back up; ``{card: "on"}`` or why not. A card
        that did not come back stays written down (Reset All tries again)."""
        with self._lock:
            out = {}
            gone = []
            for nic in self.held():
                rc, text = self.run(self._argv(nic, True))
                out[nic] = "on" if rc == 0 else (text[-200:] or f"exit {rc}")
                if rc != 0 and "Cannot find device" in text:  # unplugged: nothing to bring
                    gone.append(nic)
            if out:
                with contextlib.suppress(OSError):  # as above
                    self._write([n for n, v in out.items() if v != "on" and n not in gone])
            return out

    def _write(self, cards: list[str]) -> None:
        """The record whole or as it was: a full disk emptied it, and a card taken down
        before stayed down for good (GAP-298)."""
        if not cards:
            self.custody.unlink(missing_ok=True)
            return
        self.custody.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.custody.with_name(self.custody.name + ".tmp")
        tmp.write_text(json.dumps({"cards": cards}), encoding="utf-8")
        tmp.replace(self.custody)
