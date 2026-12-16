"""Offline regression checks for the optional Phonic audio probe."""

import runpy
from pathlib import Path

import pytest

pytest.importorskip("aiohttp")
probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/check-phonic.py"))


@pytest.mark.parametrize("line", [
    "Receipt TK-204.",
    "Your receipt is T K dash two zero four.",
    "T K hyphen two oh four",
    "T K two zero four",
])
def test_spoken_receipt(line):
    assert probe["receipt_mentioned"](line)


@pytest.mark.parametrize("line", [
    "Flight SP 204", "Your receipt is T K dash two zero", "TK-2049", "TK-205",
])
def test_wrong_or_missing_receipt(line):
    assert not probe["receipt_mentioned"](line)


def test_audio_threshold_excludes_silent_transport_frames():
    assert not probe["audible"](bytes(960))
    assert probe["audible"](b"\x00\x04" * 480)
