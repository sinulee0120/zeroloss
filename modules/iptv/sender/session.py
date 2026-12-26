"""IPTV sender for one channel (docs/modules/iptv.md 4.4, 6; docs/05-standards.md 2.1-2).

Start: prepared file must exist (SND-001) -> launch tsp -> "stable" = rate within +-1 %
of the target for 3 seconds in a row, within 10 s (SND-019); otherwise tsp is stopped
and the start is rolled back. Running: the rate is read every second from tsp's own
report; a stall is SND-016, slow sending SND-017. If tsp dies it is restarted once
(SND-005); a second death ends in FAULT. Stop: tsp is stopped and confirmed.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, Any

from core.blocks import priority, udp_pacer
from core.blocks.process_runner import ProcessRunner, ProcState, StartError, StopError
from core.blocks.unicode_path import find_file
from core.events.bus import Event, EventBus, Level
from core.lifecycle.state_flow import State, StateFlow
from core.protocol.envelope import ZlError
from modules.iptv.sender import shaper
from modules.iptv.sender.commands import DEFAULT_TTL, new_ssrc, parse_rate, send_command

STABLE_SECONDS = 3
STABLE_TOLERANCE = 0.01
START_LIMIT_S = 10.0
SLOW_TOLERANCE = 0.01  # SND-017 "slow" (yellow)
# SND-025: the even-spacing sender sent a datagram this late against real time (2026-10-22:
# the ProBook's Wi-Fi driver reset storm starved it 20 s, the stream reached the receiver
# 4.8 s late and 11 packets were lost -- judged as the network's until now)
PACE_LATE_MS = 50.0
UNSTABLE_TOLERANCE = 0.05  # SND-016 "unstable" (purple window, 05 5.2 / 5.3)


def _held_where(d: dict[str, Any], late_ms: float) -> str:
    """GAP-276 (2026-12-18 user: "수신기 송신기는 문제가 나오면 안돼"): what held the pacer
    up in a late second, from what it measured itself. Its CPU wait is a sum over the
    second's wake-ups (~15 ms on the ProBook), so only what is above the on-time seconds'
    usual counts (senderPC R20261218-173832: 17.6 ms in late seconds, no baseline)."""
    send, wake = float(d.get("send_max_us") or 0) / 1000, float(d.get("wake_late_us") or 0) / 1000
    cpu, usual = d.get("cpu_wait_us"), d.get("usual_wait_us")
    pushed = int(d.get("pushed_off") or 0)
    extra = (float(cpu) - float(usual)) / 1000 if cpu is not None and usual is not None else None
    seen = f"OS send call {send:.1f} ms, wake-up {wake:.1f} ms late"
    if cpu is not None:
        seen += f", waited {float(cpu) / 1000:.1f} ms for its CPU"
        if usual is not None:
            seen += f" (usual {float(usual) / 1000:.1f})"
        seen += f", pushed off {pushed} times"
    if send >= late_ms / 2:
        why = "the OS send call held it (the card or its queue)"
    elif pushed and extra is not None and extra >= late_ms / 2:
        why = "a task above it took its CPU"
    elif extra is not None and extra >= late_ms / 2:
        why = "its CPU did not give way to it (kernel work there)"
    elif wake >= late_ms / 2:
        why = "it woke late (no extra wait for its CPU was counted)"
    else:
        why = "held while running (interrupt work or the firmware)"
    return f"{why} ({seen})"


@dataclass(frozen=True)
class SenderConfig:
    ch: int
    file: Path
    dest_ip: str
    port: int
    muxrate_bps: int
    ttl: int = DEFAULT_TTL
    local_address: str | None = None
    source: str = "file"  # file / generated / generated_fallback (02 5)
    tsp: str = "tsp"
    start_limit_s: float = START_LIMIT_S
    local_port: int | None = None  # primed mode: send from the port P (iptv 4.5)
    tag: str = ""  # primed mode: "_f0" / "_f1", one run record and log per flow
    slot: int | None = None  # primed mode: the receiver this flow is for (its place, 2026-11-26)
    label: str = ""  # primed mode: "flow 0 slot 1", said after "CHn" in this flow's events
    paced: bool = True  # GAP-160: one datagram every len*8/rate, not tsp's ~9 ms bursts


class _PaceLog:
    """Reads the even-spacing sender's new per-second lines ({"pace": {...}})."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._f: IO[bytes] | None = None
        self._partial = b""

    def new(self) -> list[dict[str, Any]]:
        if self._f is None:
            if not self.path.exists():
                return []
            self._f = self.path.open("rb")
        data = self._partial + self._f.read()
        *lines, self._partial = data.split(b"\n")
        out = []
        for raw in lines:
            try:
                d = json.loads(raw.decode("utf-8", errors="replace")).get("pace")
            except (ValueError, AttributeError):
                continue
            if isinstance(d, dict) and "listening" not in d:
                out.append(d)
        return out

    def close(self) -> None:
        if self._f is not None:
            self._f.close()
            self._f = None


