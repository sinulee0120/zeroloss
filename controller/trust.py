"""F25: can this measurement be trusted? One line above the verdict (docs/03-features.md
F25, 02 10 ``measurement_trust``). The verdict rules (05 5.3-5.4) are never touched.

2026-11-28 (user "계속해", after "안만든거 다 만들어"; it was ``None`` "P3"): a red result
that came from the tool or a receiver sends the search to the router. Every check reads
what the run already collected (its problems with codes, the 5-minute summaries, the
cells' colors): nothing new is measured. A problem only noted (level info, e.g. a link of
a card that is not in the test) does not count.

- ``bad`` (✖ "Not trustworthy"): a receiver's own drops, a busy CPU, unsteady sending, a
  player not playing, a test link (cable) that dropped.
- ``warn`` (⚠ "Check N items"): a receiver's Wi-Fi that dropped, Wi-Fi channel or access
  point changes (they can be the router's own doing, 05 5.3), a stream that came in by
  another network card of the PC than the one under test (GAP-321), receive times from the user
  clock, a reduced evidence capture, a test PC low on memory or with a capture program of
  its own running (GAP-318), grey (no data) cells.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from controller.words import hms

WIFI_DROP = "ZL-NET-015 Wi-Fi"  # NET-015 of a Wi-Fi card or tablet (a row's ``wifi``, 02 2-2)
# (id, level when it fails, codes, text when it fails, text when it passes)
CODE_CHECKS: tuple[tuple[str, str, tuple[str, ...], str, str], ...] = (
    ("cpu", "bad", ("ZL-RCV-016", "ZL-SYS-003"), "A PC's CPU was busy", "No PC was too busy"),
    ("sending", "bad", ("ZL-SND-005", "ZL-SND-019"), "Sending stopped or missed its rate",
     "Sending held its rate"),
    # 2026-11-28 (R20261127-222944): one slow second, cleared at once, made a 3-hour run
    # "not trustworthy"; a moment behind is a check, its loss is already purple
    ("sending_moment", "warn", ("ZL-SND-016", "ZL-SND-017", "ZL-SND-025"),
     "Sending fell behind for a moment", "Sending never fell behind"),
    ("player", "bad", ("ZL-RCV-019", "ZL-RCV-020", "ZL-TAB-015", "ZL-TAB-016"),
     "Player not playing", "The players played"),
    ("link", "bad", ("ZL-NET-013", "ZL-NET-015"), "A test link dropped", "The links held"),
    # GAP-314: 05 5.3 (user 2026-09-26) leaves a wireless receiver's drop to the normal
    # rules, the router's access point may have let it go: not the tool's or receiver's
    ("wifi_link", "warn", (WIFI_DROP,), "A receiver's Wi-Fi dropped", "No Wi-Fi dropped"),
    ("wifi", "warn", ("ZL-NET-016", "ZL-NET-017"), "Wi-Fi changed channel or access point",
     "No Wi-Fi change"),
    ("capture", "warn", ("ZL-RCV-021",), "Evidence capture was reduced",
     "Evidence capture in full"),
    ("memory", "warn", ("ZL-SYS-001",), "A PC was low on memory", "Every PC had enough memory"),
    ("capture_tool", "warn", ("ZL-RCV-013",), "External capture tool was running",
     "No external capture tool ran"),
)  # fmt: skip
COUNTED = ("warn", "error")
TIMES_SHOWN = 5  # how many times a capture tool ran are listed; more are only counted


def _code(p: dict[str, Any]) -> Any:
    return WIFI_DROP if p.get("code") == "ZL-NET-015" and p.get("wifi") else p.get("code")


def _who(problems: list[dict[str, Any]], codes: tuple[str, ...]) -> list[str]:
    return sorted({str(p.get("device") or "") for p in problems
                   if _code(p) in codes and p.get("level") in COUNTED} - {""})  # fmt: skip


def _hit(problems: list[dict[str, Any]], codes: tuple[str, ...]) -> bool:
    return any(_code(p) in codes and p.get("level") in COUNTED for p in problems)


def _capture_times(events: Sequence[dict[str, Any]]) -> str:
    """05 4.7: "on RECV-01 from 1m 05s to 12m 05s (wireshark)", each time a capture program
    ran on a test PC, from the run's events (``run_s``)."""
    running: dict[str, tuple[float, set[str]]] = {}
    ran: list[tuple[float, str, str, set[str]]] = []
    for e in events:
        device, at, data = str(e.get("device") or ""), e.get("run_s"), e.get("data") or {}
        if not isinstance(at, int | float):
            continue
        if e.get("code") == "ZL-RCV-013":
            began, names = running.get(device, (float(at), set()))
            running[device] = began, names | set(data.get("programs") or [])
        elif "ZL-RCV-013" in (data.get("clears") or []) and device in running:
            began, names = running.pop(device)
            ran.append((began, device, hms(at), names))
    ran += [(began, device, "the end", names) for device, (began, names) in running.items()]
    ran.sort(key=lambda x: x[:2])
    said = [
        f"on {device or 'the Controller PC'} from {hms(began)} to {end} ({', '.join(sorted(x))})"
        for began, device, end, x in ran
    ]
    more = len(said) - TIMES_SHOWN
    return ", ".join(said[:TIMES_SHOWN]) + (f", and {more} more" if more > 0 else "")


