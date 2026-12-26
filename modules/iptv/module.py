"""IPTV module on a node (docs/12-architecture.md 2, docs/02-data.md 4).

Routes under /v1/modules/iptv/ start and stop the sender and the PC receiver; the
heartbeat carries their 1-second values; 5-minute summaries go to the node's store.
The node is RUNNING while any session runs and IDLE when all have stopped. Safe stop
closes receivers first, then senders (stop order, 05 2.1-2 rule 5).
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from core.blocks.spare_wifi import SpareWifi, spare_cards
from core.blocks.tablets import TabletError
from core.blocks.unicode_path import find_file
from core.events.bus import Event
from core.lifecycle.state_flow import CONTROLLER_RESTARTED, State
from core.protocol.envelope import Request, ZlError
from core.protocol.http_server import Query
from core.records.recorder import recover
from modules.iptv.defaults import DEFAULTS
from modules.iptv.probe import (
    LISTEN_S_MAX,
    SEND_S_MAX,
    Listener,
    probe_command,
    send_probe,
    wait_prime,
)
from modules.iptv.receiver.evidence import screen_render
from modules.iptv.receiver.perf import PerfCheck
from modules.iptv.receiver.session import ReceiverConfig, ReceiverSession
from modules.iptv.receiver.tablet import (
    SCREEN_CROP,
    HeldWifi,
    TabletConfig,
    TabletReceiver,
)
from modules.iptv.sender.commands import DEFAULT_TTL, QUALITIES
from modules.iptv.sender.prepare import Preparer
from modules.iptv.sender.prime import PrimedSender, PrimeFlow, prime_payload
from modules.iptv.sender.session import SenderConfig, SenderSession
from modules.iptv.sender.sources import digest, legacy_digest, list_sources, safe_name
from modules.iptv.sender.videos import VideoFolder
from modules.iptv.warmup import JOIN_WAIT_S, START_MAX_S

PREFIX = "/v1/modules/iptv"
# a finished made file and its description (prepare.generated_path), nothing else
MADE_NAME = re.compile(r"^ch\d{1,2}_(?:SD|HD|UHD)_\d{1,3}M(?:_f[0-9a-f]+)?\.(?:ts|json)$")
ACTIVE = (State.STARTING, State.RUNNING, State.FAULT)
# GAP-290: a faulted tablet has its app still receiving, its scans paused, its Wi-Fi held
TABLET_ACTIVE = ("RUNNING", "FAULT")


def _need(params: dict[str, Any], name: str, kind: type) -> Any:
    value = params.get(name)
    if not isinstance(value, kind) or isinstance(value, bool):
        raise ZlError(
            "DSC-012", "Request rejected", detail=f"params.{name} must be {kind.__name__}"
        )
    return value


class IptvModule:
    def __init__(self) -> None:
        self.node: Any = None
        # (ch, flow): flow -1 = multicast, 0/1 = primed analyzer/player copy (iptv 4.5)
        self.senders: dict[tuple[int, int], SenderSession | PrimedSender] = {}
        self.receivers: dict[int, ReceiverSession] = {}
        # tablets on this PC's USB (01-overview D3): one to three, by device name, on the
        # same channel or on different ones; the app on each tablet receives and plays
        self.tablet_rx: dict[str, TabletReceiver] = {}
        self._lock = threading.Lock()  # one change at a time (single queue rule)
        self._digests: dict[tuple[str, int, int], set[str]] = {}  # per file version
        # Summaries of stopped receivers (the last partial cell is made at stop) wait
        # here until the node collects them; dropping them would lose the final cell.
        self._pending: list[dict[str, Any]] = []
        self.preparer: Preparer | None = None
        self.listener = Listener()  # F17 step 5 multicast test
        self.perf: PerfCheck | None = None  # F17 step 4 PC speed (RCV-015)
        self.spare: SpareWifi | None = None  # the sender's spare Wi-Fi, down while it sends

    # ---------------------------------------------------------------- contract

    def attach(self, node: Any) -> None:
        self.node = node
        self._recover_records()
        self.videos = VideoFolder(Path(node.data_dir), node.module_dir("iptv", "settings"),
                                  node.module_dir("iptv", "cache") / "generated")  # fmt: skip
        self.preparer = Preparer(node.module_dir("iptv", "cache"), node.bus, node.procs_dir,
                                 folder=self.videos.generated)  # fmt: skip
        self.perf = PerfCheck(node.module_dir("iptv", "cache"), node.procs_dir,
                              idle_cpu=lambda: node.resources.read().cpu_pct)  # fmt: skip
        node.api.command(f"{PREFIX}/sender/start", self.sender_start)
        node.api.command(f"{PREFIX}/sender/stop", self.sender_stop)
        node.api.command(f"{PREFIX}/sender/prepare", self.prepare)
        node.api.command(f"{PREFIX}/sender/prepare/cancel", self.prepare_cancel)
        node.api.command(f"{PREFIX}/receiver/start", self.receiver_start)
        node.api.command(f"{PREFIX}/receiver/stop", self.receiver_stop)
        node.api.command(f"{PREFIX}/receiver/channel", self.receiver_channel)
        node.api.command(f"{PREFIX}/tablet/start", self.tablet_start)
        node.api.command(f"{PREFIX}/tablet/stop", self.tablet_stop)
        node.api.command(f"{PREFIX}/sender/probe", self.sender_probe)
        node.api.command(f"{PREFIX}/receiver/perfcheck", self.perfcheck)
        node.api.get(f"{PREFIX}/sender/sources", self.sources)
        node.api.command(f"{PREFIX}/sender/videos", self.videos_set)  # S-70 (GAP-195)
        node.api.file(f"{PREFIX}/sender/made_file", self.made_file)  # the offline kit
        node.api.command(f"{PREFIX}/receiver/perfcheck/cancel", self.perfcheck_cancel)
        node.api.command(f"{PREFIX}/receiver/desktop", self.desktop_check)
        node.api.command(f"{PREFIX}/receiver/probe", self.receiver_probe)
        node.api.command(f"{PREFIX}/receiver/probe/result", self.receiver_probe_result)
        node.module_data["iptv"] = self.status
        node.summary_sources.append(self._take_summaries)
        # GAP-253: Wi-Fi a crash left down comes back
        self.spare = SpareWifi(Path(node.data_dir) / "spare-wifi.json")
        threading.Thread(target=self._spare_back, name="iptv-spare-wifi-back",
                         daemon=True).start()  # fmt: skip
        # a crash or power loss during a tablet test: put back what it had paused (TAB-018)
        tablets = getattr(node, "tablets", None)
        if tablets is not None:
            threading.Thread(target=tablets.resume_timer_scans, name="iptv-scans-back",
                             daemon=True).start()  # fmt: skip
            threading.Thread(target=tablets.release_wifi, name="iptv-wifi-back",
                             daemon=True).start()  # TAB-019 as well  # fmt: skip
            threading.Thread(target=tablets.stop_left_receiving, name="iptv-tablets-stop",
                             daemon=True).start()  # one still receiving (GAP-300)  # fmt: skip

    def safe_stop(self, reason: str) -> None:
        # a video being made stops too (iptv 1-1-2) — except when only the Controller came
        # back while nothing sends or receives: closing and opening the window (which ends
        # an idle service) must not throw away a movie half made (GAP-124)
        idle_restart = reason == CONTROLLER_RESTARTED and not self.senders and not self.receivers
        if self.preparer is not None and not idle_restart:
            self.preparer.cancel()
        if self.perf is not None:
            self.perf.cancel()  # a PC speed test too (RCV-015)
        with self._lock:
            order: list[SenderSession | PrimedSender | ReceiverSession] = [
                *self.receivers.values(),  # receivers close first (stop order)
                *self.senders.values(),
            ]
            # 2026-12-11 review: one stop that failed ended this, and the sender's flows
            # (stopped last) went on sending; every one is stopped, the first failure after
            failed: Exception | None = None
            for t in self.tablet_rx.values():  # tablets are receivers too: first
                try:
                    if t.state in TABLET_ACTIVE:
                        t.stop()
                except Exception as e:
                    failed = failed or e
                self._keep_summaries(t)
            self.tablet_rx.clear()
            for session in order:
                try:
                    if session.flow.state in ACTIVE:
                        session.stop()
                except Exception as e:
                    failed = failed or e
            for r in self.receivers.values():
                self._keep_summaries(r)
            self.receivers.clear()
            self.senders.clear()
            self._spare_back()  # GAP-253: nothing sends now
            if failed is not None:
                raise failed

    def restore_settings(self) -> list[dict[str, Any]]:
        """Reset All (node /v1/reset): what the tablets had paused for a test is put
        back (TAB-018), also after a crash left it so, and one that did not hear the stop
        is told again (GAP-300)."""
        back = [
            {"what": f"Wi-Fi {nic}", "ok": v == "on", "detail": "back on" if v == "on" else v}
            for nic, v in self._spare_back().items()
        ]
        tablets = getattr(self.node, "tablets", None)
        if tablets is None:
            return back  # GAP-253
        return [*back, *tablets.stop_left_receiving(), *tablets.resume_timer_scans(),
                *tablets.release_wifi()]  # TAB-018/019  # fmt: skip

    def clean_check(self) -> list[str]:
        """F11 Reset All (02 4 ``/v1/reset``): what is still running after the stop."""
        left = (
            [f"CH{ch} sender" for ch, _ in self.senders]
            + [f"CH{ch} receiver" for ch in self.receivers]
            + [f"{device} receiver" for device in self.tablet_rx]
        )
        if self.preparer is not None and self.preparer.status().get("busy"):
            left.append("a video is still being made")
        if self.listener.busy():
            left.append("a multicast test is still listening")
        if self.perf is not None and self.perf.busy():
            left.append("a PC speed test is still running")
        return left

    # ---------------------------------------------------------------- commands

    def sender_start(self, req: Request) -> dict[str, Any]:
        p = req.params
        if "videos" in p:  # S-70 (GAP-195)
            self._use_videos(p.get("videos"))
        ch, muxrate = _need(p, "ch", int), _need(p, "muxrate_bps", int)
        prime = _prime_flow(p.get("prime"), req.run_id)
        file, source = self._source(p, ch, muxrate)
        cfg = SenderConfig(
            ch=ch,
            file=file,
            source=source,
            dest_ip="0.0.0.0" if prime else _need(p, "dest_ip", str),  # primed: from the prime
            port=0 if prime else _need(p, "port", int),
            muxrate_bps=muxrate,
            ttl=int(p.get("ttl", DEFAULT_TTL)),
            local_address=p.get("local_address"),
        )
        # (ch, flow): -1 multicast; primed 2 * slot + flow, a flow per receiver (2026-11-26)
        key = (ch, 2 * prime.slot + prime.flow if prime else -1)
        with self._lock:
            if key in self.senders and self.senders[key].flow.state in ACTIVE:
                raise ZlError("RUN-012", f"CH{cfg.ch} is already sending")
            run_dir = self._run_dir(req)
            session: SenderSession | PrimedSender = (
                PrimedSender(cfg, prime, run_dir, self.node.bus, self.node.procs_dir)
                if prime else SenderSession(cfg, run_dir, self.node.bus, self.node.procs_dir)
            )  # fmt: skip
            keep = p.get("spare_wifi_keep")
            if isinstance(keep, list):  # GAP-253: before the first packet goes out
                self._spare_off([str(k) for k in keep])
            self._node_starting()
            self._begin(session)  # primed: returns at once, sends when the prime comes
            self.senders[key] = session
            self._node_settle()
            return session.status() | {"ssrc": session.ssrc}

    def prepare(self, req: Request) -> dict[str, Any]:
        """Make the generated videos that are missing (iptv 1-1-2); returns at once."""
        p = req.params
        if "videos" in p:  # S-70: in that folder (GAP-195)
            self._use_videos(p.get("videos"))
        quality = _need(p, "quality", str)
        if quality not in QUALITIES:
            raise ZlError("DSC-012", "Request rejected", detail="params.quality must be UHD or HD")
        muxrate = _need(p, "muxrate_bps", int)
        chans = p.get("channels")
        if not isinstance(chans, list) or not all(isinstance(c, dict) for c in chans):
            raise ZlError("DSC-012", "Request rejected", detail="params.channels must be a list")
        out, todo, sources = [], [], {}
        for c in chans:
            ch = _need(c, "ch", int)
            file = c.get("file")
            if isinstance(file, str) and file and find_file(Path(file)) is not None:
                out.append({"ch": ch, "state": "ready", "source": "file"})
                continue
            todo.append(ch)
            media = self._media_file(ch, c.get("source"))
            if media is not None:
                sources[ch] = media
        assert self.preparer is not None
        only = bool(p.get("only", False))  # the latest choice: other making stops (GAP-116)
        whole = p.get("length") == "whole"  # S-55: the whole movie
        for r in self.preparer.request(quality, muxrate, todo, sources, only=only, whole=whole):
            out.append(r | {"source": "media" if r["ch"] in sources else "generated"})
        return {"channels": sorted(out, key=lambda r: r["ch"])}

    def sources(self, q: Query | None) -> dict[str, Any]:
        """02 4 ``GET sender/sources``: the S-48 media folder (iptv 1-1), each file with the
        made videos it has (``made``: start at once) and ``generated_made`` for the
        generated one (2026-10-17)."""
        if q is not None and "videos" in q.params:  # S-70: that folder's list (GAP-195)
            self._use_videos(q.params.get("videos"))
        out = list_sources(self.media_dir)
        made = self.preparer.made() if self.preparer is not None else []
        for f in out["files"]:
            tags = self._tags(self.media_dir / str(f.get("name")))
            f["made"] = [{k: v for k, v in m.items() if k != "digest"}
                         for m in made if m["digest"] in tags]  # fmt: skip
            own = (self.preparer.made_as_is(self.media_dir / str(f.get("name")))
                   if self.preparer is not None else None)  # fmt: skip
            if own is not None:  # a made file itself (the kit): ready on its channel
                f["made"].append({"quality": own["quality"], "ch": own["ch"],
                                  "mbps": int(own["muxrate_bps"]) // 1_000_000,
                                  "whole": False, "as_is": True})  # fmt: skip
        out["generated_made"] = [
            {k: v for k, v in m.items() if k != "digest"} for m in made if m["digest"] is None
        ]
        return out

    def made_file(self, q: Query) -> Path:
        """02 4 ``GET sender/made_file?name=``: one finished made file or its description,
        for the offline kit (2026-10-31: the three 10-minute movies come from the sender
        that made them). A link beside it, removed after sending; nothing else is served."""
        name = str(q.params.get("name", ""))
        if not MADE_NAME.match(name) or self.preparer is None:
            raise ZlError("DSC-012", "Request rejected", detail="name of a made file")
        src = self.preparer.folder / name
        if not src.is_file() or src.is_symlink():
            raise ZlError("RPT-005", f"No made file {name}", detail=str(src))
        out = self.preparer.folder / f".send-{uuid.uuid4().hex}{src.suffix}"
        try:
            os.link(src, out)  # the same folder: no 2.6 GB copy
        except OSError:
            shutil.copyfile(src, out)
        return out

    def _tags(self, path: Path) -> set[str]:
        """The digests a made file of this original may carry (content, and the name +
        change time of files made before 2026-10-17); read once per file version."""
        try:
            st = path.stat()
        except OSError:
            return set()
        k = (str(path), st.st_size, st.st_mtime_ns)
        if k not in self._digests:
            try:
                self._digests[k] = {f"f{digest(path)}", f"f{legacy_digest(path)}"}
            except OSError:
                return set()
        return self._digests[k]

    @property
    def media_dir(self) -> Path:
        """Where users put their videos (iptv 1-1): kept on removal (user data); the
        sender PC's video folder (S-70, GAP-195)."""
        self.videos.folder.mkdir(parents=True, exist_ok=True)
        return self.videos.folder

    def videos_set(self, req: Request) -> dict[str, Any]:
        """02 4 ``sender/videos`` {folder}: S-70 on this PC (remembered here)."""
        got = self._use_videos(req.params.get("folder", ""))
        return {**got, "free_mb": self.videos.free_mb()}

    def _use_videos(self, raw: Any) -> dict[str, Any]:
        """Change the video folder if S-70 names another; never while videos are made."""
        new = self.videos.target(raw)
        if new == self.videos.folder:
            return {"folder": str(new), "moved": 0, "left": 0}
        if self.preparer is not None and self.preparer.status()["busy"]:
            raise ZlError("RUN-012", "The video folder changes only while no video is being "
                          "made", "Videos are being made now.",
                          "Wait until they are made, or cancel it, then try again.")  # fmt: skip
        got = self.videos.set(raw)
        if self.preparer is not None:
            self.preparer.set_folder(self.videos.generated)
        return got

    def _media_file(self, ch: int, name: Any, tell: bool = True) -> Path | None:
        """The S-48 file of a channel, or None (Generated). A missing one falls back to
        the generated video with SND-001 (iptv 1-1), never stops the start."""
        if name in (None, "", "Generated"):
            return None
        found = find_file(self.media_dir / str(name)) if safe_name(name) else None
        if found is None and tell:
            self.node.bus.publish(Event(
                "ZL-SND-001", "warn", f"CH{ch} source {name} missing, using the generated video",
                data={"file": str(name), "why": "file missing", "ch": ch},
            ))  # fmt: skip
        return found

    def prepare_cancel(self, _: Request) -> dict[str, Any]:
        assert self.preparer is not None
        return {"cancelled": self.preparer.cancel()}

    def sender_stop(self, req: Request) -> dict[str, Any]:
        ch = _need(req.params, "ch", int)
        with self._lock:
            gone = [self.senders.pop(k) for k in sorted(self.senders) if k[0] == ch]
            failed: Exception | None = None
            for session in gone:  # every flow of the channel (primed: two)
                try:  # one flow that fails to stop leaves no other one sending
                    if session.flow.state in ACTIVE:
                        session.stop()
                except Exception as e:
                    failed = failed or e
            if not self.senders:
                self._spare_back()  # GAP-253: the last channel stopped
            self._node_settle()
            if failed is not None:
                raise failed
            return {"ch": ch, "stopped": bool(gone)}

    def _spare_off(self, keep: list[str]) -> None:
        """GAP-253 (2026-12-12 user: "앱이 끄고 켜게해"): this PC's Wi-Fi that the test does
        not use goes down while it sends -- a driver that resets holds up all sending."""
        spare: SpareWifi | None = getattr(self, "spare", None)  # set at attach
        if spare is None:
            return
        links = list(getattr(self.node, "links", None) or [])
        for nic, done in spare.off(spare_cards(links, keep)).items():
            if done == "off":
                self.node.bus.publish(Event(
                    "ZL-INFO", "info", f"Wi-Fi {nic} turned off while this PC sends (a Wi-Fi "
                    "driver that resets holds up sending); it comes back on when the sending "
                    "ends", data={"spare_wifi": nic},
                ))  # fmt: skip
            else:
                self.node.bus.publish(Event(
                    "ZL-NET-025", "warn", f"Wi-Fi {nic} is on and could not be turned off "
                    f"({done}). Turning it off during the test is advised (it can hold up "
                    "sending).", data={"spare_wifi": nic},
                ))  # fmt: skip

    def _spare_back(self) -> dict[str, str]:
        spare: SpareWifi | None = getattr(self, "spare", None)  # set at attach
        if spare is None:
            return {}
        back = spare.restore_all()
        for nic, done in back.items():
            if done == "on":
                self.node.bus.publish(Event("ZL-INFO", "info", f"Wi-Fi {nic} back on "
                                            "(it was off while this PC sent)",
                                            data={"spare_wifi": nic}))  # fmt: skip
            else:
                by_hand = (
                    f'netsh interface set interface name="{nic}" admin=enabled'
                    if spare.platform == "win32"
                    else f"sudo ip link set dev {nic} up"
                )
                self.node.bus.publish(Event(
                    "ZL-NET-024", "warn", f"Wi-Fi {nic} was turned off while this PC sent and "
                    f"did not come back on ({done}). By hand: {by_hand}",
                    data={"spare_wifi": nic},
                ))  # fmt: skip
        return back

    def receiver_start(self, req: Request) -> dict[str, Any]:
        p = req.params
        cfg = ReceiverConfig(
            run_id=req.run_id or "R-unknown",
            device=str(p.get("device", "pc")),
            ch=_need(p, "ch", int),
            group=_need(p, "group", str),
            port=_need(p, "port", int),
            interface_ip=str(p.get("interface_ip", "0.0.0.0")),
            warmup_max_s=float(p.get("warmup_max_s", START_MAX_S)),
            cell_s=int(p.get("cell_s", 300)),
            build=self.node.build,
            playback=dict(p["playback"]) if isinstance(p.get("playback"), dict) else None,
            prime=_receiver_prime(p.get("prime"), req.run_id),
            evidence=p.get("evidence") is True,
        )
        with self._lock:
            if cfg.ch in self.receivers and self.receivers[cfg.ch].flow.state in ACTIVE:
                raise ZlError("RUN-012", f"CH{cfg.ch} is already being received")
            session = ReceiverSession(
                cfg, self._run_dir(req), self.node.bus, procs_dir=self.node.procs_dir,
                cpu_of=lambda: self.node.resources.read().cpu_pct,
                desktop=self.node.desktop if self.node.player_host == "desktop" else None,
                held_elsewhere=functools.partial(self._held_by_other, cfg.ch),
                wifi_of=self._wifi_of,
            )  # fmt: skip
            self._node_starting()
            sender_ip = (cfg.prime or {}).get("sender_ip")
            if sender_ip and cfg.interface_ip not in ("", "0.0.0.0"):
                self.node.reach_sender(str(sender_ip), cfg.interface_ip)  # GAP-158
                self.node.own_card_only(cfg.interface_ip)  # GAP-321
                self.node.hear_the_router_ask(cfg.interface_ip, cfg.device)  # GAP-322
            self._begin(session)  # returns after join; warm-up continues on its thread
            self.receivers[cfg.ch] = session
            self._node_settle()
            return {"ch": cfg.ch, "state": session.flow.state.value}

    def receiver_stop(self, req: Request) -> dict[str, Any]:
        ch = _need(req.params, "ch", int)
        with self._lock:
            session = self.receivers.pop(ch, None)
            try:
                if session is not None and session.flow.state in ACTIVE:
                    session.stop()
            finally:  # a failed stop still keeps what it measured and settles the PC
                if session is not None:
                    self._keep_summaries(session)
                self._node_settle()
            startup = session.analyzer.startup.to_dict() if session and session.analyzer else None
            return {"ch": ch, "stopped": session is not None, "startup": startup}

    def tablet_start(self, req: Request) -> dict[str, Any]:
        """A tablet on this PC's USB receives a channel (02 4, iptv 3.5)."""
        p = req.params
        buffer_ms = int(p.get("buffer_ms", DEFAULTS["S-25"]))
        cfg = TabletConfig(
            run_id=req.run_id or "R-unknown",
            device=_need(p, "device", str),
            serial=_need(p, "serial", str),
            ch=_need(p, "ch", int),
            group=_need(p, "group", str),
            port=_need(p, "port", int),
            build=self.node.build,
            cell_s=int(p.get("cell_s", 300)),
            play=p.get("play", True) is not False,
            buffer_ms=buffer_ms,
            warmup_max_s=float(p.get("warmup_max_s", START_MAX_S)),
            prime=_tablet_prime(p.get("prime")),
        )
        with self._lock:
            old = self.tablet_rx.get(cfg.device)
            if old is not None and old.state in TABLET_ACTIVE:  # FAULT: stop it first
                raise ZlError("RUN-012", f"{cfg.device} is already receiving")
            held = self._join_wifi(cfg.device, cfg.serial, p.get("bands"))
            ffmpeg = self.node.tools.path("ffmpeg")  # the PCs' evidence picture (F23)
            render = (screen_render(self.node.procs_dir, ffmpeg, SCREEN_CROP)
                      if ffmpeg else None)  # fmt: skip
            t = TabletReceiver(cfg, self._run_dir(req), self.node.bus, self.node.tablets,
                               held=held, render=render)  # fmt: skip
            self._node_starting()
            self._begin(t)
            self.tablet_rx[cfg.device] = t
            if cfg.prime:  # GAP-322: the router has to find it to send to it
                self.node.hear_the_router_ask(self.node.tablets.address(cfg.serial), cfg.device)
            self._node_settle()
            return {"device": cfg.device, "ch": cfg.ch, "state": t.state}

    def _join_wifi(self, device: str, serial: str, bands: Any) -> HeldWifi | None:
        """S-51 / TAB-014: the tablet onto the Wi-Fi picked for it (its password added by
        the Controller, kept in memory for this test only); a tablet already on it is left
        as it is. Returns the network it stays on for the test (TAB-019): that one, or
        the one it is on now when none was picked ("Wi-Fi: keep")."""
        band = bands[0] if isinstance(bands, list) and bands else None
        if not isinstance(band, dict) or not band.get("ssid"):
            try:  # none picked: the tablet stays on the Wi-Fi it is on
                on = self.node.tablets.wifi_status(serial).get("ssid")
            except TabletError:
                return None
            tried = ""
            last = self.node.tablets.last_wifi(serial) if not on else None
            if last:
                # 2026-12-11 (user "다 해", GAP-242): Android had turned off joining the
                # saved test network by itself ("Sign-in is required": no internet), so
                # tablet-1 stayed on none. The network it was held on last time is tapped
                # once in Settings (its saved password; nothing typed), before the app
                # plays, so no picture is covered
                got = self.node.tablets.tap_saved(serial, last)
                if got.get("joined"):
                    on = last
                    self.node.bus.publish(Event(
                        "ZL-INFO", "info",
                        f"{device}: was on no Wi-Fi; joined {last} again, the network of its "
                        "last test (tapped in Settings, Wi-Fi: Android had stopped joining it "
                        "by itself)", device=device,
                        data={"module": "iptv", "device": device}))  # fmt: skip
                else:
                    tried = f" Tried {last} (its last test's network): {got.get('why')}."
            if not on:
                # 2026-12-10 (R20261210-205154): tablet-1 was on no Wi-Fi after the router
                # moved its channel; the start said only "no video after warm-up". The
                # Controller names a node's event by data.device (else it is the PC's)
                self.node.bus.publish(Event(
                    "ZL-TAB-005", "warn",
                    f"{device}: not connected to any Wi-Fi, so it will get no video.{tried} "
                    "No test Wi-Fi is set, so ZeroLoss does not connect it: connect it on "
                    "the tablet, or set the Test Wi-Fi.", device=device,
                    data={"device": device}))  # fmt: skip
                return None
            # an open network (the router's TV SSID) is joined again with no password
            # (receiverPC 2026-10-31: Android will not go back to it by itself)
            try:
                kind = self.node.tablets.saved_security(serial, str(on))
            except TabletError:
                kind = None
            self._own_mac(device, serial, str(on), kind)
            return HeldWifi(str(on), "Open" if kind == "Open" else None)
        try:
            got = self.node.tablets.join_wifi(serial, str(band["ssid"]),
                                              str(band.get("security") or "Open"),
                                              str(band.get("password") or ""))  # fmt: skip
        except TabletError as e:
            raise ZlError("TAB-014", f"{device}: could not join {band['ssid']!r}", e.why,
                          e.fix) from e  # fmt: skip
        if got.get("joined"):
            self.node.bus.publish(Event("ZL-INFO", "info",
                                        f"{device}: joined Wi-Fi {got['ssid']} ({got.get('ip')})",
                                        data={"module": "iptv", "device": device}))  # fmt: skip
        return HeldWifi(str(band["ssid"]), str(band.get("security") or "Open"),
                        str(band.get("password") or ""))  # fmt: skip

    def _own_mac(self, device: str, serial: str, ssid: str, kind: str | None) -> None:
        """TAB-020 (2026-11-05 user: "앱이 알아서 tablet MAC으로 바꿔라 / 매번 고치기
        귀찮아"): a tablet the person put on its network by hand joins with a random MAC,
        and a router that passes the video to registered MACs only gave it nothing. An
        open network is joined again with the tablet's own MAC; a network with a password
        cannot be (its password is not known here): said, with how to make it automatic."""
        if not self.node.tablets.random_mac(serial):
            return
        if kind == "Open":
            try:
                self.node.tablets.join_wifi(serial, ssid, "Open")
            except TabletError as e:
                raise ZlError("TAB-014", f"{device}: could not join {ssid!r} with its own MAC",
                              e.why, e.fix) from e  # fmt: skip
            self.node.bus.publish(Event("ZL-INFO", "info",
                                        f"{device}: joined Wi-Fi {ssid} again with its own MAC",
                                        data={"module": "iptv", "device": device}))  # fmt: skip
            return
        self.node.bus.publish(Event(
            "ZL-TAB-020", "warn",
            f"{device}: on Wi-Fi {ssid} with a random MAC, not its own",
            data={"module": "iptv", "device": device, "ssid": ssid}))  # fmt: skip

    def tablet_stop(self, req: Request) -> dict[str, Any]:
        device = _need(req.params, "device", str)
        with self._lock:
            t = self.tablet_rx.pop(device, None)
            try:
                if t is not None and t.state in TABLET_ACTIVE:
                    t.stop()
            finally:  # a failed stop still keeps what it measured and settles the PC
                if t is not None:
                    self._keep_summaries(t)
                self._node_settle()
            return {"device": device, "stopped": t is not None}

    def receiver_channel(self, req: Request) -> dict[str, Any]:
        """03 F19: one receiver to another channel (02 4). The answer comes at the first
        packet or the join failure; normal playback and the Leave check go to the zaps file."""
        p = req.params
        device = str(p.get("device", "pc"))
        with self._lock:
            mine = [
                r for r in self.receivers.values()
                if r.cfg.device == device and r.flow.state in ACTIVE
            ]  # fmt: skip
            if p.get("from_ch") is not None:
                from_ch = _need(p, "from_ch", int)
                mine = [r for r in mine if r.cfg.ch == from_ch]
            if len(mine) != 1:
                raise ZlError(
                    "RUN-012", f"{device}: {len(mine)} receivers match",
                    "A channel change needs exactly one running receiver of the device.",
                    "Give from_ch (the channel it receives now).",
                )  # fmt: skip
            session = mine[0]
        method = str(p.get("join_method", "A"))
        mode = str(p.get("mode", "manual"))
        if method not in ("A", "B") or mode not in ("manual", "auto"):
            raise ZlError("DSC-012", "Request rejected", detail="join_method A|B, mode manual|auto")
        timeout = p.get("success_timeout_s")
        return session.switch(
            _need(p, "ch", int), _need(p, "group", str), _need(p, "port", int),
            join_method=method, mode=mode, prime=_receiver_prime(p.get("prime"), req.run_id),
            timeout_s=float(timeout) if timeout is not None else None,
            wait_s=JOIN_WAIT_S + 2.0,
        )  # fmt: skip

    def _wifi_of(self, ip: str) -> dict[str, Any] | None:
        """The node's Wi-Fi reading of the card with this address (02 5 ``links``);
        None for a wired card or an unspecified address (GAP-104 3)."""
        for x in list(getattr(self.node, "links", []) or []):
            if x.ip == ip and x.wifi is not None:
                return dict(x.to_dict().get("wifi") or {})
        return None

    def _held_by_other(self, slot: int, group: str, port: int) -> bool:
        """Another receiver of this node still has the group joined: the router keeps
        sending it after our Leave, so the Leave check would be wrong (03 F19)."""
        return any(
            s != slot and r.flow.state in ACTIVE and (r.cfg.group, r.cfg.port) == (group, port)
            for s, r in list(self.receivers.items())
        )

    # ---------------------------------------------------------------- multicast test (F17 5)

    def sender_probe(self, req: Request) -> dict[str, Any]:
        p = req.params
        ch, seconds = _need(p, "ch", int), _seconds(p, SEND_S_MAX, 2)
        self._idle_only()
        pr = _prime_flow(p.get("prime"), req.run_id)
        if pr is not None:  # primed test: send to where the prime came from (iptv 4.5)
            wait = float(p.get("prime_wait_s", 5))
            dest, port = wait_prime(p.get("local_address"), pr.q, pr.run_id, ch, wait)
        else:
            dest, port = _need(p, "dest_ip", str), _need(p, "port", int)
        argv = probe_command(
            SenderConfig.tsp, dest, port, seconds, int(p.get("ttl", DEFAULT_TTL)),
            p.get("local_address"), pr.p if pr else None,
        )  # fmt: skip
        log = Path(self.node.data_dir) / "logs" / f"tsp_probe_ch{ch}.log"
        return send_probe(argv, self.node.procs_dir, log, seconds, ch)

    def receiver_probe(self, req: Request) -> dict[str, Any]:
        p = req.params
        ch = _need(p, "ch", int)
        self._idle_only()
        # 2026-11-26 (a new router, S-18 On): the primed probe's packet to the sender left
        # on this PC's default route (the home Wi-Fi), never the router: "no prime from
        # the receiver in 3 s". The way to the sender, as receiver_start does (GAP-158)
        given = p.get("prime")
        sender_ip = given.get("sender_ip") if isinstance(given, dict) else None
        interface_ip = str(p.get("interface_ip") or "")
        if sender_ip and interface_ip not in ("", "0.0.0.0"):
            self.node.reach_sender(str(sender_ip), interface_ip)
        probe_id = self.listener.start(
            _need(p, "group", str), _need(p, "port", int),
            str(p.get("interface_ip", "0.0.0.0")), _seconds(p, LISTEN_S_MAX, 4),
            m2u=p.get("m2u") is True, prime=_probe_prime(p.get("prime"), req.run_id, ch),
        )  # fmt: skip
        return {"probe_id": probe_id}

    def perfcheck(self, req: Request) -> dict[str, Any]:
        """F17 step 4 (05 4.2-1, RCV-015): can this PC play the quality? Only warns."""
        p = req.params
        quality = _need(p, "quality", str)
        if quality not in QUALITIES:
            raise ZlError("DSC-012", "Request rejected", detail="params.quality must be UHD or HD")
        assert self.perf is not None
        return self.perf.check(quality, _need(p, "muxrate_bps", int), p.get("measure") is True)

    def desktop_check(self, req: Request) -> dict[str, Any]:
        """F17 step 4 (03 F20, RCV-010): with playback on, Agent Desktop must be there."""
        if getattr(self.node, "player_host", "self") != "desktop":
            return {"needed": False, "connected": None}
        wait_s = min(max(float(req.params.get("wait_s") or 0.0), 0.0), 10.0)
        if not self.node.desktop.wait_connected(wait_s):
            raise ZlError(
                "RCV-010", "Agent Desktop is not running on this PC",
                "The player needs the screen of a logged-in user (03 F20).",
                "Log in on this PC (automatic login is best), or turn PC playback off (S-49).",
            )  # fmt: skip
        return {"needed": True, "connected": True, "clears": ["ZL-RCV-010"]}

    def perfcheck_cancel(self, _: Request) -> dict[str, Any]:
        """Stop order / rolled-back start: a sample being made stops too (like prepare)."""
        assert self.perf is not None
        was = self.perf.busy()
        self.perf.cancel()
        return {"cancelled": was}

    def receiver_probe_result(self, req: Request) -> dict[str, Any]:
        return self.listener.result(_need(req.params, "probe_id", str))

    def _idle_only(self) -> None:
        with self._lock:
            sessions: list[SenderSession | PrimedSender | ReceiverSession] = [
                *self.senders.values(),
                *self.receivers.values(),
            ]
            if any(s.flow.state in ACTIVE for s in sessions):
                raise ZlError(
                    "RUN-012", "A test is running", "The multicast test runs only between tests."
                )

    # ---------------------------------------------------------------- status

    def status(self) -> dict[str, Any]:
        """Heartbeat ``module_data.iptv`` (02 5). Read without the lock (a start may hold
        it for a tablet's Wi-Fi), from copies: a start or stop changing them meanwhile
        ended the heartbeat ("dictionary changed size during iteration", 2026-12-11 review)."""
        return {
            "sender": {"channels": [s.status() for s in list(self.senders.values())]},
            "prepare": self.preparer.status() if self.preparer else {"busy": False, "channels": []},
            "receivers": [
                {
                    "id": r.cfg.device,
                    "ch": r.cfg.ch,
                    "slot": slot,
                    "state": r.flow.state.value,
                    "measuring": r.measuring,
                    "lost_total": r.lost_total,
                    "last_1s": r.last_1s,
                    "recent_1s": list(r.recent_1s),
                }
                for slot, r in list(self.receivers.items())
            ],
            "tablets": [t.status() for t in list(self.tablet_rx.values())],
        }

    # ---------------------------------------------------------------- helpers

    def _recover_records(self) -> None:
        """F12 / 20 GAP-47: files left open by a crash get their last partial line cut and
        a "recovered" footer, before anything new is written."""
        repaired = []
        for folder in sorted(Path(self.node.data_dir).glob("runs/*/raw/*")):
            if folder.is_dir():
                repaired += recover(folder)
        if repaired:
            self.node.bus.publish(
                Event(
                    "ZL-INFO",
                    "info",
                    f"{len(repaired)} record file(s) closed after an unexpected stop",
                    data={"module": "iptv", "files": [str(p) for p in repaired]},
                )
            )

    def _take_summaries(self) -> list[dict[str, Any]]:
        every: list[ReceiverSession | TabletReceiver] = [
            *self.receivers.values(),
            *self.tablet_rx.values(),
        ]
        for r in every:
            self._keep_summaries(r)
        out, self._pending = self._pending, []
        return out

    def _keep_summaries(self, r: ReceiverSession | TabletReceiver) -> None:
        for s in r.take_summaries():
            self._pending.append({"run_id": r.cfg.run_id, "device": r.cfg.device, **s})  # 02 6

    def _source(self, p: dict[str, Any], ch: int, muxrate: int) -> tuple[Path, str]:
        """The file to send: the plan's prepared file, else the S-48 user file made for
        sending, else the generated video. A missing or unmade file falls back to the
        generated one with one SND-001 (iptv 1-1)."""
        given = p.get("file")
        if isinstance(given, str) and given:
            found = find_file(Path(given))
            if found is not None:
                return found, "file"
        quality = str(p.get("quality", "UHD"))
        wanted = p.get("source") not in (None, "", "Generated")
        media = self._media_file(ch, p.get("source"), tell=False) if wanted else None
        if media is not None and self.preparer is not None:
            made = self.preparer.ready(quality, ch, muxrate, media, p.get("length") == "whole")
            if made is not None:
                return made, "media"
        generated = self.preparer.ready(quality, ch, muxrate) if self.preparer else None
        if generated is None:
            raise ZlError(
                "SND-001",
                f"Video for CH{ch} is not prepared",
                str(given or p.get("source") or f"generated {quality}"),
                "Prepare the videos first (zeroloss prepare) or start again.",
            )
        if (isinstance(given, str) and given) or wanted:
            what = given or p.get("source")
            why = "file missing" if media is None else "not made for sending"
            self.node.bus.publish(Event(
                "ZL-SND-001", "warn", f"CH{ch} source {what} {why}, using the generated video",
                data={"file": what, "why": why, "ch": ch},
            ))  # fmt: skip
            return generated, "generated_fallback"
        return generated, "generated"

    def _run_dir(self, req: Request) -> Path:
        return Path(self.node.data_dir) / "runs" / (req.run_id or "no-run")

    def _node_starting(self) -> None:
        if self.node.flow.state is State.IDLE:
            # a new test: the earlier tests' data the Controller has fetched goes first
            # (2026-10-31 user: "메모리 쌓이지 않게")
            clean = getattr(self.node, "clean_fetched", None)
            if clean is not None:
                threading.Thread(target=clean, name="clean-fetched", daemon=True).start()
            self.node.flow.move(State.STARTING, reason="iptv session starting")

    def _begin(self, session: SenderSession | PrimedSender | ReceiverSession | TabletReceiver
               ) -> None:  # fmt: skip
        """Start it. Whatever fails, nothing of it goes on: an error that was not its own (a
        full disk half way) left the channel joined, or the pacer and this PC "starting",
        with no session that a stop could come to (GAP-298)."""
        try:
            session.start()
        except Exception:
            if not isinstance(session, TabletReceiver) and session.flow.state in ACTIVE:
                with contextlib.suppress(Exception):  # the first error is the one to say
                    session.stop()
            self._node_settle()
            raise

    def _node_settle(self) -> None:
        """Node state follows the sessions: any running -> RUNNING, none -> IDLE."""
        sessions: list[SenderSession | PrimedSender | ReceiverSession] = [
            *self.senders.values(),
            *self.receivers.values(),
        ]
        running = any(s.flow.state in ACTIVE for s in sessions) or any(
            t.state in TABLET_ACTIVE for t in self.tablet_rx.values()
        )
        flow = self.node.flow
        if running and flow.state is State.STARTING:
            flow.move(State.RUNNING, reason="iptv session running")
        elif not running and flow.state in (State.STARTING, State.RUNNING):
            flow.move(State.STOPPING, reason="iptv sessions stopped")
            flow.move(State.IDLE, reason="iptv sessions stopped")


