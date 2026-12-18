"""Agent Desktop starts again when it dies (docs/03-features.md F20, 20 GAP-224).

2026-12-04 (R20261204-232451): Agent Desktop was killed mid-run; the PC player went with
it (as it must, 12 4-3) and nothing started the Desktop again until the next login, so
the PC receiver showed nothing for 35 minutes. The installed Desktop is now a small
watcher that runs the real one as a child: an end the user chose (tray Quit, or a
second launch that found one running) is exit code 0 and ends the watcher too; any
other end (killed, crashed) starts it again after ``RESTART_AFTER_S``, at most
``RESTARTS`` times in ``WINDOW_S`` (a session with no screen any more must not loop).
The watcher makes no Qt application: it must not need the screen it watches for.

2026-12-12 (receiverPC, build 1415): SIGTERM to the watcher ended it at once (Python's
default) and left the Desktop child running, players and all; a stop now ends the child
first and the watcher with it (``_on_stop``).

2026-12-12 (GAP-261, receiverPC after builds 1457 and 1552): after an update the child
came back as the new build but the watcher stayed the old one until the next login, so
a fix in the watcher itself (GAP-255) never reached a running PC. On the update's
restart the watcher now replaces itself with the new build (exec), which starts the new
child; the time of that restart goes along (``AGAIN_ENV``) so a second ask this soon is
still counted.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Sequence

from core.blocks.process_runner import NO_WINDOW

CHILD = "--child"
START_AGAIN = 75  # the child asks for it: the node was updated, the new build starts now
RESTART_AFTER_S = 5.0  # past the node's 3 s link window: the old Desktop is gone first
RESTARTS = 5
WINDOW_S = 600.0
AGAIN_ENV = "ZEROLOSS_DESKTOP_AGAIN_AT"  # monotonic time of the last update restart


_child: subprocess.Popen[bytes] | None = None  # the Desktop now running
_stopped = False  # SIGTERM / SIGHUP came: no restart


def run_child(argv: list[str]) -> int:
    """The Desktop as a child, known to the stop handler while it runs."""
    global _child
    with subprocess.Popen(argv, creationflags=NO_WINDOW) as p:  # Windows: no console
        _child = p
        try:
            return p.wait()
        finally:
            _child = None


def _on_stop(signum: int, frame: object) -> None:
    """A stop for the watcher is one for the Desktop: it ends, nothing starts again."""
    global _stopped
    _stopped = True
    p = _child
    if p is not None and p.poll() is None:
        p.terminate()


def own_command() -> list[str]:
    """This program again: the frozen exe, or the module under this Python."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "agent.desktop.app"]


def renew_self(argv: list[str]) -> None:
    """This watcher becomes the newly installed build (GAP-261); returns only if it can't."""
    try:
        os.execv(argv[0], argv)
    except OSError as e:
        print(f"Agent Desktop watcher stays on its build: {e}", file=sys.stderr, flush=True)


def _again_at() -> float | None:
    try:
        return float(os.environ.pop(AGAIN_ENV))
    except (KeyError, ValueError):
        return None


def supervise(
    argv: Sequence[str],
    run: Callable[[list[str]], int] = run_child,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    say: Callable[[str], None] = lambda text: print(text, file=sys.stderr, flush=True),
    renew: Callable[[list[str]], None] | None = None,
) -> int:
    """Run the Desktop as a child until it ends the way the user chose (0)."""
    started: deque[float] = deque()
    again_at = _again_at()
    if renew is None and run is run_child and getattr(sys, "frozen", False):
        renew = renew_self  # the installed program; tests and a source run stay as they are
    if run is run_child:  # the real one (tests pass their own): a stop reaches the child
        for name in ("SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), _on_stop)
    while True:
        code = run([*own_command(), CHILD, *argv])
        if code == 0 or _stopped:
            return 0  # Quit, another Desktop was already up, or this watcher was stopped
        now = clock()
        # after an update (06 11.5 step 7): not a death, the new build starts at once. A
        # second one this soon is counted like a death (2026-12-05 review: a node left on
        # another build, an update that failed halfway, made the new child ask again in a
        # second: an endless restart with no pause)
        if code == START_AGAIN and (again_at is None or now - again_at > WINDOW_S):
            again_at = now
            if renew is not None:  # GAP-261: the watcher too is the new build now
                os.environ[AGAIN_ENV] = repr(now)
                renew([*own_command(), *argv])
                os.environ.pop(AGAIN_ENV, None)  # still here: it could not, go on as is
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
