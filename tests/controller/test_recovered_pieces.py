"""20 GAP-302 (2026-12-25 review): a test whose Controller was gone is judged from what the PCs
still hold. Those pieces came without the "trouble" every other end works out, so the sender's
own loss was the router's (red, FAIL)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import controller.run as controller_run
from tests.controller.test_full_disk_at_the_end import PLAN, cell
from tests.controller.test_retry_report import _controller, _run

NOW = datetime.now(UTC)
STEP: dict[str, Any] = {"step": "/v1/modules/iptv/receiver/start", "ch": 2, "run_id": "R1"}


def _utc(seconds_ago: float) -> str:
    at = NOW - timedelta(seconds=seconds_ago)
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _line(run_s: float, ago: float, code: str = "ZL-INFO", device: str = "rx",
          **data: Any) -> dict[str, Any]:  # fmt: skip
    return {"code": code, "level": "error" if code != "ZL-INFO" else "info", "text": code,
            "device": device, "ts_utc": _utc(ago), "data": data, "run_s": run_s}  # fmt: skip


def recovered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kept: list[dict[str, Any]],
    late: list[dict[str, Any]],
    times: dict[str, float] | None = None,
) -> Any:
    """R1, killed 300 s ago with ``kept`` in its events.log; the receiver still has a piece
    with 5 lost, and the sender's node ``late`` events. Returns (cell color, reasons, rc)."""
    d = _run(tmp_path, "R1", None, "running")
    (d / "plan.json").write_text(json.dumps(PLAN), encoding="utf-8")
    state = {"run_id": "R1", "status": "running", "devices": ["rx", "tx"]}
    (d / "run-state.json").write_text(json.dumps(state), encoding="utf-8")
    log = [_line(20.0, 300.0, **STEP), *kept]
    (d / "events.log").write_text("".join(json.dumps(x) + "\n" for x in log), encoding="utf-8")
    if times:
        (d / "timeline.json").write_text(json.dumps(times), encoding="utf-8")
    piece = {**cell(0), "run_id": "R1", "seq": 1}
    piece["loss"] = {**piece["loss"], "lost": 5}

    class Client:
        def __init__(self, host: str, port: int, boot: str, name: str = "") -> None:
            self.name = name

        def get(self, path: str, **_: Any) -> dict[str, Any]:
            return {"summaries": [piece] if self.name == "rx" else []}

        def close(self) -> None:
            pass

    monkeypatch.setattr(controller_run, "utc_now", lambda: _utc(0))
    monkeypatch.setattr(controller_run, "NodeClient", Client)
    monkeypatch.setattr(controller_run, "_wait_idle", lambda client: None)
    monkeypatch.setattr(controller_run, "get_heartbeat", lambda client, **_: {
        "ts_utc": _utc(0), "events": late if client.name == "tx" else []})  # fmt: skip
    rc = _controller(tmp_path)
    rc.devices = SimpleNamespace(get=lambda name: SimpleNamespace(host="h", port=1, name=name))
    assert rc.recover_unfinished() == ["R1"]
    (s,) = rc._summaries["rx"]
    color, why = rc._rules.cell_color(s, 50.0)
    return color.value, " ".join(why), rc


def test_a_loss_with_no_trouble_beside_it_stays_the_routers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    color, why, rc = recovered(tmp_path, monkeypatch, [], [])
    assert color == "red" and "network loss 5" in why and rc.result["verdict"] == "FAIL"
    assert rc.collected == [("R1", ["rx", "tx"])]  # its 1-second records come too


def test_the_senders_trouble_before_the_controller_went(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gap = _line(150.0, 170.0, "ZL-SND-016", "tx", from_node=True, run_id="R1", ch=2)
    color, why, rc = recovered(tmp_path, monkeypatch, [gap], [])
    assert color == "purple" and "sender trouble" in why
    assert rc.result["verdict"] == "INCOMPLETE"
    line = json.loads((tmp_path / "R1" / "summaries.jsonl").read_text(encoding="utf-8"))
    assert line["trouble"]["sender_lost"] == 5  # as any other end writes it (02 6)


def test_the_senders_trouble_the_controller_never_heard_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its node still had the event: 170 s ago is second 150 of the test. One from after the
    test is shown, but it is not this test's."""
    late = [{"code": "ZL-SND-016", "level": "error", "text": "gap", "ts_utc": _utc(170.0),
             "data": {"ch": 2}},
            {"code": "ZL-SND-025", "level": "info", "text": "quiet", "ts_utc": _utc(160.0),
             "data": {}}]  # fmt: skip
    color, _, rc = recovered(tmp_path, monkeypatch, [], late)
    assert color == "purple"
    log = (tmp_path / "R1" / "events.log").read_text(encoding="utf-8").splitlines()
    filed = [json.loads(x) for x in log if "SND" in x]
    assert [(x["code"], x["device"], x["data"]["run_id"]) for x in filed] == [
        ("ZL-SND-016", "tx", "R1")]  # fmt: skip
    assert filed[0]["run_s"] == pytest.approx(150.0, abs=0.1)
    assert any(e.code == "ZL-SND-016" and e.device == "tx" for e in rc.said)


def test_trouble_outside_the_piece_takes_nothing_from_the_router(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The piece is seconds 0-300 of the receiver, whose second 0 the live test had measured."""
    late = _line(400.0, 0.0, "ZL-SND-016", "tx", from_node=True, run_id="R1", ch=2)
    color, _, _ = recovered(tmp_path, monkeypatch, [late], [], {"rx|2": 27.0})
    assert color == "red"


def test_an_event_after_the_test_is_not_filed_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PLAN, "duration_s", 60)  # over long before the event
    late = [{"code": "ZL-SND-016", "level": "error", "text": "gap", "ts_utc": _utc(5.0),
             "data": {}}]  # fmt: skip
    _, _, rc = recovered(tmp_path, monkeypatch, [], late)
    assert "SND" not in (tmp_path / "R1" / "events.log").read_text(encoding="utf-8")
    (shown,) = [e for e in rc.said if e.code == "ZL-SND-016"]
    assert shown.data["run_id"] == ""
