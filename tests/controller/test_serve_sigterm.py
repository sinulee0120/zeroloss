"""GAP-258: a SIGTERM to `zeroloss serve` (systemctl stop, a package update or removal)
takes the Ctrl+C way out, so the node's stop puts back what it changed."""

from __future__ import annotations

import signal

import pytest

from controller import cli


def test_sigterm_takes_the_ctrl_c_way_out() -> None:
    before = signal.getsignal(signal.SIGTERM)
    try:
        cli._stop_on_sigterm()
        assert signal.getsignal(signal.SIGTERM) is cli._on_sigterm
        with pytest.raises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, before)
