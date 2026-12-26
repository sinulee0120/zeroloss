"""09 CTL-007 [Retry report] (2026-11-22 review: the fix text promised a button that did
not exist): the failed report opens an action with the button, and the button makes the
report again from what the test kept."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import controller.run as controller_run
from controller.actions import ActionBoard
from controller.devices import DeviceList
from controller.run import RunController, RunState, _Unreported
from core.events.bus import Event, EventBus
from core.protocol.envelope import ZlError
from tests.controller.test_full_disk_at_the_end import PLAN, cell

REPO = Path(__file__).resolve().parents[2]


def _controller(tmp_path: Path, state: RunState = RunState.IDLE) -> Any:
    bus = EventBus()
    rc: Any = RunController(DeviceList(tmp_path / "devices.json"), tmp_path, REPO / "modules", bus)
    rc.state, rc.said, rc.collected = state, [], []
    bus.subscribe(rc.said.append)
    rc._on_report = lambda run, devices: rc.collected.append((run, devices))
    return rc


def _run(tmp_path: Path, run_id: str, summary: dict[str, Any] | None, status: str) -> Path:
    d = tmp_path / run_id
    d.mkdir()
    (d / "plan.json").write_text(json.dumps({"module": "iptv"}), encoding="utf-8")
    (d / "run-state.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    if summary is not None:
        (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return d


def test_the_report_is_made_again_from_its_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(controller_run, "write_report",
                        lambda d, result, plan: made.append((d.name, result)))  # fmt: skip
    _run(tmp_path, "R1", {"run_id": "R1", "verdict": "PASS"}, "finished")
    rc = _controller(tmp_path)
    assert rc.retry_report("R1") == "made"
    assert made == [("R1", {"run_id": "R1", "verdict": "PASS"})]
    assert rc.said[-1].data["clears"] == ["ZL-CTL-007"]
    assert rc.collected == [("R1", [])]  # GAP-292: its 1-second records too, as after any


def test_a_failed_recovery_is_run_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(tmp_path, "R2", None, "running")
    rc = _controller(tmp_path)
    again: list[str] = []
    monkeypatch.setattr(rc, "_recover", lambda run_dir, state: again.append(run_dir.name))
    assert rc.retry_report("R2") == "recovered" and again == ["R2"]


def _cells(d: Path, n: int = 2) -> None:
    (d / "plan.json").write_text(json.dumps(PLAN), encoding="utf-8")
    lines = [json.dumps({"node": "rx", **cell(i), "run_id": d.name}) + "\n" for i in range(n)]
    (d / "summaries.jsonl").write_text("".join(lines), encoding="utf-8")


def _verdict(d: Path) -> tuple[str, str]:
    got = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    return got["verdict"], got["verdict_reason"]


def test_a_test_that_had_ended_is_not_a_restart(tmp_path: Path) -> None:
    """GAP-292: its end was seen, only its judging failed: judged by what it was."""
    rc = _controller(tmp_path)
    for run_id, ended, want in (
        ("R1", "planned_time_reached", "PASS"),
        ("R2", "stopped_by_user", "INCOMPLETE"),
        ("R3", "", "INCOMPLETE"),  # this service did not see it end
    ):
        d = _run(tmp_path, run_id, None, "running")
        _cells(d)
        rc._unreported[run_id] = _Unreported(ended)
        assert rc.retry_report(run_id) == "recovered"
        assert _verdict(d) == (want, ended or "controller_restarted")
    d = _run(tmp_path, "R4", None, "running")  # and one whose second cell never came
    _cells(d, 1)
    rc._unreported["R4"] = _Unreported("planned_time_reached")
    rc.retry_report("R4")
    assert _verdict(d) == ("INCOMPLETE", "planned_time_reached")


def test_a_report_that_was_made_is_never_replaced(tmp_path: Path) -> None:
    """GAP-292: only run-state.json could not be written: the retry and the next start of
    this program made a PASS an INCOMPLETE."""
    rc = _controller(tmp_path)
    d = _run(tmp_path, "R1", None, "running")
    _cells(d)
    rc._unreported["R1"] = _Unreported("planned_time_reached")
    rc.retry_report("R1")
    (d / "run-state.json").write_text(json.dumps({"run_id": "R1", "status": "running"}))
    assert _controller(tmp_path).recover_unfinished() == ["R1"]
    assert _verdict(d) == ("PASS", "planned_time_reached")
    assert json.loads((d / "run-state.json").read_text())["status"] == "finished"


def test_a_recovered_test_says_nothing_of_a_later_one(tmp_path: Path) -> None:
    """GAP-292: a later test's (or its idle check's) router, network and baseline were
    written into the report, and over the receiver's baseline."""
    rc = _controller(tmp_path)
    d = _run(tmp_path, "R1", None, "running")
    _cells(d)
    rc._baseline, rc._nat, rc._wan_ip = True, True, "10.9.9.9"
    rc._not_via, rc._dut_info = ["rx uses another network"], {"model": "OTHER"}
    rc._unreported["R1"] = _Unreported("planned_time_reached")
    rc.retry_report("R1")
    got = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert got["test_network"] == "router" and rc.baselines.all() == {}
    assert got["dut"]["wan_ip"] is None and got["dut"]["mode_detected"] is None
    assert "OTHER" not in json.dumps(got) and "another network" not in json.dumps(got)


