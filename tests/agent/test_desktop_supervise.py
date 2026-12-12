"""GAP-224: the installed Agent Desktop starts again when it dies, not after Quit."""

from __future__ import annotations

from typing import Any

from agent.desktop.supervise import CHILD, RESTART_AFTER_S, RESTARTS, START_AGAIN, supervise


def run_with(codes: list[int]) -> tuple[int, list[list[str]], list[float]]:
    calls: list[list[str]] = []
    slept: list[float] = []
    t = {"now": 0.0}

    def run(cmd: list[str]) -> int:
        calls.append(cmd)
        return codes.pop(0)

    def sleep(s: float) -> None:
        slept.append(s)
        t["now"] += s

    code = supervise(["--modules", "m"], run, sleep, lambda: t["now"], lambda _: None)
    return code, calls, slept


def test_a_killed_desktop_starts_again_and_quit_ends_it() -> None:
    code, calls, slept = run_with([-15, 1, 0])  # killed, crashed, then Quit
    assert code == 0 and len(calls) == 3 and slept == [RESTART_AFTER_S] * 2
    assert all(c[-3:] == [CHILD, "--modules", "m"] for c in calls)


def test_a_second_launch_or_quit_is_not_started_again() -> None:
    assert run_with([0]) == (0, [run_with([0])[1][0]], [])


def test_an_update_starts_the_new_build_at_once_and_is_not_counted() -> None:
    code, calls, slept = run_with([START_AGAIN, 0])
    assert code == 0 and len(calls) == 2 and slept == []


def test_updates_one_after_another_are_not_an_endless_restart() -> None:
    """2026-12-05 review: a node left on another build made the new child ask to start
    again at once, every time: the watcher restarted it without a pause, forever."""
    code, calls, slept = run_with([START_AGAIN] * 20)
    assert code == START_AGAIN and len(calls) == RESTARTS + 2  # the first one, then counted
    assert slept == [RESTART_AFTER_S] * RESTARTS


def test_a_desktop_that_keeps_dying_is_left_alone() -> None:
    code, calls, _ = run_with([1] * (RESTARTS + 5))
    assert code == 1 and len(calls) == RESTARTS + 1  # no screen any more: no endless loop


def test_a_stop_for_the_watcher_ends_the_desktop_and_starts_none(monkeypatch: Any) -> None:
    """2026-12-12 (receiverPC, build 1415): SIGTERM ended the watcher and left the Desktop
    child running (the frozen Desktop test waited 15 s for its output to close)."""
    import subprocess
    import sys

    from agent.desktop import supervise as sv

    monkeypatch.setattr(sv, "_stopped", False)
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as p:
        monkeypatch.setattr(sv, "_child", p)
        sv._on_stop(15, None)
        assert p.wait(10) is not None
    assert sv._stopped
    runs: list[list[str]] = []

    def killed(argv: list[str]) -> int:
        runs.append(argv)
        return 143

    assert supervise([], killed, lambda s: None) == 0
    assert len(runs) == 1  # stopped: not started again


def test_an_update_makes_the_watcher_the_new_build_too(monkeypatch: Any) -> None:
    """GAP-261: after an update the watcher stayed the old build until the next login; it
    now replaces itself (exec) and the restart time goes along, so a second ask this soon
    in the new watcher is counted, not another free restart."""
    from agent.desktop import supervise as sv

    monkeypatch.delenv(sv.AGAIN_ENV, raising=False)
    renewed: list[tuple[list[str], str | None]] = []

    def renew(cmd: list[str]) -> None:  # an exec that could not happen: the loop goes on
        import os

        renewed.append((cmd, os.environ.get(sv.AGAIN_ENV)))

    codes = [START_AGAIN, 0]
    code = supervise(["--modules", "m"], lambda c: codes.pop(0), lambda s: None,
                     lambda: 42.0, lambda _: None, renew)  # fmt: skip
    assert code == 0 and len(renewed) == 1
    cmd, at = renewed[0]
    assert cmd[-2:] == ["--modules", "m"] and CHILD not in cmd and at == "42.0"
    assert sv.AGAIN_ENV not in __import__("os").environ  # not left for a later child

    monkeypatch.setenv(sv.AGAIN_ENV, "40.0")  # the new watcher, 2 s after that restart
    renewed.clear()
    codes = [START_AGAIN, 0]
    slept: list[float] = []
    supervise(["x"], lambda c: codes.pop(0), slept.append, lambda: 42.0, lambda _: None, renew)
    assert renewed == [] and slept == [RESTART_AFTER_S]  # counted like a death
