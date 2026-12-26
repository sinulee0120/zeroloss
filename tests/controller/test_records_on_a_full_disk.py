"""20 GAP-298: the Controller's own disk refuses a node's 1-second records (02 2-13)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from controller import records
from core.protocol.envelope import ZlError


class Pc:
    files: ClassVar[list[str]] = ["R20261226-010101_h0000.jsonl", "R20261226-010101_h0001.jsonl"]
    told: ClassVar[list[str]] = []

    def __init__(self, host: str, port: int, boot: str, name: str = "") -> None:
        self.name = name

    def get(self, path: str, **_: Any) -> dict[str, Any]:
        return {"files": [{"device": self.name, "name": f, "bytes": 3, "hour": 0}
                          for f in self.files]}  # fmt: skip

    def download(self, path: str, dest: Path, **_: Any) -> Path:
        dest.write_text("abc", encoding="utf-8")
        return dest

    def command(self, path: str, *_: Any, **__: Any) -> None:
        self.told.append(self.name)

    def close(self) -> None:
        pass


@pytest.mark.parametrize("refuses", ["the folder", "the file's last name"])
def test_it_is_said_as_this_pcs_and_the_node_keeps_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refuses: str
) -> None:
    """The error ended the fetching thread: nothing was said, no other PC was asked, and the
    second analysis never came."""
    Pc.told.clear()
    monkeypatch.setattr(records, "NodeClient", Pc)
    real_mkdir, real_download = Path.mkdir, Pc.download

    def mkdir(self: Path, *a: Any, **k: Any) -> None:
        if refuses == "the folder" and self.name == "rx":
            raise OSError(28, "No space left on device")
        real_mkdir(self, *a, **k)

    def download(self: Any, path: str, dest: Path, **k: Any) -> Path:
        if refuses != "the folder" and self.name == "rx":
            raise PermissionError(13, "Access is denied")  # another program holds it
        return real_download(self, path, dest, **k)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setattr(Pc, "download", download)
    pcs: list[Any] = [SimpleNamespace(name=n, host="h", port=1) for n in ("rx", "tx")]
    got = records.collect(tmp_path, "R20261226-010101", pcs, "boot")
    assert "not written here" in got["missing"]["rx"] and list(got["missing"]) == ["rx"]
    assert [f["device"] for f in got["files"]] == ["tx", "tx"] and Pc.told == ["tx"]


def test_a_node_that_does_not_answer_is_still_that(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(self: Any, path: str, **_: Any) -> dict[str, Any]:
        raise ZlError("DSC-014", f"{self.name} is not answering")

    monkeypatch.setattr(records, "NodeClient", Pc)
    monkeypatch.setattr(Pc, "get", gone)
    pcs: list[Any] = [SimpleNamespace(name="rx", host="h", port=1)]
    got = records.collect(tmp_path, "R20261226-010101", pcs, "boot")
    assert got["missing"] == {"rx": "ZL-DSC-014 rx is not answering"}
