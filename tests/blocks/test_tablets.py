"""core/blocks/tablets.py with a fake adb and a fake tablet app (a local HTTP server)."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator, Sequence
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from core.blocks.adb import Adb
from core.blocks.tablets import (
    TabletError,
    Tablets,
    parse_battery,
    parse_ipv4,
    parse_version,
    ui_asks_input,
    ui_find,
)

BATTERY = """Current Battery Service state:
  AC powered: false
  USB powered: true
  Wireless powered: false
  status: 2
  level: 23
"""


@pytest.fixture
def app() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """A tablet app answering like the real one (02 envelope)."""
    seen: list[dict[str, Any]] = []

    class H(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._send(200, {"ok": True, "data": {"state": "IDLE"}})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            if not body["params"].get("group"):
                self._send(400, {"ok": False, "error": {"why": "params.group is required"}})
            else:
                self._send(200, {"ok": True, "data": {"receiving": True}})

        def log_message(self, *a: Any) -> None:
            pass

    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1], seen
    s.shutdown()


class FakeAdb:
    def __init__(self, port: int, devices: str) -> None:
        self.port, self.devices = port, devices
        self.calls: list[str] = []
        self.forwards = 0

    def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
        cmd = " ".join(argv[1:])
        self.calls.append(cmd)
        if cmd == "devices -l":
            return 0, self.devices
        if "forward tcp:0" in cmd:
            self.forwards += 1
            return 0, f"{self.port}\n"
        if cmd.endswith("dumpsys battery"):
            return 0, BATTERY
        if cmd.endswith("getprop ro.product.model"):
            return 0, "SM-X930"
        if cmd.endswith("addr show wlan0"):
            return (
                0,
                "3: wlan0: <UP>\n    inet 192.168.45.77/24 brd 192.168.45.255 scope global wlan0\n",
            )
        if cmd.endswith("dumpsys package com.zeroloss.receiver"):
            return (
                0,
                "Packages:\n  Package [com.zeroloss.receiver]\n    versionName=20261023.1333\n",
            )
        return 0, ""


def test_battery_wifi_and_version_are_read() -> None:
    assert parse_battery(BATTERY) == {"level": 23, "charging": True, "powered_by": ["USB"]}
    assert parse_ipv4("    inet 10.1.2.3/24 brd") == "10.1.2.3"
    assert parse_ipv4("") is None
    assert parse_version("    versionName=20261023.1333\n") == "20261023.1333"


def test_list_shows_each_tablet_and_what_to_do(app: tuple[int, list[Any]], tmp_path: Path) -> None:
    port, _ = app
    fake = FakeAdb(
        port, "List of devices attached\nA1 device usb:2-1 model:SM_X930\nB2 unauthorized usb:2-2\n"
    )
    rows = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk").list()["tablets"]
    assert rows[0]["serial"] == "A1" and rows[0]["wifi_ip"] == "192.168.45.77"
    assert rows[0]["battery"]["level"] == 23 and rows[0]["app"]["version"] == "20261023.1333"
    assert rows[0]["model"] == "SM-X930"  # the maker's name, not adb's "SM_X930"
    assert rows[0]["api"] == {"state": "IDLE"}
    assert rows[1]["state"] == "unauthorized" and "Allow USB debugging" in rows[1]["why"]


def test_one_forward_per_tablet_kept(app: tuple[int, list[Any]], tmp_path: Path) -> None:
    port, seen = app
    fake = FakeAdb(port, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    t.call("A1", "POST", "/v1/receiver/start", {"group": "239.1.1.1", "ch": 1})
    t.call("A1", "GET", "/v1/status")
    assert fake.forwards == 1 and seen[0]["params"]["ch"] == 1


def test_the_apps_own_words_come_back(app: tuple[int, list[Any]], tmp_path: Path) -> None:
    port, _ = app
    t = Tablets(Adb(lambda: "adb", FakeAdb(port, "")), tmp_path / "x.apk")
    with pytest.raises(TabletError, match="group is required"):
        t.call("A1", "POST", "/v1/receiver/start", {})


def test_a_broken_forward_is_made_again_once(tmp_path: Path) -> None:
    fake = FakeAdb(1, "")  # nothing listens on port 1
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    with pytest.raises(TabletError, match="not answering"):
        t.call("A1", "GET", "/v1/status")
    assert fake.forwards == 2
    assert any("forward --remove tcp:1" in c for c in fake.calls)


def test_install_without_the_app_file_says_update_pcs(tmp_path: Path) -> None:
    t = Tablets(Adb(lambda: "adb", FakeAdb(1, "")), tmp_path / "missing.apk")
    with pytest.raises(TabletError) as e:
        t.install_app("A1")
    assert "Update PCs" in e.value.fix


SCAN = """  BSSID  Frequency  RSSI  Age(sec)  SSID  Flags
  0a:00:5e:10:00:2d  5745  -38  2.513  ZL_WIFI_IPTV_TEST 1  [WPA2-PSK-CCMP][RSN-PSK-CCMP][ESS]
  0a:00:5e:10:00:2e  2437  -41  2.620  ZL_TEST_2.4G  [ESS]
  02:00:5e:10:00:2d  5745  -52  2.511  ZL_WIFI_IPTV_TEST 1  [WPA2-PSK-CCMP][ESS]
  02:00:5e:21:00:50  5180  -70  3.100  NbHome 5G  [RSN-SAE-CCMP][ESS]
