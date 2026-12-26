"""The Controller's way to the router's WAN side (docs/13-ai-loop.md 1, 07 3.2 B, 20 GAP-88).

The test NIC never takes the default route (13 1, NET-019), so a PC behind the
router's NAT (the sender at 10.0.0.1, B) is only reachable through a route "10.0.0.0/24
via the router's LAN address". This puts that route on the test NIC's NetworkManager
connection (kept across reboots) and applies it, taking the router address from the
NIC's DHCP lease. Linux + NetworkManager.

Windows needs no route: what this program sends to that side leaves from the test card's
own address (GAP-153, core/protocol/source_pick.py), and Windows then takes that card and
its router, whichever card carries the internet. One thing can be in the way: a route left
on that card for an earlier router (2026-11-26). Taking it away needs an administrator, so
the person presses [Add the route] (NET-023) and Windows asks once.

The program never asks by itself (GAP-319, 2026-12-26: it did after every restart of the
PC, inside the check that holds the command queue; Start and Update PCs then waited without
a word for as long as nobody answered), and nothing waits for the answer without an end.
Short OS calls with a time limit only.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, NamedTuple

from core.blocks.discovery import default_route_nics
from core.blocks.link_monitor import ipv4_of
from core.blocks.process_runner import NO_WINDOW
from core.blocks.wan_nets import NETS

WAN_B = "10.0.0.0/24"  # 07 3 table, B
NO_ROUTE_ENV = "ZEROLOSS_NO_ROUTE_CHANGES"  # automatic tests never touch the PC's network


def on_windows() -> bool:
    """A Windows Controller (its tests of the Linux way put an ``nmcli`` there)."""
    return sys.platform == "win32" and shutil.which("nmcli") is None


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True,
                              errors="replace", timeout=15, check=False,
                              creationflags=NO_WINDOW)  # fmt: skip
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return done.returncode, (done.stdout + done.stderr).strip()


def range_taken(target: str, run: Any = None, besides: tuple[str, ...] = ()) -> str | None:
    """2026-11-26 (a new router): the address of another device in ``target``'s range
    that answered for it, e.g. "10.0.0.2 reports: Destination host unreachable" for
    10.0.0.1 -- the router uses that range itself, on another side than the sender's
    cable. None when ``target`` answers, nobody does, or the answer came from outside its
    range. Read from ``ping`` in any language: every address it prints is looked at."""
    try:
        net = ipaddress.ip_network(f"{target}/24", strict=False)
    except ValueError:
        return None
    argv = (["ping", "-n", "2", "-w", "1500", target] if sys.platform == "win32"
            else ["ping", "-c", "2", "-W", "2", target])  # fmt: skip
    if run is None and on_windows():  # else it leaves by the card with the internet (GAP-319)
        cards = _cards(_win_read(target))
        if len(cards) == 1 and cards[0].get("ip"):  # several: nothing guessed
            argv[-1:-1] = ["-S", str(cards[0]["ip"])]
    _, out = (run or _run)(argv)
    for word in re.findall(r"\d{1,3}(?:\.\d{1,3}){3}", out):
        try:
            ip = ipaddress.ip_address(word)
        except ValueError:
            continue
        if ip in net and str(ip) not in (target, *besides) and not str(ip).endswith(".255"):
            return str(ip)  # ``besides``: the router's own WAN address (a gone sender)
    return None


def lab_nics(sys_root: Path = Path("/sys/class/net")) -> list[str]:
    """Wired NICs with an IPv4 address that do not carry the internet route."""
    internet = default_route_nics()
    out = []
    for d in sorted(sys_root.iterdir()) if sys_root.is_dir() else []:
        wired = (d / "device").exists() and not (d / "wireless").exists()
        if wired and d.name not in internet and ipv4_of(d.name):
            out.append(d.name)
    return out


def router_of(nic: str) -> str | None:
    """The router address from the NIC's DHCP lease (NetworkManager)."""
    rc, out = _run(["nmcli", "-g", "DHCP4.OPTION", "device", "show", nic])
    for part in out.replace("|", "\n").splitlines() if rc == 0 else []:
        key, _, value = part.partition("=")
        if key.strip() == "routers" and value.strip():
            return value.strip().split()[0]
    return None


def via(target: str) -> str | None:
    """The NIC the kernel would use for ``target`` now."""
    rc, out = _run(["ip", "route", "get", target])
    words = out.split()
    return words[words.index("dev") + 1] if rc == 0 and "dev" in words else None


