"""Tests for the optional Chromium backend. Skipped when no binary exists."""

from __future__ import annotations

import json
import urllib.request

import pytest

from emb._chromium import chrome_binary, launch, profile_dir, stop_profile


def test_profile_name_rejects_traversal():
    with pytest.raises(ValueError):
        profile_dir("../escape")


@pytest.mark.skipif(chrome_binary() is None, reason="no Chromium binary available")
def test_launch_exposes_cdp_and_persists_profile():
    session = launch("test-suite", headless=True, url="about:blank")
    try:
        assert session.cdp_url.startswith("ws://")
        with urllib.request.urlopen(f"{session.http_url}/json/version", timeout=10) as response:
            payload = json.loads(response.read())
        assert "Browser" in payload
        assert session.profile.exists()
    finally:
        session.stop()
    assert not session.alive()


@pytest.mark.skipif(chrome_binary() is None, reason="no Chromium binary available")
def test_stop_profile_is_idempotent():
    session = launch("test-stop", headless=True)
    session.stop()
    assert stop_profile("test-stop") is False
