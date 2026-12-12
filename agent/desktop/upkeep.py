"""Agent Desktop upkeep with no Qt in it (testable anywhere): its own log file
(GAP-265) and seeing reinstalled modules settle (GAP-269)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

MODULE_SETTLE_S = 5.0  # GAP-269: modules unchanged this long after an install = done
LOG_NAME = "desktop.log"
LOG_MAX_BYTES = 1_000_000  # then it becomes desktop.log.1 (one old file kept)


def module_stamps(folder: Path) -> dict[str, int]:
    """Each installed module's ``module.json`` time: it changes when the module is
    installed again (GAP-269)."""
    out: dict[str, int] = {}
    try:
        for m in sorted(folder.iterdir()):
            try:
                out[m.name] = (m / "module.json").stat().st_mtime_ns
            except OSError:
                continue
    except OSError:
        pass
    return out


class ModulesChanged:
    """GAP-269 (2026-12-12 receiverPC, build 1938): after an update the Desktop started
    again as soon as the node did, before the node installed the new modules; it kept
    the old build's player code (or none: GAP-264) until the next start. True once the
    installed modules differ from those this Desktop read and have not changed for
    ``settle_s`` (an install takes a few seconds)."""

    def __init__(self, read: Any, clock: Any, settle_s: float = MODULE_SETTLE_S) -> None:
        self.read, self.clock, self.settle_s = read, clock, settle_s
        self.loaded = read()
        self.seen = self.loaded
        self.since = clock()

    def __call__(self) -> bool:
        now = self.read()
        if now == self.loaded:
            self.seen = now
            return False
        if now != self.seen:
            self.seen, self.since = now, self.clock()
            return False
        return bool(self.clock() - self.since >= self.settle_s)


class _Tee:
    """GAP-265: what goes to stderr goes to the Desktop's own log file too."""

    def __init__(self, *streams: Any) -> None:
        self.streams = [x for x in streams if x is not None]

    def write(self, text: str) -> int:
        for x in self.streams:
            try:
                x.write(text)
                x.flush()
            except (OSError, ValueError):
                pass
        return len(text)

    def flush(self) -> None:
        pass


def keep_log(folder: Path) -> None:
    """GAP-265 (2026-12-12 receiverPC): a Desktop started from a shell or the autostart
    sends stderr nowhere one can read; why it had no player (GAP-264) was lost. stderr is
    also written to ``desktop.log`` in its own folder, one older file kept."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        log = folder / LOG_NAME
        if log.is_file() and log.stat().st_size > LOG_MAX_BYTES:
            log.replace(folder / f"{LOG_NAME}.1")
        sys.stderr = _Tee(sys.stderr, log.open("a", encoding="utf-8"))
    except OSError:
        pass  # no log: the Desktop still runs
