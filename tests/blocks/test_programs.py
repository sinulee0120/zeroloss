"""The programs of this PC (09 RCV-013 names, SYS-001 "상위 3개", 20 GAP-318)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from core.blocks.programs import program_names, top_memory


def fake_proc(root: Path, rows: dict[int, tuple[str, int, int]]) -> Path:
    """A /proc with these programs: pid -> (name, resident pages, shared pages)."""
    for pid, (name, resident, shared) in rows.items():
        d = root / str(pid)
        d.mkdir()
        (d / "comm").write_text(name + "\n")
        (d / "statm").write_text(f"999999 {resident} {shared} 1 0 1 0\n")
    (root / "meminfo").write_text("MemTotal: 1 kB\n")  # not a program
    return root


def test_names_of_what_runs(tmp_path: Path) -> None:
    proc = fake_proc(tmp_path, {7: ("Wireshark", 10, 1), 8: ("tsp", 10, 1), 9: ("tsp", 10, 1)})
    assert program_names(proc) == {"wireshark", "tsp"}


def test_a_program_that_just_ended_is_left_out(tmp_path: Path) -> None:
    proc = fake_proc(tmp_path, {7: ("tsp", 2560, 0)})
    (proc / "8").mkdir()  # its files are gone already
    assert program_names(proc) == {"tsp"} and [p["name"] for p in top_memory(3, proc)] == ["tsp"]


def test_top_memory_adds_up_one_program_and_leaves_shared_memory_out(tmp_path: Path) -> None:
    """A browser is twenty processes of 200 MB: none of them is on top, together they are.
    Memory shared with others (a movie in the page cache) is not the program's own."""
    page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    mb = 2**20 // page
    rows = {100 + i: ("firefox", 200 * mb, 20 * mb) for i in range(20)}
    rows |= {
        1: ("mpv", 900 * mb, 100 * mb),
        2: ("tsp", 5000 * mb, 4990 * mb),
        3: ("kthreadd", 0, 0),
    }
    top = top_memory(3, fake_proc(tmp_path, rows))
    assert top == [
        {"name": "firefox", "mb": 3600}, {"name": "mpv", "mb": 800}, {"name": "tsp", "mb": 10}
    ]  # fmt: skip


def test_no_list_of_programs_is_no_error(tmp_path: Path) -> None:
    assert program_names(tmp_path / "none") == set() and top_memory(3, tmp_path / "none") == []


def _own_name() -> str:
    """This process's name as the system has it. Linux: the script's when a script began it
    ("pytest" by ``uv run pytest``, "python" by ``python -m pytest``)."""
    if sys.platform == "linux":
        return Path("/proc/self/comm").read_text(encoding="utf-8").strip().lower()
    return Path(sys.executable).name.lower().removesuffix(".exe")


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="Windows and Linux only")
def test_this_pcs_own_list_has_this_test() -> None:
    me = _own_name()
    names = program_names()
    assert me in names, sorted(names)[:20]
    top = top_memory(500)
    mine = [p for p in top if str(p["name"]).lower() == me]
    assert mine and int(str(mine[0]["mb"])) >= 5
    sizes = [int(str(p["mb"])) for p in top]
    assert sizes == sorted(sizes, reverse=True)
