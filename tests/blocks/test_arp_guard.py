"""20 GAP-321: during a test each network card of a PC answers for its own address only.

2026-12-26: the T460 is on the test router by cable and by Wi-Fi. Linux answers for the
Wi-Fi address on both, so at 65 of 66 renewals of its Wi-Fi address the router sent the
stream to the cable for up to 52 s, and "packets out of order" were blamed on the router."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.blocks.arp_guard import AS_BEFORE, OWN_ONLY, ArpGuard


@pytest.fixture(autouse=True)
def this_guard_is_tested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZEROLOSS_KEEP_PC_SETTINGS", raising=False)


def pc(tmp_path: Path, **cards: tuple[int, int]) -> Path:
    """/proc/sys/net/ipv4/conf with each card's (arp_ignore, arp_announce)."""
    conf = tmp_path / "conf"
    for card, values in cards.items():
        (conf / card).mkdir(parents=True)
        for name, value in zip(("arp_ignore", "arp_announce"), values, strict=True):
            (conf / card / name).write_text(f"{value}\n", encoding="ascii")
    return conf


def values(conf: Path, card: str) -> tuple[int, int]:
    return (int((conf / card / "arp_ignore").read_text()),
            int((conf / card / "arp_announce").read_text()))  # fmt: skip


def guard(tmp_path: Path, conf: Path) -> ArpGuard:
    return ArpGuard(tmp_path / "data" / "held.json", conf, "linux")


def test_held_for_the_test_and_put_back_as_it_was(tmp_path: Path) -> None:
    conf = pc(tmp_path, lan=(0, 0), wifi=(0, 1), other=(0, 0))
    g = guard(tmp_path, conf)
    assert g.hold(["lan", "wifi"]) == {"lan": OWN_ONLY, "wifi": OWN_ONLY}
    assert values(conf, "lan") == values(conf, "wifi") == (1, 2)
    assert values(conf, "other") == (0, 0)  # not on the router: not touched
    assert g.hold(["lan", "wifi"]) == {}  # the next channel's receiver: nothing new
    assert g.release() == {"lan": AS_BEFORE, "wifi": AS_BEFORE}
    assert (values(conf, "lan"), values(conf, "wifi")) == ((0, 0), (0, 1))
    assert not g.custody.exists() and g.release() == {}


def test_a_crash_in_between_is_put_right_at_the_next_start(tmp_path: Path) -> None:
    conf = pc(tmp_path, lan=(0, 0), wifi=(0, 0))
    guard(tmp_path, conf).hold(["lan", "wifi"])
    assert guard(tmp_path, conf).release() == {"lan": AS_BEFORE, "wifi": AS_BEFORE}
    assert values(conf, "lan") == values(conf, "wifi") == (0, 0)


def test_a_pc_as_strict_already_is_left_alone(tmp_path: Path) -> None:
    conf = pc(tmp_path, lan=(2, 2), wifi=(0, 2))
    g = guard(tmp_path, conf)
    assert g.hold(["lan", "wifi"]) == {"wifi": OWN_ONLY}
    assert (values(conf, "lan"), values(conf, "wifi")) == ((2, 2), (1, 2))
    g.release()
    assert (values(conf, "lan"), values(conf, "wifi")) == ((2, 2), (0, 2))


def test_what_somebody_set_meanwhile_and_a_card_pulled_out_are_not_ours(tmp_path: Path) -> None:
    conf = pc(tmp_path, lan=(0, 0), wifi=(0, 0))
    g = guard(tmp_path, conf)
    g.hold(["lan", "wifi"])
    (conf / "lan" / "arp_ignore").write_text("8\n")
    for name in ("arp_ignore", "arp_announce"):
        (conf / "wifi" / name).unlink()
    (conf / "wifi").rmdir()
    assert g.release() == {"lan": AS_BEFORE}
    assert values(conf, "lan") == (8, 0) and not g.custody.exists()


def test_a_refusal_says_why_and_leaves_nothing_half_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conf = pc(tmp_path, lan=(0, 0), wifi=(0, 0))
    g = guard(tmp_path, conf)
    write = g._write

    def refuse(card: str, name: str, value: int) -> None:
        if (card, name, value) == ("lan", "arp_announce", 2):
            raise PermissionError(1, "Operation not permitted")
        write(card, name, value)

    monkeypatch.setattr(g, "_write", refuse)
    got = g.hold(["lan", "wifi"])
    assert got["wifi"] == OWN_ONLY and "not permitted" in got["lan"]
    assert (values(conf, "lan"), values(conf, "wifi")) == ((0, 0), (1, 2))
    assert set(g.held()) == {"wifi"}
    assert g.hold(["gone"]) and "cannot read it" in g.hold(["gone"])["gone"]


def test_one_that_does_not_go_back_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conf = pc(tmp_path, lan=(0, 0))
    g = guard(tmp_path, conf)
    g.hold(["lan"])
    write = g._write

    def refuse(card: str, name: str, value: int) -> None:
        raise OSError("busy")

    monkeypatch.setattr(g, "_write", refuse)
    assert "cannot put it back: busy" in g.release()["lan"] and g.custody.exists()
    monkeypatch.setattr(g, "_write", write)
    assert g.release() == {"lan": AS_BEFORE} and values(conf, "lan") == (0, 0)


def test_no_record_no_change(tmp_path: Path) -> None:
    """Written down first (GAP-257): without a record nothing would ever put it back."""
    conf = pc(tmp_path, lan=(0, 0))
    (tmp_path / "data").write_text("a file where the folder should be")
    assert "cannot keep the record" in guard(tmp_path, conf).hold(["lan"])["lan"]
    assert values(conf, "lan") == (0, 0)


def test_windows_and_automatic_tests_change_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conf = pc(tmp_path, lan=(0, 0))
    assert ArpGuard(tmp_path / "held.json", conf, "win32").hold(["lan"]) == {}
    monkeypatch.setenv("ZEROLOSS_KEEP_PC_SETTINGS", "1")
    assert guard(tmp_path, conf).hold(["lan"]) == {}
    assert values(conf, "lan") == (0, 0) and not (tmp_path / "data").exists()
