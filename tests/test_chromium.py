"""Tests for the optional Chromium backend. Skipped when no binary exists."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import urllib.request

import pytest

from emb import _chromium as chromium


@pytest.fixture(autouse=True)
def isolated_root(tmp_path, monkeypatch):
    monkeypatch.setattr(chromium, "PROFILE_ROOT", tmp_path / "profiles")


def test_profile_name_rejects_traversal():
    with pytest.raises(ValueError):
        chromium.profile_dir("../escape")


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits only")
def test_profile_directory_is_private():
    path = chromium.profile_dir("private")
    assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_pidfile_for_a_foreign_process_is_rejected_and_removed():
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        profile = chromium.profile_dir("foreign")
        (profile / "ember.pid").write_text(str(victim.pid))
        assert chromium.pid_of("foreign") is None
        assert chromium.stop_profile("foreign") is False
        assert not (profile / "ember.pid").exists()
        assert victim.poll() is None
    finally:
        victim.kill()
        victim.wait()


@pytest.mark.skipif(chromium.chrome_binary() is None, reason="no Chromium binary available")
def test_launch_exposes_cdp_and_reuses_the_profile():
    session = chromium.launch("suite", headless=True, url="about:blank")
    try:
        assert session.cdp_url.startswith("ws://")
        with urllib.request.urlopen(f"{session.http_url}/json/version", timeout=10) as response:
            payload = json.loads(response.read())
        assert "Browser" in payload
        assert session.alive()
        assert chromium.pid_of("suite") == session.process.pid
    finally:
        assert session.stop() is True

    assert chromium.is_running("suite") is False

    again = chromium.launch("suite", headless=True, url="about:blank")
    try:
        assert again.alive()
    finally:
        again.stop()


@pytest.mark.skipif(chromium.chrome_binary() is None, reason="no Chromium binary available")
def test_stop_profile_reports_false_when_nothing_runs():
    assert chromium.stop_profile("idle") is False