def _receiver_prime(value: Any, run_id: str | None) -> dict[str, Any] | None:
    """``prime`` of receiver/start (iptv 4.5): {"sender_ip", "flows": [{"f","p","q","r"}]}."""
    if value is None:
        return None
    flows = value.get("flows") if isinstance(value, dict) else None
    if not isinstance(flows, list) or not flows or not isinstance(value.get("sender_ip"), str):
        raise ZlError("DSC-012", "Request rejected", detail="params.prime needs sender_ip, flows")
    out = []
    for x in flows:
        if not isinstance(x, dict) or x.get("f") not in (0, 1):
            raise ZlError("DSC-012", "Request rejected", detail="params.prime.flows[].f is 0/1")
        out.append({k: _need(x, k, int) for k in ("f", "p", "q", "r")})
    return {"sender_ip": value["sender_ip"], "run_id": run_id or "no-run", "flows": out}


def _probe_prime(value: Any, run_id: str | None, ch: int) -> tuple[str, int, int, bytes] | None:
    """``prime`` of receiver/probe: {"sender_ip", "p", "q"} (analyzer flow only)."""
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("sender_ip"), str):
        raise ZlError("DSC-012", "Request rejected", detail="params.prime needs sender_ip")
    payload = prime_payload(run_id or "no-run", ch, 0)
    return value["sender_ip"], _need(value, "p", int), _need(value, "q", int), payload


