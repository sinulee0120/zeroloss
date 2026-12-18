"""The sender PC's even-spacing sender running late is the sender's trouble (SND-025).

2026-10-22 R20261022-235424: the ProBook's Wi-Fi driver (ath9k) reset storm starved the pacer
for 20 s (late up to 790 ms, queue 15.9 k); the stream reached the T460 4.8 s late and 11
packets were lost, judged as network loss (red) until now.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from modules.iptv.sender import session as s


def test_late_seconds_of_the_pacer_are_told(tmp_path: Path) -> None:
    log = tmp_path / "pace_ch1.log"
    lines = [{"sent": 0, "max_queue": 0, "late_us": 0, "listening": 5000},
             {"sent": 3325, "max_queue": 82, "late_us": 1000},
             {"sent": 1900, "dropped": 0, "max_queue": 3711, "late_us": 790000},
             {"sent": 3362, "dropped": 0, "max_queue": 200, "late_us": 49000},
             {"sent": 3000, "dropped": 325, "max_queue": 340, "late_us": 3000}]  # fmt: skip
    log.write_text("".join(json.dumps({"pace": d}) + "\n" for d in lines), encoding="utf-8")
    told: list[tuple[str, str]] = []
    sess: Any = object.__new__(s.SenderSession)
    sess.cfg = type("C", (), {"ch": 1})()
    sess._pace_log = s._PaceLog(log)
    sess._late_said = False
    sess._event = lambda code, level, text, clears=None: told.append((code, text))
    sess._watch_pace()
    assert told == [
        ("ZL-SND-025", "CH1 sending fell behind real time: 790 ms late, 0 datagrams too late "
                       "for live, not sent"),
        ("ZL-INFO", "CH1 sending on time again"),  # 9c13d67: the late second is over
        ("ZL-SND-025", "CH1 sending fell behind real time: 3 ms late, 325 datagrams too late "
                       "for live, not sent"),  # dropped as too late: the sender's loss
    ]  # fmt: skip
    sess._watch_pace()  # nothing new: nothing told
    assert len(told) == 3


def test_a_held_up_second_says_where(tmp_path: Path) -> None:
    """GAP-276 (2026-12-18 user: "수신기 송신기는 문제가 나오면 안돼"): a pacer second 2 ms or
    more late, below SND-025, says what held it up; its CPU wait counts only above the
    usual (R20261218-173832: ~15 ms of wait in every second)."""
    log = tmp_path / "pace_ch3.log"
    lines = [{"sent": 3300, "max_queue": 90, "late_us": 19700, "send_max_us": 40,
              "wake_late_us": 19800, "cpu_wait_us": 35000, "usual_wait_us": 15000,
              "pushed_off": 0},
             {"sent": 3300, "max_queue": 90, "late_us": 12000, "send_max_us": 11800,
              "wake_late_us": 30},
             {"sent": 3300, "max_queue": 90, "late_us": 2700, "send_max_us": 30,
              "wake_late_us": 2800, "cpu_wait_us": 17600, "usual_wait_us": 15600,
              "pushed_off": 2},
             {"sent": 3300, "max_queue": 82, "late_us": 300}]  # fmt: skip
    log.write_text("".join(json.dumps({"pace": d}) + "\n" for d in lines), encoding="utf-8")
    told: list[tuple[str, str, str]] = []
    sess: Any = object.__new__(s.SenderSession)
    sess.cfg = type("C", (), {"ch": 3})()
    sess._pace_log = s._PaceLog(log)
    sess._late_said = False
    sess._event = lambda code, level, text, clears=None: told.append((code, level, text))
    sess._watch_pace()
    assert told == [
        ("ZL-SND-029", "info", "CH3 sending held up 19.7 ms, no loss: its CPU did not give way "
         "to it (kernel work there) (OS send call 0.0 ms, wake-up 19.8 ms late, waited 35.0 ms "
         "for its CPU (usual 15.0), pushed off 0 times)"),
        ("ZL-SND-029", "info", "CH3 sending held up 12.0 ms, no loss: the OS send call held it "
         "(the card or its queue) (OS send call 11.8 ms, wake-up 0.0 ms late)"),
        ("ZL-SND-029", "info", "CH3 sending held up 2.7 ms, no loss: a task above it took its "
         "CPU (OS send call 0.0 ms, wake-up 2.8 ms late, waited 17.6 ms for its CPU (usual "
         "15.6), pushed off 2 times)"),
    ]  # fmt: skip