def ensure_wan_route(subnet: str = WAN_B) -> str:
    """Make ``subnet`` go through the test NIC's router. Returns what was done (never
    raises: a missing route shows up as the device not answering, DSC-014), "" on Windows:
    nothing has to be done there (the top of this file)."""
    if os.environ.get(NO_ROUTE_ENV) == "1":
        return "route changes are off (tests)"
    if on_windows():
        return ""
    if shutil.which("nmcli") is None:
        return "no NetworkManager: route to the router WAN side not set"
    probe = str(next(ipaddress.ip_network(subnet).hosts()))
    nics = lab_nics()
    if not nics:
        return "no separate test network card"
    if via(probe) in nics:
        return f"{subnet} already through {via(probe)}"
    nic = nics[0]
    router = router_of(nic)
    if router is None:
        return f"{nic} has no router address (DHCP) for {subnet}"
    rc, con = _run(["nmcli", "-g", "GENERAL.CONNECTION", "device", "show", nic])
    if rc != 0 or not con.strip():
        return f"{nic} has no NetworkManager connection"
    rc, out = _run(["nmcli", "connection", "modify", con.strip(), "+ipv4.routes",
                    f"{subnet} {router}"])  # fmt: skip
    if rc == 0:
        rc, out = _run(["nmcli", "device", "reapply", nic])
    if rc != 0 or via(probe) != nic:
        return f"could not route {subnet} through {nic}: {out[-200:]}"
    return f"{subnet} now through {router} on {nic}"


class Way(NamedTuple):
    """This PC's own way to a range on the router WAN side."""

    fix: str | None = None  # what a person does about it; None: nothing is wrong, or not known
    blocked: str | None = None  # NET-023's text, when [Add the route] puts it right
    free: bool = False  # it leads to the test card's router


def way_there(subnet: str = WAN_B) -> Way:
    """Asked when a PC on that side does not answer (2026-10-22 user: "AI없이도 사용자가
    어떻게든 테스트가 되게"): is it this PC's way there, and what does a person do then."""
    probe = str(next(ipaddress.ip_network(subnet).hosts()))
    if on_windows():
        state, card = win_plan(_win_read(probe))
        # 2026-11-06 user ("버그네"): the router was off, this PC's cable had no address,
        # and the screen told to type a route to "<the router's LAN address>" — never a
        # command (2026-10-22: "버튼으로 하는게 좋아"), and no route helps without a router
        if state == "none":
            return Way("No router answers on this PC's test cable (no address from it). Check "
                       "that the router is on and has finished starting, and that this PC's "
                       "cable is in a LAN port; the check runs again by itself.")  # fmt: skip
        if state != "add" or card is None:
            return Way(free=state == "ok")
        return Way("Press Add the route in Action Required and answer Yes: Windows asks once.",
                   f"could not route {subnet}: {card['nic']} still sends it to an earlier router "
                   f"({card['way']}), not to {card['router']}")  # fmt: skip
    nics = lab_nics()
    if not nics or via(probe) in nics:
        return Way(free=bool(nics))
    router = router_of(nics[0]) or "<the router's LAN address>"
    return Way(
        f"This PC sends {subnet} out through {via(probe)}. Run: sudo ip route add "
        f"{subnet} via {router} dev {nics[0]} — then wait: the check runs again."
    )


# ---------------------------------------------------------------------- Windows

WIN_READ = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ip = $env:ZL_PROBE
$cards = @(Get-NetIPConfiguration | Where-Object {
    $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' -and
    $_.NetAdapter.PhysicalMediaType -eq '802.3' } | ForEach-Object {
  $own = [string]@($_.IPv4Address.IPAddress)[0]
  $way = @(Find-NetRoute -RemoteIPAddress $ip -LocalIPAddress $own -ErrorAction SilentlyContinue |
           Where-Object { $_.NextHop } | Select-Object -First 1)
  [pscustomobject]@{ nic = $_.InterfaceAlias; index = [int]$_.InterfaceIndex; ip = $own
                     router = [string]@($_.IPv4DefaultGateway.NextHop)[0]
                     way = if ($way) { [string]$way[0].NextHop } else { "" } } })
