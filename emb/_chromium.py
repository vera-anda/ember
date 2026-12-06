"""Optional Chromium backend with a persistent per-agent profile.

Ember stays Lightpanda-first. This module exists for the cases Lightpanda
cannot serve: authenticated sessions, SPAs, sites that fingerprint the browser.
Nothing here is imported unless the chrome command or engine="chromium" is used.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

PROFILE_ROOT = Path.home() / ".cache" / "ember" / "profiles"

_CANDIDATES = (
    os.environ.get("EMBER_CHROME"),
    "/opt/google/chrome/chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
)

_DEVTOOLS = re.compile(r"DevTools listening on (ws://\S+)")


def chrome_binary() -> str | None:
    for candidate in _CANDIDATES:
        if candidate and Path(candidate).exists():
            return candidate
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def profile_dir(name: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", name):
        raise ValueError("profile name must be alphanumeric, dot, dash or underscore")
    path = PROFILE_ROOT / name
    path.mkdir(parents=True, exist_ok=True)
    return path


class ChromeSession:
    def __init__(self, process: subprocess.Popen, cdp_url: str, profile: Path) -> None:
        self.process = process
        self.cdp_url = cdp_url
        self.profile = profile

    @property
    def http_url(self) -> str:
        return self.cdp_url.replace("ws://", "http://", 1).split("/devtools/", 1)[0]

    def alive(self) -> bool:
        return self.process.poll() is None

    def stop(self, timeout: float = 5.0) -> None:
        if self.process.poll() is not None:
            return
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=timeout)


def launch(
    profile: str = "default",
    *,
    headless: bool = True,
    port: int = 0,
    url: str | None = None,
    timeout: float = 15.0,
) -> ChromeSession:
    binary = chrome_binary()
    if not binary:
        raise RuntimeError("no Chromium binary found; set EMBER_CHROME")

    directory = profile_dir(profile)
    args = [
        binary,
        f"--user-data-dir={directory}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-extensions",
        "--disable-dev-shm-usage",
        "--no-sandbox",
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
    ]
    if headless:
        args.append("--headless=new")
    if url:
        args.append(url)

    process = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    deadline = time.time() + timeout
    cdp_url = None
    while time.time() < deadline:
        line = process.stderr.readline() if process.stderr else ""
        match = _DEVTOOLS.search(line or "")
        if match:
            cdp_url = match.group(1)
            break
        if process.poll() is not None:
            break

    if not cdp_url:
        process.kill()
        raise RuntimeError("Chromium did not expose a DevTools endpoint")

    (directory / "ember.pid").write_text(str(process.pid))
    return ChromeSession(process, cdp_url, directory)


def pid_of(profile: str = "default") -> int | None:
    path = profile_dir(profile) / "ember.pid"
    if not path.exists():
        return None
    try:
        pid = int(path.read_text().strip())
    except ValueError:
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    return pid


def stop_profile(profile: str = "default", timeout: float = 5.0) -> bool:
    pid = pid_of(profile)
    if pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            (profile_dir(profile) / "ember.pid").unlink(missing_ok=True)
            return True
        time.sleep(0.1)
    return False


def is_running(profile: str = "default") -> bool:
    return pid_of(profile) is not None
