"""How scripts/vendor_platform_rules.py reads the platform's files: a busy
server is asked again, so one 503 among the files does not fail the run."""

from __future__ import annotations

import io
import sys
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import vendor_platform_rules as vendor  # noqa: E402


def _answers(monkeypatch, *answers):
    """The server gives these answers in turn; returns the waits between them."""
    left = list(answers)
    waits: list[float] = []

    def _answer(*args, **kwargs):
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(vendor, "_upstream_ref", lambda: "0123abcd")
    monkeypatch.setattr(vendor.urllib.request, "urlopen", _answer)
    monkeypatch.setattr(vendor.time, "sleep", waits.append)
    return waits


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid", code, "said so", {}, None)


def test_a_busy_server_is_asked_again(monkeypatch):
    waits = _answers(
        monkeypatch, _http_error(503), urllib.error.URLError("reset"), TimeoutError(), b"contents"
    )
    assert vendor._fetch_upstream("a/file.py") == b"contents"
    assert waits == list(vendor.RETRY_WAITS_S)


def test_a_server_that_stays_busy_fails_the_check(monkeypatch):
    waits = _answers(monkeypatch, *[_http_error(503)] * (len(vendor.RETRY_WAITS_S) + 1))
    with pytest.raises(SystemExit, match="could not fetch .*a/file.py.*503"):
        vendor._fetch_upstream("a/file.py")
    assert waits == list(vendor.RETRY_WAITS_S)


def test_a_file_that_is_not_there_is_not_asked_for_again(monkeypatch):
    waits = _answers(monkeypatch, _http_error(404))
    with pytest.raises(SystemExit, match="could not fetch .*404"):
        vendor._fetch_upstream("a/file.py")
    assert waits == []