def measurement_trust(summary: dict[str, Any], cells: dict[str, list[dict[str, Any]]],
                      tablets: set[str] | None = None,
                      events: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:  # fmt: skip
    """02 10 ``measurement_trust``: ``level`` ok / warn / bad and every check. ``events``:
    the run's own (events.log), for when a capture program ran."""
    problems = [p for p in summary.get("problems") or [] if isinstance(p, dict)]
    checks: list[dict[str, Any]] = []

    def check(cid: str, ok: bool, level: str, bad: str, good: str,
              devices: list[str] | None = None) -> None:  # fmt: skip
        text = good if ok else bad + (f" ({', '.join(devices)})" if devices else "")
        checks.append({"id": cid, "ok": ok, "level": None if ok else level, "text": text})

    drops = {
        dev: n
        for dev, rows in cells.items()
        if (n := sum(int((c.get("loss") or {}).get("host_drop_loss") or 0) for c in rows))
    }
    drops_code = _who(problems, ("ZL-RCV-002",))
    check(
        "host_drops",
        not drops and not drops_code,
        "bad",
        "Receivers dropped packets themselves",
        "No receiver drops",
        sorted(set(drops) | set(drops_code)),
    )
    for cid, level, codes, bad, good in CODE_CHECKS:
        who = _who(problems, codes)
        if cid == "capture_tool" and (when := _capture_times(events)):
            bad, who = f"{bad} {when}", []
        check(cid, not _hit(problems, codes), level, bad, good, who)
    # GAP-321: said only of a PC that can tell by which card each packet came
    cards: dict[str, int] = {}
    for dev, rows in cells.items():
        for c in rows:
            if (away := (c.get("receiver") or {}).get("other_card_s")) is not None:
                cards[dev] = cards.get(dev, 0) + int(away)
    if cards:
        check("card", not any(cards.values()), "warn", "The stream came in by another network card "
              "of the PC", "The stream came in by the card under test",
              sorted(d for d, n in cards.items() if n))  # fmt: skip
    stamps = {str((c.get("measure_method") or {}).get("timestamps") or "")
              for rows in cells.values() for c in rows} - {""}  # fmt: skip
    # 2026-11-28 (R20261128-080420): an Android app has no kernel receive times, so every
    # tablet run would warn; the check is for a PC whose kernel times failed
    user = sorted(dev for dev, rows in cells.items() if dev not in (tablets or set())
                  and any((c.get("measure_method") or {}).get("timestamps") not in (None, "kernel")
                          for c in rows))  # fmt: skip
    if stamps:
        good = "Receive times from the kernel" + (" (tablets: the app's clock)" if tablets else "")
        check("clock", not user, "warn", "Receive times from the user clock", good, user)
    grey = sorted(str(d.get("device")) for d in summary.get("devices") or []
                  if int((d.get("colors") or {}).get("grey") or 0))  # fmt: skip
    check("gaps", not grey, "warn", "Cells with no data", "No cell without data", grey)
    failed = [c for c in checks if not c["ok"]]
    level = ("bad" if any(c["level"] == "bad" for c in failed)
             else "warn" if failed else "ok")  # fmt: skip
    return {"level": level, "checks": checks}


def line(trust: dict[str, Any] | None) -> str | None:
    """F25 above the verdict."""
    if not trust:
        return None
    failed = [c for c in trust.get("checks") or [] if not c.get("ok")]
    if trust.get("level") == "bad":
        why = "; ".join(c["text"] for c in failed if c.get("level") == "bad")
        return (
            f"Measurement: ✖ Not trustworthy — red results may come from the tool or "
            f"receivers ({why})"
        )
    if trust.get("level") == "warn":
        n = len(failed)
        said = "; ".join(c["text"] for c in failed)
        return f"Measurement: ⚠ Check {n} item{'s' if n != 1 else ''} ({said})"
    return "Measurement: ✔ Trustworthy"