def _tablet_prime(value: Any) -> dict[str, Any] | None:
    """``prime`` of tablet/start (iptv 4.5, 2026-11-26): {"sender_ip", "p", "q"}."""
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("sender_ip"), str):
        raise ZlError("DSC-012", "Request rejected", detail="params.prime needs sender_ip, p, q")
    return {"sender_ip": value["sender_ip"], "p": _need(value, "p", int),
            "q": _need(value, "q", int)}  # fmt: skip


def _prime_flow(value: Any, run_id: str | None) -> PrimeFlow | None:
    """``prime`` of sender/start (iptv 4.5): {"flow", "p", "q"}; None = multicast."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ZlError("DSC-012", "Request rejected", detail="params.prime must be an object")
    flow, p, q = _need(value, "flow", int), _need(value, "p", int), _need(value, "q", int)
    slot = value.get("slot", 0)
    if flow not in (0, 1) or not (1024 <= p <= 65535 and 1024 <= q <= 65535) or p == q:
        raise ZlError("DSC-012", "Request rejected", detail="params.prime flow 0/1, ports P != Q")
    if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot < 8:
        raise ZlError("DSC-012", "Request rejected", detail="params.prime.slot 0..7")
    return PrimeFlow(run_id or "no-run", flow, p, q, slot)


def _seconds(params: dict[str, Any], most: int, default: int) -> float:
    value = params.get("seconds", default)
    if not isinstance(value, int | float) or isinstance(value, bool) or not 0 < value <= most:
        raise ZlError("DSC-012", "Request rejected", detail=f"params.seconds must be 0..{most}")
    return float(value)


def create() -> IptvModule:
    return IptvModule()