def test_a_baseline_without_all_its_data_is_not_kept(tmp_path: Path) -> None:
    rc = _controller(tmp_path)
    d = _run(tmp_path, "R1", None, "running")
    _cells(d)
    plan = {**PLAN, "settings": {"S-54": "Baseline (no router)"}}
    (d / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    state = {"run_id": "R1", "status": "running", "devices": ["rx"]}  # it does not answer
    (d / "run-state.json").write_text(json.dumps(state), encoding="utf-8")
    rc._unreported["R1"] = _Unreported("planned_time_reached")
    rc.retry_report("R1")
    assert _verdict(d) == ("INCOMPLETE", "planned_time_reached") and rc.baselines.all() == {}


def test_the_problem_stays_while_another_report_is_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-293: two tests without a report; the first retry closed the problem of both."""
    monkeypatch.setattr(controller_run, "write_report", lambda d, result, plan: None)
    rc = _controller(tmp_path)
    for run_id in ("R1", "R2"):
        _run(tmp_path, run_id, {"run_id": run_id, "verdict": "PASS"}, "finished")
        rc._report_failed(run_id, "x")
    rc.retry_report("R1")
    assert "clears" not in rc.said[-1].data
    rc.retry_report("R2")
    assert rc.said[-1].data["clears"] == ["ZL-CTL-007"]


@pytest.mark.parametrize("run_id", ["", "..", "R9", "../R1"])
def test_only_a_kept_test_and_only_between_tests(tmp_path: Path, run_id: str) -> None:
    _run(tmp_path, "R1", {"run_id": "R1"}, "finished")
    with pytest.raises(ZlError):
        _controller(tmp_path).retry_report(run_id)
    with pytest.raises(ZlError) as e:
        _controller(tmp_path, RunState.RUNNING).retry_report("R1")
    assert e.value.code == "ZL-RUN-012"


def test_the_failed_report_opens_the_retry_button() -> None:
    board = ActionBoard(grace=False)
    data = {"run_id": "R1", "choose": "retry_report", "choices": [{"id": "R1", "label": "x"}]}
    board(Event("ZL-CTL-007", "error", "The report of R1 could not be made", data=data))
    row = board.snapshot()["actions"][0]
    assert row["action_id"] == "human.report.retry" and row["choose"] == "retry_report"
    assert [c["id"] for c in row["choices"]] == ["R1"]
    board(Event("ZL-INFO", "info", "made", data={"clears": ["ZL-CTL-007"]}))
    assert board.snapshot()["waiting"] == 0
