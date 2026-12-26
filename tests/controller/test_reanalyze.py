"""Second analysis pass (iptv 2.4, 02 2-13 ``records``, 20 GAP-85): with the 1-second
records in the report folder, the cause candidates are found again on the run clock,
only the analysis fields and the page change, and the verdict stays."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from controller.analysis import reanalyze, seconds_of
from controller.report import write_report

REPO = Path(__file__).resolve().parents[2]
PLAN = {"schema_version": 1, "module": "iptv", "test_type": "pc", "quality": "HD",
        "duration_s": 600, "sender": "tx", "receivers": [{"device": "a", "ch": 1},
                                                        {"device": "b", "ch": 2}]}  # fmt: skip


def run_folder(tmp: Path, lost_b_at: int) -> Path:
    d = tmp / "R20260927-120000"
    (d / "raw" / "a").mkdir(parents=True)
    (d / "raw" / "b").mkdir(parents=True)
    summary: dict[str, Any] = {
        "run_id": d.name, "verdict": "FAIL", "verdict_reason": "planned_time_reached",
        "verdict_details": ["2 red cell(s)"], "with_warnings": False, "not_run": [],
        "planned_s": 600, "actual_s": 600, "test_type": "pc", "quality": "HD", "devices": [],
        "problems": [], "analysis": [], "analysis_pass": "report",
        "analysis_missing": [{"rule": "R-05", "why": "1-second records not fetched yet"}],
    }  # fmt: skip
    write_report(d, summary, PLAN)
    (d / "plan.json").write_text(json.dumps(PLAN))
    (d / "timeline.json").write_text(json.dumps({"a|1": 20.0, "b|2": 20.5}))
    (d / "events.log").write_text("")
    for dev, ch, at in (("a", 1, 300), ("b", 2, lost_b_at)):
        lines: list[dict[str, Any]] = [{"type": "header", "run_id": d.name, "device": dev}]
        lines += [{"type": "s", "e": e, "ch": ch, "lost": 4 if e == at else 0} for e in range(400)]
        (d / "raw" / dev / f"{d.name}_h000.jsonl").write_text(
            "\n".join(json.dumps(x) for x in lines) + "\n{cut"
        )  # a cut last line is skipped
    return d


def test_records_turn_into_candidates_and_the_verdict_stays(tmp_path: Path) -> None:
    d = run_folder(tmp_path, lost_b_at=300)
    assert set(seconds_of(d / "raw")) == {"a|1", "b|2"}
    assert reanalyze(d, REPO / "modules") is True
    s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert s["verdict"] == "FAIL" and s["verdict_details"] == ["2 red cell(s)"]  # untouched
    assert s["analysis_pass"] == "records"
    r05 = next(f for f in s["analysis"] if f["rule"] == "R-05")
    assert r05["devices"] == ["a", "b"] and r05["at_s"] == 320.0  # 300 + offset 20
    assert "R-05" not in {m["rule"] for m in s["analysis_missing"]}
    page = (d / "report.html").read_text(encoding="utf-8")
    assert "Possible causes" in page and "R-05" in page and "with the 1-second records" in page
    assert reanalyze(d, REPO / "modules") is False  # nothing new: the files stay


def test_apart_losses_are_not_together(tmp_path: Path) -> None:
    d = run_folder(tmp_path, lost_b_at=350)
    reanalyze(d, REPO / "modules")
    s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert "R-05" not in [f["rule"] for f in s["analysis"]]


def test_a_fact_that_is_no_cause_has_a_place_of_its_own(tmp_path: Path) -> None:
    """GAP-324 (2026-12-26 user): the signals of two receivers kept jumping for 4 minutes and
    all bad seconds came then. The report tells it under a heading of its own, never in the
    table of causes; without such a fact the heading is not there."""
    d = run_folder(tmp_path, lost_b_at=350)
    reanalyze(d, REPO / "modules")
    page = (d / "report.html").read_text(encoding="utf-8")
    s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert s["analysis_notes"] == [] and "Also seen" not in page

    for dev, ch in (("a", 1), ("b", 2)):
        rows = [{"type": "s", "e": e, "ch": ch, "rx": 3300, "dlo": -7.0,
                 "lost": 40 if dev == "a" and e in (620, 650, 690, 720, 760) else 0, "dhi": -2.0,
                 "rssi": -32 if 600 <= e < 780 and e // 10 % 2 else -36}
                for e in range(3600)]  # fmt: skip
        (d / "raw" / dev / f"{d.name}_h000.jsonl").write_text("\n".join(map(json.dumps, rows)))
    assert reanalyze(d, REPO / "modules") is True
    s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    (note,) = s["analysis_notes"]
    assert note["rule"] == "R-33" and "R-33" not in {f["rule"] for f in s["analysis"]}
    assert s["verdict"] == "FAIL" and s["verdict_details"] == ["2 red cell(s)"]
    page = (d / "report.html").read_text(encoding="utf-8")
    causes, facts = page.split("<h2>Also seen (a fact, not a cause)</h2>")
    assert "Possible causes" in causes and "R-33" not in causes.split("<h2>Possible causes</h2>")[1]
    assert "a 5 of its 5" in facts and "does not clear the router" in facts
    assert (d / "report.pdf").read_bytes().startswith(b"%PDF-1.4")


def test_nothing_to_do_without_records_or_report(tmp_path: Path) -> None:
    d = run_folder(tmp_path, lost_b_at=300)
    for f in (d / "raw").rglob("*.jsonl"):
        f.unlink()
    assert reanalyze(d, REPO / "modules") is False
    assert reanalyze(tmp_path / "missing", REPO / "modules") is False


def test_the_clip_readings_go_to_the_records_pass(tmp_path: Path) -> None:
    """2026-12-11 (R-22's held-and-let-go note): each evidence clip's reading, by device."""
    import json

    from controller.analysis import clips_of

    rx = tmp_path / "raw" / "rx"
    rx.mkdir(parents=True)
    miss = [{"seq": 5, "count": 1, "released": True}]
    (rx / "R_ev_e00010_ch2.json").write_text(
        json.dumps({"e": 10, "ch": 2, "reading": {"missing": miss}}), encoding="utf-8"
    )
    (rx / "R_ev_e00020_ch2.json").write_text(json.dumps({"e": 20, "ch": 2}), encoding="utf-8")
    (rx / "R_ev_e00030_ch2.json").write_text("not json", encoding="utf-8")
    assert clips_of(tmp_path / "raw") == [{"device": "rx", "ch": 2, "e": 10, "missing": miss}]
    assert clips_of(tmp_path / "none") == []
