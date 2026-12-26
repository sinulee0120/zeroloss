"""A tablet as an IPTV receiver (01-overview D3, iptv 3.5): the app on the tablet joins,
measures and plays; this side starts and stops it over adb and pulls its 1-second records.

The records have the same short keys as a PC receiver's (02 7), so they are written,
summarized and judged by the same code. The app keeps the last hour of records itself:
when the USB cable is out for a while (TAB-001), the pull catches up when it is back and
nothing is lost. One tablet = one channel; up to three tablets, on the same channel or on
different ones, each its own TabletReceiver keyed by its device name.
"""

from __future__ import annotations

import contextlib
import json
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.blocks.link_monitor import Link, LinkWatch, Wifi, moved
from core.blocks.tablets import TabletError, Tablets, width_from_rate
from core.events.bus import Event, EventBus, Level, utc_now
from core.node import link_event
from core.records.recorder import Recorder
from modules.iptv import record_keys as k
from modules.iptv.receiver.analyzer import PDV_WINDOW_S
from modules.iptv.receiver.evidence import MIN_GAP_S, PER_HOUR, only_reordered, trouble
from modules.iptv.receiver.session import RECENT_1S
from modules.iptv.sender.prime import prime_payload, stop_payload
from modules.iptv.summary_rules import make_summarizer, shape
from modules.iptv.warmup import CLEAN_SECONDS, JOIN_WAIT_S, START_MAX_S

PULL_EVERY_S = 1.0
APP_WAIT_S = 20.0  # a just started app opens its API within a few seconds
SETTLED_OK_S = 2  # 05 2.1-2: playback "ok" this many seconds in a row ends warm-up
SETTLE_MAX_S = 5  # ... or this long after the picture began, whatever it shows
FRONT_EVERY_S = 10  # how often the app is asked whether its screen is in front (TAB-016)
FRONT_SOON_S = 5  # ... and at once after this long in warm-up without a picture (GAP-304)
APP_RESTART_EVERY_S = 30.0  # 09 TAB-003: a stopped app is started again at most this often
APP_KEYS_DROPPED = ("type", "seq", "e")  # the app's own numbering; ours starts at measuring
# iptv R-25: the tablet's receive counters (hd nd ne ue ub, as on a PC) read through adb
# with each pull; their rise goes on the newest second of that pull (at most a second off,
# the cell sums them)
COUNTER_KEYS = ("hd", "nd", "ne", "ue", "ub")
WIFI_EVERY_S = 10  # the standard and width (wst wbw) are read this often, and at start
# F23 for tablets (2026-10-31 user: "태블릿 깨진거 스크린샷은 왜 없냐고"): the PC gets no packets
# from a tablet, so its evidence is the screen itself, taken by adb once the trouble has
# come through the player's buffer; PNGs, at most this much a test (a full-size screen is
# a few MB)
SCREEN_BUDGET_MB = 1024
# 2026-10-31 user ("PC처럼 하라고", "버퍼링 타임 설정에 따라 화면 캡춰 시간이 달라져야하는지"):
# a 4 x 4 grid as a PC's evidence, 4 frames a second from 1 s before the trouble is on
# the screen to 3 s after. The screen is recorded from when the trouble second arrives
# here, ARRIVAL_S after it happened; it is on the screen after the player's buffer (the
# 3 % loss test, T460 clock corrected: 3 s buffer, damage 4.5 s into the video, i.e. the
# loss's last second + 3 s). So the grid starts at buffer - ARRIVAL_S - 1 s and the
# recording lasts the buffer + RECORD_AFTER_S; each frame cropped to the picture (the
# app's bars and the taskbar left out: y 16 %..84 % of the screen)
ARRIVAL_S = 1.3
RECORD_AFTER_S = 5
SCREEN_CROP = "crop=iw:ih*0.68:0:ih*0.16"
LATER_S = 5  # the loss after a trouble second (counted a second late, 3 s of it: R20261031-205951)


@dataclass(frozen=True)
class TabletConfig:
    run_id: str
    device: str  # "tablet-1".."tablet-3"
    serial: str
    ch: int
    group: str
    port: int
    build: str
    cell_s: int = 300
    play: bool = True  # S-49
    buffer_ms: int = 1000  # S-25 or this tablet's own (02 plan devices.receivers[].buffer_ms)
    warmup_max_s: float = START_MAX_S  # S-28
    # 2026-11-26 (a router without IGMP proxy): the app primes {sender_ip, p, q} from its
    # receive port and gets the channel as unicast through the NAT (iptv 4.5); None = multicast
    prime: dict[str, Any] | None = None


@dataclass(frozen=True)
class HeldWifi:
    """The network the tablet stays on for the test (TAB-019): the one picked for it, or
    the one it was on at Start. With its security and password when ZeroLoss joined it,
    so it can be joined again; none known for a network the person joined by hand."""

    ssid: str
    security: str | None = None
    password: str = ""

    def __repr__(self) -> str:  # never the password in a log
        return f"HeldWifi({self.ssid!r}, {self.security!r})"