class _RateLog:
    """Reads new rate lines from the tsp log file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._f: IO[bytes] | None = None
        self._partial = b""

    def new_rates(self) -> list[int]:
        if self._f is None:
            if not self.path.exists():
                return []
            self._f = self.path.open("rb")
        data = self._partial + self._f.read()
        *lines, self._partial = data.split(b"\n")  # the last piece may be half-written
        rates = []
        for raw in lines:
            rate = parse_rate(raw.decode("utf-8", errors="replace"))
            if rate is not None:
                rates.append(rate)
        return rates

    def close(self) -> None:
        if self._f is not None:
            self._f.close()
            self._f = None


class SenderSession:
    def __init__(
        self, cfg: SenderConfig, data_dir: Path, bus: EventBus, procs_dir: Path | None = None
    ) -> None:
        self._procs = procs_dir or data_dir / "sender" / "run"  # node's procs dir (12 4-3)
        self.cfg = cfg
        self.bus = bus
        self.flow = StateFlow(f"sender ch{cfg.ch}", self._changed)
        self.ssrc = 0
        self.last_rate: int | None = None
        self.restarts = 0
        self._dir = data_dir / "sender"
        self._runner: ProcessRunner | None = None
        self._pacer: ProcessRunner | None = None
        self._log: _RateLog | None = None
        self._halt = threading.Event()
        self._watch: threading.Thread | None = None
        self._silent = 0  # seconds in a row without a rate report
        self._rate_bad = False  # SND-016/017 said since the rate was last right
        self._slow_owed: int | None = None  # a slow second waiting for the next (SND-017)
        self._late_said = False  # SND-025 said since the pacing was last on time

    # ---------------------------------------------------------------- commands

    def start(self) -> None:
        found = find_file(self.cfg.file)  # Korean names: NFC or NFD (iptv 1-1-1)
        if found is not None:
            self.cfg = replace(self.cfg, file=found)
        else:
            raise ZlError(
                "SND-001",
                f"Prepared file for CH{self.cfg.ch} is missing",
                str(self.cfg.file),
                "Prepare the channel file again.",
            )
        self.flow.move(State.STARTING, reason=f"send CH{self.cfg.ch}")
        try:
            self._launch()
        except ZlError:
            self.flow.move(State.STOPPING, reason="start failed")
            self.flow.move(State.IDLE, reason="start failed")
            raise
        self.flow.move(State.RUNNING, reason="rate stable")
        self._halt.clear()
        self._watch = threading.Thread(target=self._watch_loop, name="iptv-tx", daemon=True)
        self._watch.start()

    def stop(self) -> None:
        self.flow.move(State.STOPPING, reason="stop")
        self._halt.set()
        if self._watch is not None and self._watch is not threading.current_thread():
            self._watch.join(5)
        ok = self._stop_process()
        self.flow.move(State.IDLE if ok else State.FAULT, reason="stopped")

    # ---------------------------------------------------------------- helpers

    def _launch(self) -> None:
        """Start tsp and wait until the rate is stable. Raises ZlError after rollback."""
        self.ssrc = new_ssrc(self.cfg.ch)
        c = self.cfg
        self._dir.mkdir(parents=True, exist_ok=True)
        log_path = self._dir / f"tsp_ch{c.ch}{c.tag}.log"
        log_path.unlink(missing_ok=True)  # before the pacer: this may refuse (Windows)
        if c.paced:  # tsp sends to the pacer on loopback; the pacer to the destination
            via = udp_pacer.free_loopback_port()
            self._start_pacer(via)
            argv = send_command(c.tsp, c.file, "127.0.0.1", via, c.muxrate_bps, self.ssrc)
        else:
            argv = send_command(
                c.tsp, c.file, c.dest_ip, c.port, c.muxrate_bps, self.ssrc, c.ttl,
                c.local_address, c.local_port,
            )  # fmt: skip
        self._runner = ProcessRunner(f"tsp_ch{c.ch}{c.tag}", argv, self._procs, log_path)
        self._log = _RateLog(log_path)
        streak = 0
        seen: list[int] = []

        def stable() -> bool:
            nonlocal streak
            assert self._log is not None
            for rate in self._log.new_rates():
                seen.append(rate)
                self.last_rate = rate
                ok = abs(rate - c.muxrate_bps) <= c.muxrate_bps * STABLE_TOLERANCE
                streak = streak + 1 if ok else 0
            return streak >= STABLE_SECONDS

        try:
            self._runner.start(ready=stable, ready_timeout_s=c.start_limit_s)
            pid = self._runner.pid
            if pid:  # the source of the live stream goes first too (the pacer raises itself)
                priority.first_all(pid)
        except StartError as e:
            self._log.close()
            self._stop_pacer()
            detail = f"rates seen: {seen[-5:]}" if seen else str(e)
            self._event("ZL-SND-019", "error", f"CH{c.ch} sending not stable: {e}")
            raise ZlError(
                "SND-019",
                f"Sending did not reach {c.muxrate_bps / 1e6:g} Mbps",
                str(e),
                "Check the prepared file and the sender PC load.",
                detail=detail,
            ) from e

    def _start_pacer(self, listen: int) -> None:
        """GAP-160: even spacing to the real destination (its own process, 12 4-3)."""
        c = self.cfg
        argv = udp_pacer.command(listen, c.dest_ip, c.port, c.muxrate_bps, c.ttl,
                                 c.local_address, c.local_port)  # fmt: skip
        log = self._dir / f"pace_ch{c.ch}{c.tag}.log"
        log.unlink(missing_ok=True)
        # GAP-276: by a pipe -- the pacer must never wait on the disk (5.5 s ext4 commits)
        self._pacer = ProcessRunner(f"pace_ch{c.ch}{c.tag}", argv, self._procs, log,
                                    log_by_pipe=True)  # fmt: skip
        self._pace_log = _PaceLog(log)

        def listening() -> bool:
            return log.exists() and b'"listening"' in log.read_bytes()

        try:
            self._pacer.start(ready=listening, ready_timeout_s=5.0)
        except StartError as e:
            self._event("ZL-SND-019", "error", f"CH{c.ch} pacer did not start: {e}")
            raise ZlError("SND-019", "The even-spacing sender did not start", str(e),
                          "Restart the node on the sender PC.") from e  # fmt: skip

    def _stop_pacer(self) -> bool:
        pacer, self._pacer = self._pacer, None
        # its log is read here: closed, or Windows cannot delete it for the restart's new
        # log (WinError 32) and the restart failed (2026-11-21 review)
        pace = getattr(self, "_pace_log", None)
        if pace is not None:
            pace.close()
        if pacer is None:
            return True
        try:
            if pacer.state in (ProcState.RUNNING, ProcState.FAULT):
                pacer.stop()
            return True
        except StopError as e:
            self._event("ZL-SYS-006", "error", str(e))
            return False

    def _watch_loop(self) -> None:
        """09 SND-027 (2026-11-21 review): an unexpected error in one look is said once
        and the watch goes on the next second (the sending is not touched). Before, the
        thread ended silently and a later tsp death was neither restarted nor told."""
        told = False
        self._silent = 0
        while not self._halt.wait(1.0):
            try:
                if not self._watch_once():
                    return
            except Exception as e:
                if self._halt.is_set():
                    return  # stopping anyway
                if not told:
                    told = True
                    self._event("ZL-SND-027", "warn", f"CH{self.cfg.ch} sender watch: "
                                f"unexpected error, it goes on: {e!r}")  # fmt: skip

    def _of_target(self, bps: float) -> str:
        return f"{bps / 1e6:.2f} of {self.cfg.muxrate_bps / 1e6:.2f} Mbps"

    def _judge_rate(self, rate: int) -> None:
        """One second's rate from tsp's bitrate monitor.

        2026-12-10 (senderPC, R20261205-102044 / -125746 / -144516): three single "slow"
        seconds (34.50-34.64 of 35.00 Mb/s), each followed by one above it (35.23), while
        every receiver got its usual count; the report said "Sending fell behind for a
        moment". The monitor counts what tsp handed the pacer in a 1-second window of its
        own; the pacer sends from its buffer at the set rate. A slow second whose next one
        makes up the shortfall (the two within ``SLOW_TOLERANCE`` of one second's target)
        is the window, not the sending: it waits one second to be told."""
        target = self.cfg.muxrate_bps
        owed, self._slow_owed = self._slow_owed, None
        if owed is not None and owed + rate < 2 * target - target * SLOW_TOLERANCE:
            self._slow(owed)  # the next second did not make it up
        if rate < target * (1 - UNSTABLE_TOLERANCE):
            self._rate_bad = True
            self._event("ZL-SND-016", "warn", f"CH{self.cfg.ch} unstable: {self._of_target(rate)}")
        elif rate < target * (1 - SLOW_TOLERANCE):
            self._slow_owed = rate
        elif self._rate_bad:
            # 2026-11-27 R20261127-011120: one slow second stayed on the Problems board
            # and the report said "open at the end"; nothing said it was over (02 8)
            self._rate_bad = False
            self._event("ZL-INFO", "info", f"CH{self.cfg.ch} rate right again: "
                        f"{_mbps(rate)}", clears=["ZL-SND-016", "ZL-SND-017"])  # fmt: skip

    def _slow(self, rate: int) -> None:
        self._rate_bad = True
        self._event("ZL-SND-017", "warn", f"CH{self.cfg.ch} slow: {self._of_target(rate)}")

    def _watch_once(self) -> bool:
        """One look (every second); False when there is nothing more to watch."""
        runner, log = self._runner, self._log
        if runner is None or log is None:
            return False
        rates = log.new_rates()
        # every second while it lasts: the Controller's trouble window follows it (05 5.3)
        if rates:
            self._silent = 0
            self.last_rate = rates[-1]
            for rate in rates:
                self._judge_rate(rate)
        else:
            self._silent += 1
            if self._silent >= 2:  # the rate report comes once a second
                self._rate_bad = True
                self._event("ZL-SND-016", "warn", f"CH{self.cfg.ch} no rate report")
        self._watch_pace()
        self._watch_shaper()
        pacer_died = self._pacer is not None and self._pacer.poll() is ProcState.FAULT
        if (runner.poll() is ProcState.FAULT or pacer_died) and not self._halt.is_set():
            self._process_died(runner.exit_code)
            if self.flow.state is State.FAULT:
                return False
            self._silent = 0
        return True

    def _watch_shaper(self) -> None:
        """SND-026 every second a shaper (netem, tbf, ...) sits on this sender's card: what
        the receivers lose then is the sender's (purple), not the router's. Read only."""
        if not hasattr(self, "_card"):
            self._card = shaper.card_of(self.cfg.local_address)
        found = shaper.shaping(self._card)
        if found:
            self._event("ZL-SND-026", "warn", f"CH{self.cfg.ch}: a traffic shaper on the "
                        f"sender's card {self._card}: {found}")  # fmt: skip

    def _watch_pace(self) -> None:
        """SND-025 every second the even-spacing sender ran late: the stream left this PC
        behind real time, so what the receivers lost then is the sender's (purple)."""
        pace = getattr(self, "_pace_log", None)
        for d in pace.new() if pace is not None else []:
            if int(d.get("send_errors") or 0):  # 2026-11-21: the OS refused sends (SND-016)
                why = d.get("error") or "network error"
                n = d["send_errors"]
                text = f"CH{self.cfg.ch}: {n} datagrams could not be sent ({why})"
                self._event("ZL-SND-016", "warn", text + ": the sender's network")
            late_ms = float(d.get("late_us") or 0) / 1000
            dropped = int(d.get("dropped") or 0)
            if late_ms >= PACE_LATE_MS or dropped:
                self._late_said = True
                where = f"; {_held_where(d, late_ms)}" if "send_max_us" in d else ""
                text = (f"CH{self.cfg.ch} sending fell behind real time: {late_ms:.0f} ms "
                        f"late, {dropped} datagrams too late for live, not sent")  # fmt: skip
                self._event("ZL-SND-025", "warn", text + where)
            elif "send_max_us" in d:  # 2 ms or more late: where it was held up (GAP-276)
                self._event("ZL-SND-029", "info", f"CH{self.cfg.ch} sending held up "
                            f"{late_ms:.1f} ms, no loss: {_held_where(d, late_ms)}")  # fmt: skip
            if late_ms < PACE_LATE_MS and not dropped and self._late_said:
                # 2026-11-27 R20261127-112905: one late second at 6394 s stayed on the
                # Problems board and the report said "open at the end" (as GAP-190)
                self._late_said = False
                self._event("ZL-INFO", "info", f"CH{self.cfg.ch} sending on time again",
                            clears=["ZL-SND-025"])  # fmt: skip

    def _process_died(self, exit_code: int | None) -> None:
        self._event("ZL-SND-005", "error", f"CH{self.cfg.ch} tsp exited ({exit_code})")
        if not self._stop_process():  # leftovers must be gone before a restart
            self.flow.move(State.FAULT, reason="tsp leftovers did not stop")
            return
        if self.restarts >= 1:
            self.flow.move(State.FAULT, reason="tsp died twice")
            return
        try:
            self._launch()
        except (ZlError, OSError):
            self._stop_pacer()
            self.flow.move(State.FAULT, reason="restart failed")
            return
        self.restarts += 1  # counted once the new tsp is stable, as status shows it
        self._event("ZL-INFO", "info", f"CH{self.cfg.ch} sending again after a restart",
                    clears=["ZL-SND-005"])  # the sender trouble window ends (05 5.3)  # fmt: skip

    def _stop_process(self) -> bool:
        runner = self._runner
        if runner is None:
            return self._stop_pacer()
        try:
            if runner.state in (ProcState.RUNNING, ProcState.FAULT):
                runner.stop()
            return self._stop_pacer()
        except StopError as e:
            self._event("ZL-SYS-006", "error", str(e))
            self._stop_pacer()
            return False
        finally:
            if self._log is not None:
                self._log.close()

    def _event(self, code: str, level: Level, text: str, clears: list[str] | None = None) -> None:
        data: dict[str, Any] = {"module": "iptv", "ch": self.cfg.ch}
        if self.cfg.slot is not None:  # 2026-11-27: whose flow (its trouble is that receiver's)
            data["slot"] = self.cfg.slot
            ch = f"CH{self.cfg.ch}"
            text = text.replace(ch, f"{ch} {self.cfg.label}", 1) if self.cfg.label else text
        if clears:
            data["clears"] = clears  # 02 8
        self.bus.publish(Event(code, level, text, data=data))

    def _changed(self, name: str, old: State, new: State, reason: str) -> None:
        self._event("ZL-INFO", "info", f"{name}: {old} -> {new} ({reason})")

    def status(self) -> dict[str, Any]:
        return {
            "ch": self.cfg.ch,
            "group": f"{self.cfg.dest_ip}:{self.cfg.port}",
            "state": self.flow.state.value,
            "tx_bitrate_bps": self.last_rate,
            "restarts": self.restarts,
            "tx_packets": None,  # P3 (02 5)
            "interval_dev_ms": None,  # P3
            "source": self.cfg.source,
        }


def _mbps(bps: float) -> str:
    """2026-11-27: "slow: 34641474 b/s" in the Problems list and the report; the screens
    say rates in Mbps (with the target the % says how far off it is)."""
    return f"{bps / 1e6:.2f} Mbps"