"""


def test_scan_and_status_are_read() -> None:
    from core.blocks.tablets import parse_scan, parse_ssid

    nets = {n["ssid"]: n for n in parse_scan(SCAN)}
    assert nets["ZL_WIFI_IPTV_TEST 1"] == {"ssid": "ZL_WIFI_IPTV_TEST 1", "security": "WPA2",
                                           "band": "5GHz", "rssi_dbm": -38}  # fmt: skip
    assert nets["ZL_TEST_2.4G"]["security"] == "Open" and nets["ZL_TEST_2.4G"]["band"] == "2.4GHz"
    assert nets["NbHome 5G"]["security"] == "WPA3"
    assert parse_ssid('Wifi is connected to "ZL_TEST_5G"\nsomething') == "ZL_TEST_5G"
    assert parse_ssid("Wifi is not connected") is None


def test_join_asks_adb_and_waits_for_the_address(tmp_path: Path) -> None:
    state = {"on": "Wifi is not connected"}

    class JoinAdb(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if "connect-network" in cmd:
                self.calls.append(cmd)
                state["on"] = 'Wifi is connected to "Lab 5G"'
                return 0, ""
            if cmd.endswith("cmd wifi status"):
                return 0, state["on"]
            return super().__call__(argv, timeout)

    fake = JoinAdb(1, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    got = t.join_wifi("A1", "Lab 5G", "WPA2", "secret12")
    assert got == {"joined": True, "ssid": "Lab 5G", "ip": "192.168.45.77"}
    assert "-s A1 shell cmd wifi connect-network Lab 5G wpa2 secret12 -r none" in fake.calls
    assert t.join_wifi("A1", "Lab 5G", "WPA2", "secret12")["joined"] is False  # on it already


def test_a_tablet_on_its_network_with_a_random_mac_joins_again_with_its_own(
    tmp_path: Path,
) -> None:
    """TAB-020 (2026-11-05 user: "앱이 알아서 tablet MAC으로 바꿔라"): joined by hand, the
    tablet used a random MAC and a router that serves registered MACs gave it nothing."""
    state = {"mac": "56:a4:12:00:00:01"}  # made-up: random (locally administered)

    class MacAdb(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if "connect-network" in cmd:
                self.calls.append(cmd)
                state["mac"] = "8c:00:00:00:00:02"  # its own
                return 0, ""
            if cmd.endswith("cmd wifi status"):
                return 0, 'Wifi is connected to "Lab 5G"'
            if cmd.endswith("dumpsys wifi"):
                return 0, "wifi_sta_factory_mac_address=8C:00:00:00:00:02"
            if cmd.endswith("/sys/class/net/wlan0/address"):
                return 0, state["mac"]
            return super().__call__(argv, timeout)

    fake = MacAdb(1, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    assert t.random_mac("A1")
    got = t.join_wifi("A1", "Lab 5G", "Open")
    assert got["joined"]
    assert "-s A1 shell cmd wifi connect-network Lab 5G open -r none" in fake.calls
    assert not t.random_mac("A1") and t.join_wifi("A1", "Lab 5G", "Open")["joined"] is False


def test_the_app_of_this_build_is_installed_only_when_it_differs(tmp_path: Path) -> None:
    apk = tmp_path / "zeroloss-receiver.apk"
    apk.write_bytes(b"apk")
    (tmp_path / "build.txt").write_text("20261023.1333", encoding="ascii")
    fake = FakeAdb(1, "")
    t = Tablets(Adb(lambda: "adb", fake), apk)
    assert t.ensure_app("A1") == {"installed": False, "version": "20261023.1333"}
    (tmp_path / "build.txt").write_text("20261024.0900", encoding="ascii")
    got = t.ensure_app("A1")
    assert got["installed"] and got["was"] == "20261023.1333"
    assert any(c.startswith("-s A1 install -r -g") for c in fake.calls)


# real output, 2026-10-23: SM-X930 (Android 16) and SM-X926B (Android 15)
REAL_SCAN = (
    "      BSSID              Frequency      RSSI           Age(sec)     SSID      Flags\n"
    "    02:00:5e:30:00:7c       2417        -65            >1000.0    NbHome    "
    "[WPA2-PSK-CCMP-128][RSN-PSK-CCMP-128][ESS][WPS]\n"
    "    02:00:5e:31:00:7c       5745        -79            >1000.0    NbHome 5G    "
    "[WPA2-PSK-CCMP-128][RSN-PSK-CCMP-128][ESS][WPS]\n"
    "    02:00:5e:40:00:43       2412        -63            407.473    NB_0000_2.4G    "
    "[WPA2-PSK-CCMP-128][RSN-PSK-CCMP-128][ESS][WPS][MFPC]\n"
    "    02:00:5e:10:00:2d       5745        -32            >1000.0    ZL_WIFI_IPTV_TEST    [ESS]\n"
)
REAL_STATUS_15 = (
    "Wifi is enabled\nWifi scanning is only available when wifi is enabled\n"
    "==== ClientModeManager instance: ConcreteClientModeManager{id=8031146833 iface=wlan0 "
    'role=ROLE_CLIENT_PRIMARY} ====\nWifi is connected to "HOMEWIFI_000000_2.4G"\n'
)


def test_the_real_tablet_outputs_are_read() -> None:
    from core.blocks.tablets import parse_scan, parse_ssid

    nets = {n["ssid"]: n for n in parse_scan(REAL_SCAN)}
    assert set(nets) == {"NbHome", "NbHome 5G", "NB_0000_2.4G", "ZL_WIFI_IPTV_TEST"}
    assert nets["ZL_WIFI_IPTV_TEST"]["security"] == "Open" and nets["NbHome 5G"]["band"] == "5GHz"
    assert nets["NB_0000_2.4G"]["security"] == "WPA2"
    assert parse_ssid(REAL_STATUS_15) == "HOMEWIFI_000000_2.4G"


def test_timer_scans_are_paused_kept_and_put_back(tmp_path: Path) -> None:
    """TAB-018 (2026-10-24): Samsung's Context Engine scanned every 1800 s; paused for
    the test, recorded on the PC (a crash still puts it back), enabled again after."""

    class ScanAdb(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if "pm list packages -e" in cmd:
                return 0, "package:com.samsung.android.mcfds\n"
            if " pm " in f" {cmd} ":
                self.calls.append(cmd)
                ok = "Package com.samsung.android.mcfds new state: disabled-user"
                return 0, ok if "disable-user" in cmd else ""
            return super().__call__(argv, timeout)

    fake = ScanAdb(1, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    assert t.pause_timer_scans("A1") == ["com.samsung.android.mcfds"]
    assert "-s A1 shell pm disable-user --user 0 com.samsung.android.mcfds" in fake.calls
    assert (tmp_path / "scans-paused.json").is_file()  # what to put back, kept on disk
    again = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")  # after a restart
    assert [r["ok"] for r in again.resume_timer_scans()] == [True]
    assert "-s A1 shell pm enable com.samsung.android.mcfds" in fake.calls
    assert not (tmp_path / "scans-paused.json").exists()


def _full_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.write_text

    def full(self: Path, text: str, *a: Any, **k: Any) -> int:
        real(self, "", *a, **k)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", full)


def test_nothing_is_changed_on_a_tablet_without_a_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GAP-298: a full disk emptied the note of what to put back and said nothing: the
    tablet kept its scans off and its network held for good."""
    changed: list[str] = []

    class A(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if "pm list packages -e" in cmd:
                return 0, "package:com.samsung.android.mcfds\n"
            if "disable-user" in cmd or "set-" in cmd:
                changed.append(cmd)
                return 0, "new state: disabled-user"
            if "get-ipreach" in cmd:
                return 0, "IPREACH_DISCONNECT state is true"
            return super().__call__(argv, timeout)

    t = Tablets(Adb(lambda: "adb", A(1, "")), tmp_path / "x.apk")
    t.pause_timer_scans("A1")
    before = len(changed)
    _full_disk(monkeypatch)
    with pytest.raises(TabletError, match="No space"):
        t.pause_timer_scans("B2")
    with pytest.raises(TabletError, match="No space"):
        t.hold_wifi("B2", "TV")
    assert len(changed) == before
    assert [r["ok"] for r in t.resume_timer_scans()] == [True]  # A1's note is still there


def test_two_tablets_never_lose_each_others_note(tmp_path: Path) -> None:
    t = Tablets(Adb(lambda: "adb", FakeAdb(1, "")), tmp_path / "x.apk")
    jobs = [threading.Thread(target=t._note, args=("n.json", f"T{i}", [str(i)]))
            for i in range(12)]  # fmt: skip
    for j in jobs:
        j.start()
    for j in jobs:
        j.join(10)
    assert t._noted("n.json") == {f"T{i}": [str(i)] for i in range(12)}


def test_a_tablet_that_did_not_hear_the_stop_is_told_again(tmp_path: Path) -> None:
    """GAP-300: its answer was lost: it received on for good, and the router sent it the
    channel in later tests it had no part in."""
    told: list[tuple[str, str]] = []
    away = {"A1"}

    class T(Tablets):
        def call(
            self, serial: str, method: str, path: str, params: dict[str, Any] | None = None
        ) -> Any:
            if serial in away and path.endswith("/stop"):
                raise TabletError("tablet app", "timed out")
            told.append((serial, path.rsplit("/", 1)[-1]))
            return {}

        def app_running(self, serial: str) -> bool:
            return serial != "C3"  # its app is gone: it receives nothing

    def tablets() -> Tablets:
        return T(Adb(lambda: "adb", FakeAdb(1, "")), tmp_path / "x.apk")

    t = tablets()
    for sn in ("A1", "B2", "C3"):
        t.start_receiving(sn, {"group": "239.1.1.1"})
    t.stop_receiving("B2")  # heard: not told again
    with pytest.raises(TabletError):
        t.stop_receiving("A1")
    t = tablets()  # Reset All, or a restart of this program
    assert [(r["what"], r["ok"]) for r in t.stop_left_receiving()] == [
        ("A1 receiving", False), ("C3 receiving", True)]  # fmt: skip
    away.clear()
    told.clear()
    assert [r["ok"] for r in t.stop_left_receiving()] == [True] and told == [("A1", "stop")]
    assert t.stop_left_receiving() == []


def test_an_answer_of_the_app_that_is_cut_off_is_no_answer(tmp_path: Path) -> None:
    """GAP-299: http.client's own error ended that tablet's measuring."""
    import socket

    with socket.create_server(("127.0.0.1", 0)) as srv:

        def serve() -> None:
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                with c:
                    c.recv(4096)
                    c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\n{")

        threading.Thread(target=serve, daemon=True).start()
        t = Tablets(Adb(lambda: "adb", FakeAdb(srv.getsockname()[1], "")), tmp_path / "x.apk")
        with pytest.raises(TabletError):
            t.call("A1", "GET", "/v1/records?after=0")


def test_a_refused_pause_is_not_recorded_as_paused(tmp_path: Path) -> None:
    class Refuse(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if "pm list packages -e" in cmd:
                return 0, "package:com.samsung.android.mcfds"
            if "disable-user" in cmd:
                return 0, "Error: java.lang.SecurityException: Cannot disable a protected package"
            return super().__call__(argv, timeout)

    t = Tablets(Adb(lambda: "adb", Refuse(1, "")), tmp_path / "x.apk")
    with pytest.raises(TabletError, match="protected"):
        t.pause_timer_scans("A1")
    assert not (tmp_path / "scans-paused.json").exists()  # nothing to put back


def test_a_forward_left_by_an_earlier_run_is_used_and_extras_removed(tmp_path: Path) -> None:
    class Left(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if cmd == "forward --list":
                rows = ["A1 tcp:41000 tcp:10995", "A1 tcp:41001 tcp:10995"]
                return 0, "\n".join([*rows, "B2 tcp:41002 tcp:10995"])
            return super().__call__(argv, timeout)

    fake = Left(1, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    assert t._forward("A1", fresh=False) == 41000
    assert fake.forwards == 0  # no new one
    assert "-s A1 forward --remove tcp:41001" in fake.calls
    assert not any("tcp:41002" in c for c in fake.calls)  # another tablet's stays


NET = """Udp: InDatagrams NoPorts InErrors OutDatagrams RcvbufErrors SndbufErrors InCsumErrors IgnoredMulti MemErrors
Udp: 1000 0 7 20 6 0 0 40 0
  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode ref pointer drops
  12: 00000000:138C 00000000:0000 07 00000000:00000000 00:00000000 00000000 10123        0 111 2 0000000000000000 3
  13: 00000000:138C 00000000:0000 07 00000000:00000000 00:00000000 00000000 10999        0 112 2 0000000000000000 50
  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode ref pointer drops
  40: 00000000000000000000000000000000:138C 00000000000000000000000000000000:0000 07 00000000:00000000 00:00000000 00000000 10123        0 113 2 0000000000000000 2
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
  wlan0: 172000 126000    1    4    0     0          0         0   5000    300    0    0    0     0       0          0
    lo: 10 1 0 0 0 0 0 0 10 1 0 0 0 0 0 0
"""  # noqa: E501 (the files as the tablets print them)


def test_receive_counters_are_the_apps_own_sockets_and_the_wifi_card() -> None:
    """R-25: made-up output in the shape the tablets give (/proc/net/*)."""
    from core.blocks.tablets import parse_net_counters, parse_uids

    assert parse_uids("package:com.zeroloss.receiver uid:10123,2310123") == {10123, 2310123}
    got = parse_net_counters(NET, 5004, {10123})
    assert got == {"ue": 7, "ub": 6, "hd": 5, "ne": 1, "nd": 4}  # 3 + 2: v4 and v6 sockets
    assert "hd" not in parse_net_counters(NET, 5004, set())  # no uid: no socket counted


def test_wifi_standard_and_a_width_only_when_the_rate_says_it() -> None:
    """2026-10-24: made-up status in the shape the tablets print (cmd wifi status)."""
    from core.blocks.tablets import parse_wifi_status, width_from_rate

    out = ('WifiInfo: SSID: "ZL_TEST", BSSID: 02:00:5e:00:00:01, Wi-Fi standard: 11ax, '
           "RSSI: -32, Link speed: 1201Mbps, Tx Link speed: 1201Mbps, Rx Link speed: 1201Mbps, "
           "Frequency: 5745MHz, Net ID: 8")  # fmt: skip
    assert parse_wifi_status(out) == {"std": "11ax", "freq": 5745, "rx_mbps": 1201, "ssid": None,
                                      "bssid": "02:00:5e:00:00:01"}  # fmt: skip
    hidden = out.replace("02:00:5e:00:00:01", "02:00:00:00:00:00")  # Android's "not told"
    assert "bssid" not in parse_wifi_status(hidden)
    on = 'Wifi is connected to "ZL_TEST" ' + out
    assert parse_wifi_status(on)["ssid"] == "ZL_TEST"  # TAB-019 watches it
    assert width_from_rate("11ax", 1201) == 80  # HE 2x2 MCS 11
    assert width_from_rate("11ax", 2402) == 160
    assert width_from_rate("11ax", 287) is None  # 2x20 or 1x40: not known
    assert width_from_rate("11ax", 864) is None  # below a top rate: not known
    assert width_from_rate("11ac", 867) == 80
    # 11be at MCS 13 (R20261205-165529: 1441 and 720 Mbps had no width)
    assert width_from_rate("11be", 1441) == 80  # EHT 2x2
    assert width_from_rate("11be", 720) == 80  # EHT 1x1
    assert width_from_rate("11be", 1201) == 80  # at the 11ax top rate
    assert width_from_rate("11be", 344) is None  # 2x20 or 1x40
    assert width_from_rate("11ax", 1441) is None  # no 4096-QAM before 11be
    assert width_from_rate(None, 1201) is None


def test_back_forgets_each_added_network_once_and_a_tablet_on_none_stays_on_none() -> None:
    """receiverPC 2026-10-29 (Android 17): a saved network is two rows with one id, the
    second ending in a carriage return; a tablet that was on no Wi-Fi is back once ours
    are forgotten."""
    from core.blocks.tablets import Tablets

    rows = ("Network Id      SSID                         Security type\n"
            "0            ZL_OWN                          open\n"
            "0            ZL_OWN                          owe\r\n"
            "1            ZL_OPEN_5G                      open\n"
            "1            ZL_OPEN_5G                      owe\r\n")  # fmt: skip
    calls: list[list[str]] = []

    class Adb:
        def shell(self, serial: str, args: list[str], timeout: float = 10.0) -> str:
            calls.append(args)
            return rows if args[-1] == "list-networks" else "Wifi is not connected"

    tabs = Tablets(Adb(), Path("x.apk"))  # type: ignore[arg-type]
    assert tabs.back_wifi("T1", None, ["ZL_OPEN_5G"]) == {"back": True, "ssid": None, "ip": None}
    assert [c for c in calls if "forget-network" in c] == [["cmd", "wifi", "forget-network", "1"]]


def test_the_wifi_is_held_recorded_first_and_put_back_after_a_restart(tmp_path: Path) -> None:
    """TAB-019 (2026-10-31): Android's ipreach disconnect and its network selection while
    associated are off for the test, recorded on the PC before they change, and put back
    by the next run of this service too. Android 17 says the state as true / false."""

    class Reach(FakeAdb):
        state = "true"
        override = "0"

        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if "ipreach" in cmd or "network-selection" in cmd:
                self.calls.append(cmd)
                if "get-ipreach" in cmd:
                    return 0, f"IPREACH_DISCONNECT state is {self.state}"
                if "set-ipreach" in cmd:
                    self.state = {"enabled": "true", "disabled": "false"}[cmd.rsplit(" ", 1)[-1]]
                else:
                    self.override = cmd.rsplit(" ", 1)[-1]
                return 0, ""
            return super().__call__(argv, timeout)

    fake = Reach(1, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    said = t.hold_wifi("A1", "TV")
    assert said == ["ipreach disconnect off", "no switching to another saved network"]
    assert fake.state == "false" and fake.override == "2"
    assert "-s A1 shell cmd wifi set-network-selection-config enabled enabled -a 2" in fake.calls
    assert (tmp_path / "wifi-held.json").is_file()
    again = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")  # after a restart
    assert [r["ok"] for r in again.release_wifi()] == [True, True]
    assert fake.state == "true" and fake.override == "0"
    assert not (tmp_path / "wifi-held.json").exists()
    fake.state = "false"  # the person had it off: left so, only the selection held
    assert t.hold_wifi("A1", "TV") == ["no switching to another saved network"]
    assert [r["what"] for r in t.release_wifi("A1")] == ["A1 network selection"]
    assert fake.state == "false"


def test_how_a_network_is_saved() -> None:
    """Made-up names in the shape Android 17 lists them (an open one twice: open, owe)."""
    from core.blocks.tablets import parse_saved_security

    rows = [
        ("Network Id", "SSID", "Security type"),
        ("0", "HomeNet", "wpa2-psk"),
        ("0", "HomeNet", "wpa3-sae"),
        ("7", "ZL_TV", "open"),
        ("7", "ZL_TV", "owe"),
    ]
    # the second row of a network ends in a carriage return (receiverPC, Android 17)
    out = "".join(
        f"{a:<8}{b:<29}{c}" + (chr(13) if c in ("wpa3-sae", "owe") else "") + chr(10)
        for a, b, c in rows
    )
    assert parse_saved_security(out, "ZL_TV") == "Open"
    assert parse_saved_security(out, "HomeNet") == "WPA2"
    assert parse_saved_security(out, "Other") is None


def test_the_app_comes_off_a_tablet_and_only_the_app(tmp_path: Path) -> None:
    """06 7 (2026-10-31, the remove buttons)."""

    class Off(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if " uninstall " in f" {cmd} ":
                self.calls.append(cmd)
                return 0, "Success\n"
            return super().__call__(argv, timeout)

    fake = Off(1, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    assert t.uninstall_app("A1") == {"removed": True}
    assert [c for c in fake.calls if "uninstall" in c] == ["-s A1 uninstall com.zeroloss.receiver"]


@pytest.mark.skipif(sys.platform == "win32", reason="sysfs names have colons")
def test_a_tablet_on_usb_that_adb_does_not_list_is_counted(tmp_path: Path) -> None:
    """receiverPC 2026-10-31: on USB through a flaky dock, missing from adb, and the screen
    said nothing. Made-up sysfs: two devices offer an adb interface, adb lists one."""
    from core.blocks.tablets import usb_adb_devices

    def iface(name: str, cls: str, sub: str, proto: str) -> None:
        d = tmp_path / name
        d.mkdir()
        for f, v in (("bInterfaceClass", cls), ("bInterfaceSubClass", sub),
                     ("bInterfaceProtocol", proto)):  # fmt: skip
            (d / f).write_text(v + "\n")

    iface("1-1:1.0", "06", "01", "01")  # its MTP side
    iface("1-1:1.1", "ff", "42", "01")  # adb
    iface("1-2:1.1", "ff", "42", "01")  # adb, a second tablet
    iface("1-3:1.0", "08", "06", "50")  # a USB stick
    assert usb_adb_devices(tmp_path) == 2
    assert usb_adb_devices(tmp_path / "none") == 0


def test_a_log_slice_is_taken_by_the_tablets_own_clock(tmp_path: Path) -> None:
    """GAP-222: the evidence keeps the tablet's Wi-Fi and power lines of the last 5 min,
    from the tablet's clock (tablet-1 is 130 days off), matched on the tablet."""

    class Clocked(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            if cmd.endswith("date '+%Y-%m-%d %H:%M:%S'"):
                self.calls.append(cmd)
                return 0, "2026-07-28 22:04:13\n"
            if " logcat " in cmd:
                self.calls.append(cmd)
                return 0, "07-28 22:03:59.100 1 2 D WifiClientModeImpl[14768:wlan0]: rx\n"
            return super().__call__(argv, timeout)

    fake = Clocked(0, "")
    out = tmp_path / "R1_ev_e000123_ch1.txt"
    Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk").log_slice("A1", out)
    cmd = fake.calls[-1]
    assert "-T '07-28 21:59:13.000'" in cmd and "-e 'L2ConnectedState screen=|" in cmd
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# tablet clock 2026-07-28 22:04:13") and "WifiClientModeImpl" in text


WIFI_LIST = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
<node index="0" text="" class="android.widget.FrameLayout" bounds="[0,0][1600,2560]">
<node index="1" text="Wi-Fi" class="android.widget.TextView" bounds="[40,100][400,180]" />
<node index="2" text="Lab 5G" class="android.widget.TextView" bounds="[200,700][900,760]" />
<node index="3" text="Sign-in is required." class="android.widget.TextView"
 bounds="[200,760][900,800]" /></node></hierarchy>"""
ASKS = WIFI_LIST.replace(
    'class="android.widget.TextView" bounds="[40,100]',
    'class="android.widget.EditText" bounds="[40,100]',
)


def test_a_saved_network_android_turned_off_is_tapped_in_settings(tmp_path: Path) -> None:
    """GAP-242 (2026-12-11 user "다 해"): Android had marked the saved test network
    "permanently disabled" (no internet), so tablet-1 stayed on no Wi-Fi; one tap on its
    row in Settings joined it with the password the tablet keeps. Nothing is typed."""
    assert ui_find(WIFI_LIST, "Lab 5G") == (550, 730) and ui_find(WIFI_LIST, "Lab") is None
    assert not ui_asks_input(WIFI_LIST) and ui_asks_input(ASKS)
    state = {"on": "Wifi is not connected", "screen": WIFI_LIST, "after_tap": "join"}

    class TapAdb(FakeAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            cmd = " ".join(argv[1:])
            self.calls.append(cmd)
            if cmd.endswith("list-networks"):
                return 0, "Network Id  SSID  Security type\n1  Lab 5G  wpa2-psk\n"
            if cmd.endswith("cat /sdcard/zl-ui.xml"):
                return 0, state["screen"]
            if " input tap " in cmd:
                if state["after_tap"] == "join":
                    state["on"] = 'Wifi is connected to "Lab 5G"'
                else:
                    state["screen"] = ASKS  # Android wants the password
                return 0, ""
            if cmd.endswith("cmd wifi status"):
                return 0, state["on"]
            return super().__call__(argv, timeout)

    fake = TapAdb(1, "")
    t = Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk")
    got = t.tap_saved("A1", "Lab 5G", wait_s=2.0, settle_s=0)
    assert got == {"joined": True, "ssid": "Lab 5G", "ip": "192.168.45.77"}
    assert "-s A1 shell input tap 550 730" in fake.calls
    assert fake.calls[-1] == "-s A1 shell input keyevent KEYCODE_HOME"  # back home
    assert t.tap_saved("A1", "Other", settle_s=0) == {
        "joined": False, "why": "'Other' is not saved on the tablet"}  # fmt: skip
    state.update(on="Wifi is not connected", screen=WIFI_LIST, after_tap="ask")
    fake.calls.clear()
    got = t.tap_saved("A1", "Lab 5G", wait_s=2.0, settle_s=0)
    assert got["joined"] is False and "nothing was typed" in got["why"]
    assert "-s A1 shell input keyevent KEYCODE_BACK" in fake.calls
    assert not [c for c in fake.calls if " input text " in c]
    # the network a test held is remembered for the next start (TAB-019 hold)
    assert t.last_wifi("A1") is None
    t.hold_wifi("A1", "Lab 5G")
    assert Tablets(Adb(lambda: "adb", fake), tmp_path / "x.apk").last_wifi("A1") == "Lab 5G"

    # 2026-12-11 review: adb failing on the saved list raised TabletError out of the
    # tap and ended the tablet's start; it is a reason like any other
    class Offline(TapAdb):
        def __call__(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
            if " ".join(argv[1:]).endswith("list-networks"):
                return 1, "error: device offline"
            return super().__call__(argv, timeout)

    got = Tablets(Adb(lambda: "adb", Offline(1, "")), tmp_path / "x.apk").tap_saved(
        "A1", "Lab 5G", settle_s=0)  # fmt: skip
    assert got["joined"] is False and got["why"]
