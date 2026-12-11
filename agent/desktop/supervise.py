"""Agent Desktop starts again when it dies (docs/03-features.md F20, 20 GAP-224).

2026-12-04 (R20261204-232451): Agent Desktop was killed mid-run; the PC player went with
it (as it must, 12 4-3) and nothing started the Desktop again until the next login, so
the PC receiver showed nothing for 35 minutes. The installed Desktop is now a small
watcher that runs the real one as a child: an end the user chose (tray Quit, or a
second launch that found one running) is exit code 0 and ends the watcher too; any
other end (killed, crashed) starts it again after ``RESTART_AFTER_S``, at most
``RESTARTS`` times in ``WINDOW_S`` (a session with no screen any more must not loop).
The watcher makes no Qt application: it must not need the screen it watches for.
"""

from __future__ import annotations

import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Sequence

CHILD = "--child"
START_AGAIN = 75  # the child asks for it: the node was updated, the new build starts now
RESTART_AFTER_S = 5.0  # past the node's 3 s link window: the old Desktop is gone first
RESTARTS = 5
WINDOW_S = 600.0


def own_command() -> list[str]:
    """This program again: the frozen exe, or the module under this Python."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "agent.desktop.app"]


def supervise(
    argv: Sequence[str],
    run: Callable[[list[str]], int] = subprocess.call,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    say: Callable[[str], None] = lambda text: print(text, file=sys.stderr, flush=True),
) -> int:
    """Run the Desktop as a child until it ends the way the user chose (0)."""
    started: deque[float] = deque()
    again_at: float | None = None
    while True:
        code = run([*own_command(), CHILD, *argv])
        if code == 0:
            return 0  # Quit, or another Desktop was already up
        now = clock()
        # after an update (06 11.5 step 7): not a death, the new build starts at once. A
        # second one this soon is counted like a death (2026-12-05 review: a node left on
        # another build, an update that failed halfway, made the new child ask again in a
        # second: an endless restart with no pause)
        if code == START_AGAIN and (again_at is None or now - again_at > WINDOW_S):
            again_at = now
            continue
        while started and now - started[0] > WINDOW_S:
            started.popleft()
        if len(started) >= RESTARTS:
            say(f"Agent Desktop ended {RESTARTS + 1} times in {WINDOW_S:g} s (last exit "
                f"code {code}): not started again until the next login")  # fmt: skip
            return code
        say(f"Agent Desktop ended (exit code {code}): starting it again")
        started.append(now)
        sleep(RESTART_AFTER_S)