@dataclass
class _Shot:
    """One recording of the tablet's screen (F23)."""

    e: int
    why: list[str]
    order: bool  # its packets only came out of order: never in a loss's place (GAP-296)
    recording: bool = True
    loss: tuple[int, list[str]] | None = None  # the loss that came while it recorded


class TabletReceiver:
    def __init__(
        self,
        cfg: TabletConfig,
        data_dir: Path,
        bus: EventBus,
        tablets: Tablets,
        wait: Callable[[float], bool] | None = None,
        held: HeldWifi | None = None,
        render: Callable[[Path, Path, float], Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self.held = held
        self.render = render  # the PCs' evidence picture maker (ffmpeg), None: frames only
        self.bus = bus
        self.tablets = tablets
        self.records_dir = data_dir / "raw" / cfg.device
        self.summaries: list[dict[str, Any]] = []
        self.last_1s: dict[str, Any] | None = None
        self.lost_total = 0
        self.measuring = False
        self.state = "IDLE"
        self._after = 0  # the app's record seq already taken
        self._e = 0  # our elapsed second, from the first measured record
        self._delays: list[tuple[int, float, float]] = []  # (e, dlo, dhi), measured only
        self._recorder: Recorder | None = None
        self._summarizer = make_summarizer(cfg.cell_s)
        self._halt = threading.Event()
        self._wait = wait or self._halt.wait
        self._sleep = time.sleep
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._away = False  # the tablet does not answer (TAB-001), said once per absence
        self._behind = False  # the app's screen is not in front (TAB-016), said once
        self._ticks = 0
        self._ok_run = 0  # warm-up: seconds of playback "ok" in a row
        self._showing_s = 0  # warm-up: seconds since the player showed a picture
        # GAP-304: of this warm-up, all its seconds, those with the channel and no picture,
        # and the last ones in a row with the channel and nothing lost
        self._warm_s = self._dark_s = self._clean_s = 0
        self._told_dark = False  # TAB-015/016 for no picture is open
        self._rewarm = False  # TAB-003: the app runs again, its first seconds are a new join
        self._down = False  # TAB-003 said, until the app runs again
        self._restart_failed = False  # TAB-003: a failed restart said once
        self._restart_tried = -math.inf
        self._took_at: float | None = None  # when the last measured second was taken
        self._uids: set[int] = set()
        self._counted: dict[str, int] | None = None  # the last read, cumulative
        self._rise: dict[str, int] = {}  # risen since, not yet on a second
        self._wifi: dict[str, Any] = {}  # wst / wbw, put on every second until read again
        self._ap: str | None = None  # the access point it is on, read with them
        self._spot: dict[str, Any] = {}  # the app's last channel and band
        self._gone = False  # off the Wi-Fi in its last second
        self._links = LinkWatch()  # NET-015/016/017, by the rule of a PC's card
        self._off: str | None = None  # the network Android moved it to (TAB-019), said once
        # when the screen was taken, and only for packets out of order (F23 limits)
        self._shots: list[tuple[float, bool]] = []
        self._shot_bytes = 0
        self._order_bytes = 0  # of these, for packets only out of order
        self._shooting: list[_Shot] = []  # under way: recording, then its picture
        self._shot_lock = threading.Lock()
        self._draw_lock = threading.Lock()  # one picture at a time
        self._recent: list[dict[str, Any]] = []  # the last seconds, for a capture's "why"

    # ---------------------------------------------------------------- start / stop

    def _start_params(self) -> dict[str, Any]:
        c = self.cfg
        params: dict[str, Any] = {"group": c.group, "port": c.port, "ch": c.ch, "play": c.play,
                                  "buffer_ms": c.buffer_ms}  # fmt: skip
        if c.prime is not None:  # the payload names the run, the channel and flow 0
            params["prime"] = {**c.prime, "payload": prime_payload(c.run_id, c.ch, 0).decode(),
                               "stop": stop_payload(c.run_id, c.ch, 0).decode()}  # fmt: skip
        return params

    def _start_receiving(self) -> None:
        """The app in front, answering, told to receive; records from before stay out.
        Raises TabletError."""
        c = self.cfg
        self.tablets.start_app(c.serial)
        self._wait_app()
        self.tablets.start_receiving(c.serial, self._start_params())
        status = self.tablets.call(c.serial, "GET", "/v1/records?after=999999999")
        self._after = int(status.get("last_seq") or 0)

    def start(self) -> None:
        c = self.cfg
        try:
            # the picture needs the app in front (2026-10-23: started from the home screen,
            # it measured but showed nothing, pb "none"); measuring goes on behind anyway
            self.tablets.ensure_app(c.serial)  # this build's app (Update PCs brought it)
            self._pause_scans()
            self._hold_wifi()
            self.tablets.clear_leftovers(c.serial)
            self._start_receiving()  # records from before this start stay out
        except TabletError as e:
            # 2026-12-11 review: a start that failed after the scans were paused and the
            # Wi-Fi held left both so until Reset All (the module keeps no failed tablet,
            # so the stop never came to it)
            self._put_back()
            raise _start_error(c, e) from e
        except Exception:  # not the tablet's own error: put back all the same (GAP-290)
            self._put_back()
            raise
        try:
            self._uids = self.tablets.app_uids(c.serial)
        except TabletError:
            self._uids = set()  # no socket drops then; the other counters still come
        self.state = "RUNNING"
        self._thread = threading.Thread(target=self._pull_loop, name=f"iptv-{c.device}",
                                        daemon=True)  # fmt: skip
        self._thread.start()
        self._event("ZL-INFO", "info", f"{c.device}: receiving CH{c.ch} on the tablet")

    def _pause_scans(self) -> None:
        """TAB-018 (2026-10-24 user: "시험 중에만 끄고 끝나면 복구"): the apps that scan for
        Wi-Fi on a timer are paused for the test; a tablet that refuses still runs."""
        try:
            paused = self.tablets.pause_timer_scans(self.cfg.serial)
        except TabletError as e:
            self._event("ZL-TAB-018", "warn", f"{self.cfg.device}: {e.what}: {e.why}. {e.fix}")
            return
        if paused:
            self._event("ZL-INFO", "info", f"{self.cfg.device}: timer Wi-Fi scan paused for "
                        f"the test ({', '.join(paused)})")  # fmt: skip

    def _hold_wifi(self) -> None:
        """TAB-019 (2026-10-31 user: "설정에서 내가 일부러 IPTV로 설정 바꿨으면 그대로 테스트동안
        유지하도록 adb로 고쳐"): Android does not leave the held network by itself during the
        test; a tablet that refuses still runs, watched every WIFI_EVERY_S."""
        if self.held is None:
            return
        try:
            changed = self.tablets.hold_wifi(self.cfg.serial, self.held.ssid)
        except TabletError as e:
            self._event("ZL-TAB-019", "warn", f"{self.cfg.device}: {e.what}: {e.why}. It is "
                        f"watched and said if it leaves {self.held.ssid}")  # fmt: skip
            return
        text = f"{self.cfg.device}: kept on Wi-Fi {self.held.ssid} for the test"
        self._event("ZL-INFO", "info", text + (f" ({', '.join(changed)})" if changed else ""))
        if self.held.security is None:  # joined by hand with a password ZeroLoss lacks
            again = f"pick {self.held.ssid} in its row with its password"
            self._event("ZL-INFO", "info", f"{self.cfg.device}: to have it joined again "
                        f"if it leaves, {again}")  # fmt: skip

    def _put_back(self) -> None:
        """A failed start: the app may have heard it, its answer lost (GAP-300)."""
        for step in (self._stop_receiving, self._resume_scans, self._release_wifi):
            with contextlib.suppress(TabletError):  # Reset All tries again
                step()

    def _stop_receiving(self) -> None:
        self.tablets.stop_receiving(self.cfg.serial)

    def _release_wifi(self) -> None:
        for r in self.tablets.release_wifi(self.cfg.serial):
            if r["ok"]:
                self._event("ZL-INFO", "info", f"{self.cfg.device}: Wi-Fi setting put back "
                            f"({r['what'].split(' ', 1)[-1]})")  # fmt: skip
            else:
                self._event("ZL-TAB-019", "warn", f"{self.cfg.device}: {r['what']} not put "
                            f"back ({r['detail']}); Reset All tries again")  # fmt: skip

    def _resume_scans(self) -> None:
        back = self.tablets.resume_timer_scans(self.cfg.serial)
        done = [r["what"].split(" ", 1)[-1] for r in back if r["ok"]]
        if done:  # the report shows the tablet was left as it was (receiverPC 2026-10-24)
            text = f"{self.cfg.device}: timer Wi-Fi scan put back ({', '.join(done)})"
            self._event("ZL-INFO", "info", text)
        for r in back:
            if not r["ok"]:
                self._event("ZL-TAB-018", "warn", f"{self.cfg.device}: {r['what']} not put "
                            f"back ({r['detail']}); Reset All tries again")  # fmt: skip

    def _wait_app(self) -> None:
        """2026-10-24 first tablet Start: the app had just been updated and launched, its
        API was not listening yet and the start gave up (TAB-017). It is asked until it
        answers, up to ``APP_WAIT_S``."""
        deadline = time.monotonic() + APP_WAIT_S
        while True:
            try:
                self.tablets.call(self.cfg.serial, "GET", "/v1/health")
                return
            except TabletError:
                if time.monotonic() >= deadline or self._halt.is_set():
                    raise  # a restart (TAB-003) gives up when the test is stopping
                self._sleep(1.0)

    def stop(self) -> None:
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        try:
            self._last_seconds()
            try:  # always, also after an answer that was lost (GAP-300)
                self._stop_receiving()
            except TabletError as e:
                self._event("ZL-TAB-017", "warn", f"{self.cfg.device}: stop on the tablet: "
                            f"{e.why}; Reset All tells it again")  # fmt: skip
            self._resume_scans()
            self._release_wifi()
            with self._lock:
                self.summaries += [self._shape(p) for p in self._summarizer.flush()]
            if self._recorder is not None:
                self._recorder.close("stop")
        finally:
            self.state = "IDLE"

    def _last_seconds(self) -> None:
        """What the app closed since the last pull."""
        if self.state == "FAULT":
            return  # its records ended with the fault
        try:
            self._pull()
        except (_AppStartedAgain, TabletError):
            # 2026-12-11 review: Android had started the app anew: its last seconds are not
            # this run's numbering. Not answering: the stop, next, says it
            pass
        except OSError as e:  # GAP-290: a full disk (09 RCV-009)
            self._event("ZL-RCV-009", "error",
                        f"{self.cfg.device}: the last seconds were not written: {e}")  # fmt: skip
        except Exception as e:
            self._event("ZL-RCV-018", "error",
                        f"{self.cfg.device}: the last seconds were not kept: {e!r}")  # fmt: skip

    def take_summaries(self) -> list[dict[str, Any]]:
        with self._lock:
            out, self.summaries = self.summaries, []
            return out

    # ---------------------------------------------------------------- records

    def _pull_loop(self) -> None:
        """09 RCV-018 (2026-11-21 review): an error that was not the tablet's own (a
        record file that could not be written, a reading the code did not expect) ended
        this thread with nothing said; the tablet's cells only went grey. It is said and
        the tablet's part ends in FAULT, as a PC receiver's does."""
        try:
            self._pull_rounds()
        except Exception as e:
            self.state = "FAULT"
            self._event("ZL-RCV-018", "error",
                        f"{self.cfg.device}: measuring stopped unexpectedly: {e!r}")  # fmt: skip

    def _pull_rounds(self) -> None:
        while not self._wait(PULL_EVERY_S):
            try:
                self._pull()
            except _AppStartedAgain:
                self._app_stopped("the app was started again by Android and is not receiving")
                continue
            except TabletError as e:
                if self._app_gone(e):
                    self._app_stopped("the app is not running on the tablet")
                    continue
                if not self._away:
                    self._away = True
                    text = f"{self.cfg.device}: the tablet does not answer ({e.why})"
                    self._event("ZL-TAB-001", "error", text)
                continue
            if self._away:
                self._away = False
                # 2026-12-03 (R20261128-133034: 18 TAB-001 and not one "answers again" in the
                # run's log): an info without clears never reached the Controller, so every
                # absence stayed open on the Problems board and in the report (as GAP-190)
                self._event("ZL-INFO", "info", f"{self.cfg.device}: the tablet answers again",
                            clears=["ZL-TAB-001"])  # fmt: skip
            if self._ticks % WIFI_EVERY_S == 0:
                self._read_wifi()
            self._ticks += 1
            soon = self._dark_s >= FRONT_SOON_S
            if self.cfg.play and (soon or self._ticks % FRONT_EVERY_S == 0):
                self._keep_in_front()

    def _app_gone(self, e: TabletError) -> bool:
        """TAB-003, not TAB-001: the app does not answer while adb reaches the tablet and
        finds no app process. Not able to ask is the tablet's own absence (TAB-001)."""
        if e.what != "tablet app":
            return False
        try:
            return not self.tablets.app_running(self.cfg.serial)
        except TabletError:
            return False

    def _app_stopped(self, why: str) -> None:
        """09 TAB-003 (2026-12-04 kill test, R20261204-223004: the app force-stopped 3 min
        in stayed down for the rest of the test, said only as "the tablet does not
        answer"): it is started again over adb on the same channel, at most every
        ``APP_RESTART_EVERY_S``. Its first seconds are a new join (warm-up again, 05 2.1-2);
        the seconds it was down stay without data (grey)."""
        c = self.cfg
        if not self._down:
            self._down = True
            self._event("ZL-TAB-003", "warn", f"{c.device}: {why}; starting it again")
        now = time.monotonic()
        if now - self._restart_tried < APP_RESTART_EVERY_S:
            return
        self._restart_tried = now
        try:
            self._start_receiving()
            if self._halt.is_set():  # Stop came while it started: the app stops too
                self._stop_receiving()
                return
        except TabletError as e:
            if not self._restart_failed and not self._halt.is_set():
                self._restart_failed = True
                self._event(
                    "ZL-TAB-003",
                    "error",
                    f"{c.device}: the app could not be started "
                    f"again ({e.why}); it is tried every {APP_RESTART_EVERY_S:.0f} s",
                )
            return
        self._down = self._restart_failed = False
        self._rewarm = True
        self._ok_run = self._showing_s = 0
        self._warm_s = self._dark_s = self._clean_s = 0
        self._event("ZL-INFO", "info", f"{c.device}: the app runs again, receiving CH{c.ch}",
                    clears=["ZL-TAB-003", "ZL-TAB-001"])  # fmt: skip

    def _keep_in_front(self) -> None:
        """TAB-016: behind another screen the app measures on but shows no picture (pb
        "freeze"/"none"); it is brought back once per time it went behind, and said."""
        try:
            front = self.tablets.call(self.cfg.serial, "GET", "/v1/status").get("in_front")
            if front is False and not self._behind:
                self._behind = True
                text = f"{self.cfg.device}: the app went behind another screen, brought back"
                self._event("ZL-TAB-016", "warn", text)
                self.tablets.start_app(self.cfg.serial)
            elif front:
                self._behind = False
        except TabletError:
            pass  # not answering is TAB-001, said by the pull

    def _pull(self) -> None:
        got = self.tablets.call(self.cfg.serial, "GET", f"/v1/records?after={self._after}")
        if int(got.get("last_seq") or 0) < self._after:  # its numbering began again (TAB-003)
            raise _AppStartedAgain
        self._count()
        records = got.get("records") or []
        # the counters read: on every second, the rise since the last read on the last one
        # (2026-12-05 R20261205-165529: a pull now and then brought two seconds, and the
        # first had no hd nd ne ue ub at all -- 231 of 3,604 seconds "not measured", 02 7)
        known = [key for key in COUNTER_KEYS if key in (self._counted or {})]
        for i, r in enumerate(records):
            self._after = max(self._after, int(r.get("seq") or 0))
            # (no rise is kept before measuring: the first measured second has 0 then)
            rise = self._rise if i == len(records) - 1 else {}
            r = {**r, **{key: int(r.get(key) or 0) + rise.get(key, 0)
                         for key in dict.fromkeys([*known, *rise])}}  # fmt: skip
            if rise:
                self._rise = {}
            self._take(r)

    def _read_wifi(self, just_moved: bool = False) -> None:
        """2026-10-24 user ("11ax로 붙었는지 bandwidth는 80Mhz인지 … 정보가 하나도 없네")."""
        try:
            got = self.tablets.wifi_status(self.cfg.serial)
        except TabletError:
            return
        width = width_from_rate(got.get("std"), got.get("rx_mbps"))
        self._wifi = {key: v for key, v in ((k.WIFI_STD, got.get("std")), (k.WIFI_BW, width))
                      if v is not None}  # fmt: skip
        self._ap = got.get("bssid") or self._ap
        if got.get("ssid") or not just_moved:  # off the air while it moves: the next read's
            self._watch_wifi(got.get("ssid"))

    def _watch_spot(self, r: dict[str, Any]) -> None:
        """NET-015/016/017 for a tablet (05 1.9, GAP-307, 311): the app marked the second in
        which it was on another channel and nobody read the mark. The channel and band are in
        each of its seconds, and in none while it is off the Wi-Fi; the access point is read
        every 10 s, and at once when they moved or came back. The width is worked out from
        the rate (80 and 160 MHz can look alike): it is only told along with a move."""
        r.pop(k.WIFI_CH_CHANGED, None)  # the app's own mark; one rule for tablets and PCs
        now = {"channel": r.get(k.WIFI_CH), "band": r.get(k.WIFI_BAND)}
        on = now["channel"] is not None
        if on:
            if self._gone or moved(self._spot, now, *now):
                self._read_wifi(just_moved=True)
            self._spot = now  # kept while off the air: compared with when it is back (GAP-133)
        self._gone = not on and bool(self._spot)
        if self._off is not None or not self._spot:
            return  # on another network, TAB-019 says so: not a move of the router's
        wifi = Wifi(bssid=self._ap, width_mhz=self._wifi.get(k.WIFI_BW), rssi_dbm=r.get(k.RSSI_DBM),
                    rx_mbps=r.get(k.WIFI_MBPS), **now) if on else None  # fmt: skip
        link = Link("Wi-Fi", None, on, None, None, None, wireless=True, wifi=wifi)
        for c in self._links.update([link]):
            if c.kind in ("roam", "wifi"):
                was = c.before.wifi if c.before else None
                if c.kind == "wifi" and was and wifi and not moved(vars(was), vars(wifi), *now):
                    continue  # the width alone
                r[k.WIFI_BSSID_CHANGED if c.kind == "roam" else k.WIFI_CH_CHANGED] = 1
            e = link_event(c)
            self.bus.publish(Event(e.code, e.level, f"{self.cfg.device}: {e.text}", data={
                **e.data, "module": "iptv", "device": self.cfg.device}))  # fmt: skip

    def _watch_wifi(self, on: str | None) -> None:
        """TAB-019: off the held network is said once, and it is joined again when ZeroLoss
        knows how (it joined it); back on it is said too."""
        held = self.held
        if held is None:
            return
        if on == held.ssid:
            if self._off is not None:
                self._off = None
                # 2026-12-11 review: an info without clears never reaches the Controller
                # (as GAP-190), so "left Wi-Fi" stayed open on the Problems board
                self._event("ZL-INFO", "info", f"{self.cfg.device}: back on Wi-Fi {held.ssid}",
                            clears=["ZL-TAB-019"])  # fmt: skip
            return
        if self._off is None:
            self._off = on or "no network"
            how = "joining it again" if held.security else (
                f"put it back on {held.ssid} on the tablet (Settings, Wi-Fi)")  # fmt: skip
            self._event("ZL-TAB-019", "warn", f"{self.cfg.device}: left Wi-Fi {held.ssid}, now "
                        f"on {self._off}; {how}")  # fmt: skip
        if held.security:
            with contextlib.suppress(TabletError):  # said above; tried again at the next read
                self.tablets.rejoin(self.cfg.serial, held.ssid, held.security, held.password)

    def _count(self) -> None:
        """Read the counters and keep their rise since the last read (a counter that went
        down, as when the app's socket was made again, starts over)."""
        try:
            now = self.tablets.net_counters(self.cfg.serial, self.cfg.port, self._uids)
        except TabletError:
            return
        if self._counted is not None and self.measuring:
            for key in COUNTER_KEYS:  # written even when 0: measured, not missing (02 7)
                if key in now and key in self._counted:
                    # 2026-12-11 review: a counter that went down started over from 0 (a
                    # new socket, the card brought up again): what it holds now is new,
                    # it was counted as nothing
                    was = self._counted[key]
                    up = now[key] - was if now[key] >= was else now[key]
                    self._rise[key] = self._rise.get(key, 0) + up
        # a counter missing from one read (no socket for a moment) keeps its last value
        self._counted = {**(self._counted or {}), **now}

    def _window_from_measuring(self, rec: dict[str, Any]) -> None:
        """``dpw`` over measured seconds only (2026-11-27 R20261127-011120: the app's
        10-second window still held the warm-up seconds this side drops, so both tablets'
        first 7 s said 111/128 ms and coloured cell 0 yellow; the seconds said ~50). The
        app also starts its window over at a new source: the shorter window is the right
        one, and over fewer seconds the delay range is never larger, so the smaller value."""
        lo, hi = rec.get(k.DELAY_LOW_MS), rec.get(k.DELAY_HIGH_MS)
        if not isinstance(lo, int | float) or not isinstance(hi, int | float):
            return
        e = self._e
        self._delays = [d for d in self._delays if d[0] > e - PDV_WINDOW_S] + [(e, lo, hi)]
        ours = max(d[2] for d in self._delays) - min(d[1] for d in self._delays)
        app = rec.get(k.DELAY_WINDOW_MS)
        rec[k.DELAY_WINDOW_MS] = round(min(ours, app) if isinstance(app, int | float) else ours, 3)

    def _take(self, r: dict[str, Any]) -> None:
        """One second from the app. Measuring starts at the first second with packets and
        the PAT seen, and with playback on once it has settled as on a PC (05 2.1-2: "ok"
        two seconds in a row, at the latest 5 s after the picture began). 2026-10-24: both
        tablets' first 3-4 s were the player filling its buffer ("freeze") and coloured
        the first cell as a playback problem."""
        self._watch_spot(r)
        if not self.measuring or self._rewarm:
            if not self._warmed_up(r):
                return
            self._dark_s = 0
        if not self.measuring:
            self.measuring = True
            c = self.cfg
            header = {"ch": c.ch, "group": f"{c.group}:{c.port}", "serial": c.serial}
            self._recorder = Recorder(self.records_dir, c.run_id, c.device, c.build, header)
            self._event("ZL-INFO", "info", f"{self.cfg.device}: warm-up done, measuring")
        if self._rewarm:  # TAB-003: a new join after the app was started again
            self._rewarm = False
            down = 0
            if self._took_at is not None:  # the seconds it was down: no data, not squeezed out
                down = max(0, round(time.monotonic() - self._took_at) - 1)
                self._e += down
            self._event("ZL-INFO", "info", f"{self.cfg.device}: warm-up done again, measuring")
            if down:  # its cell is grey for them (05 5.3 "보고 누락")
                r = {**r, k.DOWN_S: down}
        if self._told_dark and r.get(k.PLAYBACK) not in (None, "none"):
            self._told_dark = False
            self._event("ZL-INFO", "info", f"{self.cfg.device}: the picture is there now",
                        clears=["ZL-TAB-015", "ZL-TAB-016"])  # fmt: skip
        rec = {key: v for key, v in r.items() if key not in APP_KEYS_DROPPED}
        rec = {"e": self._e, **self._wifi, **rec}
        if int(rec.get(k.WIFI_SCANS) or 0) and int(rec.get(k.LOST) or 0):  # R-25
            rec[k.SCAN_LOST] = int(rec[k.LOST])
        self._window_from_measuring(rec)
        self._e += 1
        self._took_at = time.monotonic()
        self.lost_total += int(rec.get(k.LOST, 0) or 0)
        assert self._recorder is not None
        self._recorder.write_second(rec["e"], {key: v for key, v in rec.items() if key != "e"})
        self._recent = [*self._recent[-30:], rec]
        why = trouble(rec)
        if why:
            self._screenshot(int(rec["e"]), why)
        closed = self._summarizer.add(rec)
        with self._lock:
            self.last_1s = rec
            self.summaries += [self._shape(p) for p in closed]

    def _screenshot(self, e: int, why: list[str]) -> None:
        """The tablet's screen for this second's trouble (F23), off the pull thread: one at
        a time, at most one a minute and ``PER_HOUR`` an hour, ``SCREEN_BUDGET_MB`` a test.
        Written beside its records as the PCs' evidence, so the report shows it. Packets
        only out of order never take a loss's place, as on a PC (GAP-296)."""
        order = only_reordered(why)
        now = time.monotonic()
        with self._shot_lock:
            self._shots = [x for x in self._shots if now - x[0] < 3600]
            counted = [t for t, was_order in self._shots if order or not was_order]
            if (len(counted) >= PER_HOUR or (counted and now - counted[-1] < MIN_GAP_S)
                    or self._shot_bytes >= SCREEN_BUDGET_MB << 20
                    or (order and self._order_bytes >= SCREEN_BUDGET_MB << 19)
                    or any(order or not x.order for x in self._shooting)):  # fmt: skip
                return
            self._shots.append((now, order))
            same = next((x for x in self._shooting if x.recording), None)
            if same is not None:  # the loss that came with them: it is on that video
                same.loss, same.order = (e, why), False
                return
            shot = _Shot(e, why, order)
            self._shooting.append(shot)
        threading.Thread(target=self._shoot, args=(shot,), daemon=True,
                         name=f"iptv-{self.cfg.device}-screen").start()  # fmt: skip

    def _shot_size(self, shot: _Shot, f: Path) -> None:
        size = f.stat().st_size
        with self._shot_lock:
            self._shot_bytes += size
            self._order_bytes += size if shot.order else 0

    def _recorded(self, shot: _Shot, info: dict[str, Any]) -> int:
        """The recording is over. A loss that came during it is what the picture shows, that
        many seconds later (as long as the video has them)."""
        with self._shot_lock:
            shot.recording = False
        if shot.loss is None:
            return 0
        late = shot.loss[0] - shot.e
        info["why"] = [*info["why"], *(f"{w} ({late} s later)" for w in shot.loss[1])]
        return min(late, RECORD_AFTER_S - 2)

    def _shoot(self, shot: _Shot) -> None:
        c, e, why = self.cfg, shot.e, shot.why
        stem = f"{c.run_id}_ev_e{e:06d}_ch{c.ch}"  # as the PCs' (records index)
        mp4, jpg = (self.records_dir / f"{stem}{x}" for x in (".mp4", ".jpg"))
        info: dict[str, Any] = {"e": e, "ch": c.ch, "why": why, "packets": None, "pcap": None,
                                "picture": None, "video": None, "kept_less": None,
                                "from_s": None, "to_s": None, "source": "tablet screen",
                                "recorded_utc": utc_now()}  # fmt: skip
        try:
            self.records_dir.mkdir(parents=True, exist_ok=True)
            buffer_s = c.buffer_ms / 1000
            try:
                self.tablets.screen_record(c.serial, mp4, math.ceil(buffer_s) + RECORD_AFTER_S)
            finally:
                late = self._recorded(shot, info)
                why = info["why"]
            info["video"] = mp4.name
            self._shot_size(shot, mp4)
            # a stall in the player itself (no loss, CC or P1 that second) is on the screen
            # when it is said, so it is over before the recording starts (receiverPC
            # 2026-11-01): the grid from the start, and said so; damage in the packets shows
            # after the buffer, when the grid is timed for it
            player_only = not any(w.split()[0] in ("lost", "reordered", "CC", "TR") for w in why)
            at_s = 0.0 if player_only else max(0.0, buffer_s - ARRIVAL_S) + late
            if self.render is not None:  # when it is on the screen, as the PCs' grid
                with self._draw_lock:
                    drawn = self.render(mp4, jpg, at_s)
                frozen = (drawn or {}).get("frozen") if isinstance(drawn, dict) else None
                if frozen:  # a freeze shown: red-bordered frames, and said in words
                    held = sum(b - a for a, b in frozen)
                    info["frozen"] = frozen
                    why = info["why"] = [*why, f"screen frozen {held:.1f} s"]
                    info["reading"] = {
                        "text": f"The tablet's screen froze for {held:.1f} s: "
                        "the frames in a red border show the same picture held."
                    }
                if player_only and not frozen:
                    info["reading"] = {
                        "text": "A short stall in the tablet's player (its own "
                        "report): over before the screen could be recorded; "
                        "the packets were clean."
                    }
                if jpg.is_file():
                    info["picture"] = jpg.name
                    self._shot_size(shot, jpg)
        except (TabletError, OSError) as err:  # an Android without screenrecord: one frame
            png = self.records_dir / f"{stem}.png"
            try:
                self.tablets.screenshot(c.serial, png)
                info["picture"] = png.name
                info["kept_less"] = f"one frame only: {err}"
                self._shot_size(shot, png)
            except (TabletError, OSError) as err2:
                info["kept_less"] = f"no screen picture: {err2}"
        finally:
            with self._shot_lock:
                self._shooting.remove(shot)
        # the tablet's own Wi-Fi and power lines of those minutes: they roll over in ~2 h
        # (receiverPC 2026-12-05, a tablet stall that could no longer be read)
        log = self.records_dir / f"{stem}.txt"
        try:
            self.tablets.log_slice(c.serial, log)
            info["log"] = log.name
            self._shot_size(shot, log)
        except (TabletError, OSError) as err:
            info["log"] = None
            info["log_missing"] = str(err)
        # the loss of those seconds is counted after the 1 s reorder window: written too
        # (receiverPC 2026-10-31: the json said "CC errors 10" for ~300 lost packets)
        lost = sum(int(r.get(k.LOST) or 0) for r in list(self._recent)
                   if e <= int(r.get("e", -1)) <= e + LATER_S)  # fmt: skip
        if lost and not any(w.startswith("lost") for w in why):
            info["why"] = [*why, f"lost {lost} in that and the next {LATER_S} s"]
        with contextlib.suppress(OSError):
            (self.records_dir / f"{stem}.json").write_text(json.dumps(info), encoding="utf-8")

    def _warmed_up(self, r: dict[str, Any]) -> bool:
        """One second of a warm-up; True when measuring can begin with it."""
        self._warm_s += 1
        there = int(r.get(k.RECEIVED, 0) or 0) > 0 and bool(r.get(k.PAT_SEEN))
        self._clean_s = self._clean_s + 1 if there and not int(r.get(k.LOST, 0) or 0) else 0
        if not there:
            return False
        if not self.cfg.play or self._settled(r.get(k.PLAYBACK)):
            return True
        if self._showing_s:
            return False  # a picture, not steady yet
        self._dark_s += 1
        return self._no_picture()

    def _no_picture(self) -> bool:
        """GAP-304: the channel comes and the player shows nothing until S-28 is up. At the
        start that is the tablet's player (09 TAB-015: the Controller ends the start and
        names the tablet), as on a PC: not while packets keep getting lost, nor before the
        player has had a channel that came late as long as one that came in time (NET-003).
        In a test that is on it is TAB-016. The packets are measured on in both (09).
        R20261203-201043: a lock screen over tablet-2 was called "no video", the router's."""
        c = self.cfg
        if self._halt.is_set() or self._warm_s < c.warmup_max_s:
            return False
        if self._dark_s < c.warmup_max_s - JOIN_WAIT_S:
            return False
        if self.measuring:
            self._event("ZL-TAB-016", "warn", f"{c.device}: no picture in {self._dark_s} s "
                        "since the app was started again; measuring goes on")  # fmt: skip
        elif self._clean_s < CLEAN_SECONDS:
            return False
        else:
            self._event("ZL-TAB-015", "error", f"Player did not start on {c.device}: no "
                        f"picture in {self._dark_s} s while the channel came")  # fmt: skip
        self._told_dark = True
        return True

    def _settled(self, pb: Any) -> bool:
        if pb not in (None, "none"):
            self._showing_s += 1  # the player has shown a picture
        self._ok_run = self._ok_run + 1 if pb == "ok" else 0
        return self._ok_run >= SETTLED_OK_S or self._showing_s > SETTLE_MAX_S

    def _shape(self, piece: dict[str, Any]) -> dict[str, Any]:
        return shape(piece, None, False, playback=self.cfg.play, bssid=self._ap)

    def status(self) -> dict[str, Any]:
        return {"id": self.cfg.device, "serial": self.cfg.serial, "ch": self.cfg.ch,
                "state": self.state, "measuring": self.measuring, "away": self._away,
                "lost_total": self.lost_total, "last_1s": self.last_1s,
                "recent_1s": self._recent[-RECENT_1S:]}  # fmt: skip

    def _event(self, code: str, level: Level, text: str, clears: list[str] | None = None) -> None:
        data: dict[str, Any] = {"module": "iptv", "device": self.cfg.device}
        if clears:
            data["clears"] = clears  # 02 8: the Controller takes a node's info only with these
        self.bus.publish(Event(code, level, text, data=data))


class _AppStartedAgain(Exception):
    """The app's record numbering began again: Android started it anew (TAB-003)."""


def _start_error(c: TabletConfig, e: TabletError) -> Exception:
    from core.protocol.envelope import ZlError

    return ZlError("TAB-017", f"{c.device}: could not start receiving on the tablet", e.why, e.fix)