[pscustomobject]@{ cards = $cards } | ConvertTo-Json -Compress -Depth 3
"""
ASK_WAIT_S = 25.0  # the button says how it went before the screen stops waiting for it (30 s)
ADDED_WAIT_S = 10.0  # ``route add`` itself, after the Yes
_pressing = threading.Lock()
_question: Future[str] | None = None  # the question Windows shows now, or the last one


def _win_read(probe: str) -> dict[str, Any]:
    """The wired cards that have a router: ``way`` = the gateway of what leaves from the
    card's own address towards ``probe``. {} when Windows does not tell."""
    env = {**os.environ, "ZL_PROBE": probe}
    try:
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                               WIN_READ], capture_output=True, encoding="utf-8",
                              errors="replace", timeout=15,
                              check=False, env=env, creationflags=NO_WINDOW)  # fmt: skip
        got = json.loads(done.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _cards(seen: dict[str, Any]) -> list[dict[str, Any]]:
    cards = seen.get("cards") or []
    return [cards] if isinstance(cards, dict) else [c for c in cards if isinstance(c, dict)]


def win_plan(seen: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """("ok" | "add" | "none" | "unsure", the wired card) from what Windows shows. "ok":
    what leaves from the card's address goes through its router. "add": it goes to a gateway
    that is not the card's router (2026-11-26 review: "10.0.0.0/24 via 192.168.1.1" left from
    an earlier router). "none": no wired card has a router. "unsure": Windows does not tell,
    or several cards have an earlier router's route (which is the test card is not guessed)."""
    if "cards" not in seen:
        return "unsure", None
    cards = _cards(seen)
    for card in cards:
        if card.get("way") in ("", "0.0.0.0", None, card.get("router")):
            return "ok", card
    if len(cards) == 1:
        return "add", cards[0]
    return ("unsure" if cards else "none"), None


def add_route(subnet: str = WAN_B, wait_s: float = ASK_WAIT_S) -> str:
    """The person pressed [Add the route]. The Windows question is on a thread of its own:
    after ``wait_s`` without an answer this says so, and pressing again joins the question
    that is open instead of asking a second time."""
    global _question
    if not on_windows() or os.environ.get(NO_ROUTE_ENV) == "1":
        return ensure_wan_route(subnet)
    with _pressing:
        if _question is None or _question.done():
            _question = Future()
            threading.Thread(target=_ask, args=(subnet, _question), name="wan-route-question",
                             daemon=True).start()  # fmt: skip
        answer = _question
    try:
        return answer.result(wait_s)
    except TimeoutError:
        return (f"could not route {subnet} yet: the Windows question is still open "
                "(it may wait as a flashing shield in the taskbar)")  # fmt: skip


def _ask(subnet: str, answer: Future[str]) -> None:
    try:
        answer.set_result(_windows(subnet))
    except Exception as e:  # whoever pressed the button hears it
        answer.set_result(f"could not route {subnet}: {e!r}")


def elevated_args(subnet: str, card: dict[str, Any]) -> tuple[str, str]:
    """(program, arguments) for the one administrator call. 2026-11-26: a sender that
    moves to its next range (core/blocks/wan_nets) needs a route there too, so every
    range goes in the same call: Windows asks the person once, never again per move."""
    nets = [subnet, *(str(ipaddress.ip_interface(s).network) for s, _ in NETS)]
    adds = []
    for n in (ipaddress.ip_network(x) for x in dict.fromkeys(nets)):
        stale = card.get("way")  # an earlier router's gateway for this range: away first
        if stale and stale != card["router"]:
            adds.append(f"route delete {n.network_address} mask {n.netmask} {stale}")
        adds.append(f"route add {n.network_address} mask {n.netmask} {card['router']} "
                    f"if {card['index']}")  # fmt: skip
    return "cmd.exe", "/c " + " & ".join(adds)  # one that is there already just fails


def _elevated_route(subnet: str, card: dict[str, Any]) -> bool:
    """``route add`` as administrator: Windows asks, and this returns only when the person
    has answered; False = not started."""
    import ctypes  # Windows only

    program, args = elevated_args(subnet, card)
    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    return int(shell32.ShellExecuteW(None, "runas", program, args, None, 0)) > 32


def _windows(subnet: str) -> str:
    probe = str(next(ipaddress.ip_network(subnet).hosts()))
    state, card = win_plan(_win_read(probe))
    if state == "none":
        return f"could not route {subnet}: no wired card of this PC has a router"
    if card is None:
        return f"could not route {subnet}: Windows does not tell which card leads to the router"
    if state == "ok":
        return f"{subnet} already through {card['router']} on {card['nic']}"
    if not _elevated_route(subnet, card):
        return f"could not route {subnet} through {card['nic']}: Windows permission declined"
    end = time.monotonic() + ADDED_WAIT_S
    while time.monotonic() < end:
        if win_plan(_win_read(probe))[0] == "ok":
            return f"{subnet} now through {card['router']} on {card['nic']}"
        time.sleep(1)
    return f"could not route {subnet} through {card['nic']}: it still goes to {card['way']}"
