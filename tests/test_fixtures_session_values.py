"""Recorded pages hold no session-like value and no password of a meeting.

A WordPress nonce (``"nonce":"a1b2c3d4e5"`` in the script data of a page), a
Drupal contextual token (``data-contextual-token="..."``) and the password in the
address of a Zoom meeting (``?pwd=...``) are replaced by ``REDACTED`` before a
recording is committed (tests/fixtures/README.md), and the README of the fixture
directory says so. A failure gives the lines, never the value: the log of a test
run is public.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SESSION_VALUES = (
    re.compile(r'"nonce"\s*:\s*"(?!REDACTED")[0-9a-f]{6,}"'),
    re.compile(r'data-contextual-token="(?!REDACTED")[^"]+"'),
    re.compile(r"pwd(?:=|%3D)(?!REDACTED)[A-Za-z0-9]{6,}"),
)
FOLD = re.compile(r"\r?\n[ \t]")
"""Where a long line of an ICS file goes on; it can split a value or its placeholder."""
RECORDINGS = sorted(
    path
    for path in FIXTURES.rglob("*")
    if path.is_file()
    and path.suffix in {".html", ".json", ".xml", ".ics"}
    and path.name != "manifest.json"
)


def test_there_are_recordings() -> None:
    assert len(RECORDINGS) > 50


@pytest.mark.parametrize("path", RECORDINGS, ids=lambda path: str(path.relative_to(FIXTURES)))
def test_a_recording_holds_no_session_value(path: Path) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".ics":
        text = FOLD.sub("", text)
    starts = [match.start() for pattern in SESSION_VALUES for match in pattern.finditer(text)]
    lines = [text.count("\n", 0, start) + 1 for start in starts]  # in an ICS file, unfolded
    assert lines == []


def test_the_redacted_biohub_nonce_is_named_in_its_readme() -> None:
    readme = (FIXTURES / "bayarea-biohub" / "README.md").read_text(encoding="utf-8")
    assert '`"nonce":"..."`' in readme
    assert "`REDACTED`" in readme
