"""IPTV rule table for one 5-minute cell (docs/05-standards.md 5.3).

Fixed pass criteria (CLAUDE.md, never lowered): loss 0, sequence errors 0,
jitter <= 150 ms, at least 1,000 packets and 100 kbps.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.blocks.color_judge import Color
from modules.iptv.defaults import DEFAULTS

JITTER_LIMIT_MS = 150.0
MIN_PACKETS = 1000
MIN_BITRATE_BPS = 100_000
DEFAULT_JITTER_WARN_MS = float(DEFAULTS["S-23"])
PDV_WARN_MS = 40.0  # DVB TS 102 034 7.2.1.1: network jitter max 40 ms peak-to-peak
# A Wi-Fi receiver (2026-10-31): the radio's own aggregation and power save add delay
# variation on a healthy router -- 9 h with no loss on two tablets ranged 40-82 ms and
# coloured 104 of 108 boxes yellow. DVB's 40 ms is for the network; Wi-Fi is warned above this
PDV_WARN_WIFI_MS = 100.0


@dataclass(frozen=True)
class CellInput:
    has_data: bool
    full_cell: bool = True  # minimum 1,000 packets applies to full cells only (05 2.1)
    received: int = 0
    bitrate_avg_bps: float = 0.0
    lost: int = 0  # includes packets that arrived after the reorder window
    host_drops: int = 0  # receiver's own socket/NIC drops in the same cell
    scan_lost: int = 0  # lost in seconds the receiver itself scanned for Wi-Fi (R-25)
    down_s: int = 0  # seconds of the cell without data: the tablet app was down (TAB-003)
    card_s: int = 0  # seconds the stream came in by another card of the PC (RCV-025, GAP-321)
    card_reo: int = 0  # of reordered, those of the stream's move between the two cards
    jitter_max_ms: float = 0.0
    pdv_pp_ms: float | None = None  # transit delay range in the cell (RFC 5481 PDV)
    wireless: bool = False  # the receiver takes the stream over Wi-Fi (its own PDV limit)
    p1_errors: int = 0  # TR 101 290 priority 1, including missing PAT
    reordered: int = 0  # came out of order but in the window: lost none (red, GAP-271)
    # 05 5.3 "문제 구간으로 나누기": what happened inside trouble windows (Controller-made)
    sender_s: int = 0  # seconds of this cell inside a sender trouble window (purple)
    sender_lost: int = 0
    sender_p1: int = 0
    sender_reo: int = 0
    link_s: int = 0  # seconds inside a wired receiver link-down window (grey)
    link_lost: int = 0
    link_p1: int = 0
    link_reo: int = 0
    slow_s: int = 0  # seconds inside a sender-slow window (yellow)
    busy_s: int = 0  # seconds inside a PC-busy window, SYS-003 (yellow)
    screen_s: int = 0  # seconds the receiver PC's screen was locked, RCV-006 (yellow)
    mem_s: int = 0  # seconds a test PC was low on memory, SYS-001 (yellow)
    cap_s: int = 0  # seconds a capture program ran on a test PC, RCV-013 (yellow)
    jitter_outside_ms: float | None = None  # jitter max outside the windows (None: no split)
    playback_issue_with_clean_packets: bool = False
    not_playing_s: int = 0  # seconds without any picture (GAP-305)
    join_failures: int = 0  # channel changes whose first packet did not come in 5 s (NET-003)
    leave_not_processed: int = 0  # old group kept coming after the Leave (NET-005)
    warnings: tuple[str, ...] = ()  # e.g. "tablet lock released", "non-video traffic"


@dataclass(frozen=True)
class CellResult:
    color: Color
    reasons: tuple[str, ...]
    network_loss: int  # loss attributed to the network after subtracting host drops
    receiver_loss: int


def judge_cell(c: CellInput, jitter_warn_ms: float = DEFAULT_JITTER_WARN_MS) -> CellResult:
    if not c.has_data:
        return CellResult(Color.GREY, ("no data",), 0, 0)

    # Inside trouble windows first (sender -> purple, wired receiver link -> grey), then
    # the receiver's own drops explain what is left; the rest is the network's (red).
    in_windows = min(c.lost, c.sender_lost + c.link_lost)
    rest = c.lost - in_windows
    # R-25 (2026-10-24, user "빨간색은 오직 라우터 문제일때만"): a tablet scanning for
    # Wi-Fi leaves the channel by its own choice; what it lost then is its own
    scan_loss = min(rest, c.scan_lost)
    receiver_loss = scan_loss + min(rest - scan_loss, c.host_drops)
    network_loss = rest - receiver_loss
    p1 = max(0, c.p1_errors - c.sender_p1 - c.link_p1)
    jitter = c.jitter_max_ms if c.jitter_outside_ms is None else c.jitter_outside_ms
    explained = c.sender_s > 0 or c.link_s > 0 or c.down_s > 0  # a short cell's reason

    red = []
    if network_loss > 0:
        red.append(f"network loss {network_loss}")
    # 2026-12-13 user (GAP-271): "실제 통신사 수신기의 경우에는 reorder 안해서 ... glitch가
    # 발생", "빨간색이겠네, 실제 에러니까": a set-top box takes them as they come
    # GAP-303: those of a sender's or a receiving link's trouble window are not the router's,
    # nor (GAP-321) those of a stream that moved between two cards of the receiving PC
    reordered = c.reordered - min(c.reordered, c.sender_reo + c.link_reo + c.card_reo)
    if reordered > 0:
        red.append(f"packets out of order {reordered} (a set-top box shows a glitch)")
    if jitter > JITTER_LIMIT_MS:
        red.append(f"jitter {jitter:.1f} ms > {JITTER_LIMIT_MS:.0f} ms")
    short = (c.full_cell and c.received < MIN_PACKETS) or c.bitrate_avg_bps < MIN_BITRATE_BPS
    if short and not explained:
        red.append("no reception (below 1,000 packets or 100 kbps)")

    purple = []
    if scan_loss > 0:
        purple.append(f"lost {scan_loss} while the receiver scanned for Wi-Fi")
    if receiver_loss > scan_loss:
        purple.append(f"receiver-side drops {receiver_loss - scan_loss}")
    if c.card_reo > 0:
        purple.append(f"packets out of order {c.card_reo} as the stream moved to another "
                      f"network card of the receiving PC (for {c.card_s} s)")  # fmt: skip
    if c.sender_s > 0 and (c.sender_lost or c.sender_p1 or c.sender_reo or short
                           or c.jitter_max_ms > JITTER_LIMIT_MS):  # fmt: skip
        purple.append(f"sender trouble for {c.sender_s} s (lost {c.sender_lost}, "
                      f"P1 {c.sender_p1}{_reo(c.sender_reo)})")  # fmt: skip
    grey = []
    if c.join_failures:  # the router did not send the new channel, unless something else did
        what = f"channel join failed {c.join_failures}x (no packet within 5 s)"
        if c.sender_s > 0:
            purple.append(f"{what} during sender trouble")
        elif c.link_s > 0:
            grey.append(f"{what} while the receiver link was down")
        else:
            red.append(what)
    if c.down_s > 0:  # 05 5.3 grey "보고 누락": nothing was measured then, not even loss
        grey.append(f"no data for {c.down_s} s (the receiver's app was started again)")
    if c.link_s > 0 and (c.link_lost or c.link_p1 or c.link_reo or short):
        grey.append(f"receiver link down for {c.link_s} s (lost {c.link_lost}, "
                    f"P1 {c.link_p1}{_reo(c.link_reo)})")  # fmt: skip

    # Problems explained by the sender or by the receiver itself are not the router's fault.
    if red and purple and network_loss == 0 and _only_loss_or_reception(red):
        return CellResult(Color.PURPLE, tuple(purple), network_loss, receiver_loss)
    if red:
        return CellResult(Color.RED, tuple(red + purple + grey), network_loss, receiver_loss)
    if purple:
        return CellResult(Color.PURPLE, tuple(purple + grey), network_loss, receiver_loss)
    if grey:
        return CellResult(Color.GREY, tuple(grey), network_loss, receiver_loss)

    yellow = list(c.warnings)
    if c.leave_not_processed:
        yellow.append(f"Leave not processed by router {c.leave_not_processed}x")
    if c.slow_s > 0:
        yellow.append(f"sender slow for {c.slow_s} s")
    if c.busy_s > 0:
        yellow.append(f"PC busy for {c.busy_s} s")
    if c.screen_s > 0:
        yellow.append(f"screen locked for {c.screen_s} s")
    if c.mem_s > 0:
        yellow.append(f"PC low on memory for {c.mem_s} s")
    if c.cap_s > 0:
        yellow.append(f"capture tool running for {c.cap_s} s")
    if c.card_s > 0:
        yellow.append(f"the stream came in by another network card for {c.card_s} s")
    if c.host_drops > 0:
        yellow.append(f"receiver-side drops {c.host_drops} without loss")
    limit, basis = (PDV_WARN_WIFI_MS, "Wi-Fi") if c.wireless else (PDV_WARN_MS, "DVB")
    if c.playback_issue_with_clean_packets:  # 2026-10-10 user (GAP-152): PASS stays
        dark = f": not playing for {c.not_playing_s} s" if c.not_playing_s else ""
        # GAP-323: the player waited for packets that came late (05 4.6.2), or did not; a box
        # cannot tell, so it does not call it the receiver's own
        late = c.jitter_max_ms > jitter_warn_ms or (c.pdv_pp_ms or 0.0) > limit
        yellow.append(f"playback issue, and packets came late{dark}" if late
                      else f"playback issue with clean packets (receiver side){dark}")  # fmt: skip
    if p1 > 0:  # pass is jitter and loss only (2026-10-09 user, GAP-132): a warning
        yellow.insert(0, f"TR 101 290 P1 errors {p1} without packet loss")
    if c.jitter_max_ms > jitter_warn_ms:
        yellow.insert(0, f"jitter {c.jitter_max_ms:.1f} ms > {jitter_warn_ms:.0f} ms warning")
    if c.pdv_pp_ms is not None and c.pdv_pp_ms > limit:
        what = f"delay variation {c.pdv_pp_ms:.1f} ms > {limit:.0f} ms ({basis})"
        if c.sender_s > 0:  # the sender PC itself sent late then: not the router's
            # (2026-10-23: the pacer stalled 171 ms at 11:40:23, SND-025 was told, the cell
            # still said "delay variation 174.5 ms" yellow -- user: "공유기 문제가 아닌데
            # 공유기 문제로 돌리지 않게")
            return CellResult(Color.PURPLE, (f"{what} during sender trouble for "
                                             f"{c.sender_s} s",), 0, 0)  # fmt: skip
        yellow.append(what)
    if yellow:
        return CellResult(Color.YELLOW, tuple(yellow), 0, 0)
    return CellResult(Color.GREEN, (), 0, 0)


def _reo(n: int) -> str:
    return f", out of order {n}" if n else ""


def _only_loss_or_reception(red: list[str]) -> bool:
    return all(r.startswith(("network loss", "no reception")) for r in red)
