"""GAP-224: the installed Agent Desktop starts again when it dies, not after Quit."""

from __future__ import annotations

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
