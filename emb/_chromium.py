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
import socket
import subprocess
import time
from pathlib import Path
from typing import IO

PROFILE_ROOT = Path(
    os.environ.get("EMBER_PROFILE_ROOT", str(Path.home() / ".cache" / "ember" / "profiles"))
)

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
    path.chmod(0o700)
    return path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _cmdline(pid: int) -> list[str] | None:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    if not raw:
        return None
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _process_state(pid: int) -> str | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    tail = stat.rsplit(")", 1)[-1].strip().split()
    return tail[0] if tail else None


def _is_our_chrome(pid: int, profile: Path) -> bool:
    state = _process_state(pid)
    if state is None or state == "Z":
        return False
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    # Chromium rewrites its own argv, so NULs can appear as spaces.
    text = raw.replace(b"\0", b" ").decode("utf-8", "replace")
    return f"--user-data-dir={profile}" in text


def _wait_gone(pid: int, profile: Path, deadline: float) -> bool:
    while time.time() < deadline:
        if not _is_our_chrome(pid, profile):
            return True
        time.sleep(0.05)
    return False


class ChromeSession:
    def __init__(
        self,
        process: subprocess.Popen,
        cdp_url: str,
        profile: Path,
        log_handle: IO[str],
        sandbox_disabled: bool,
    ) -> None:
        self.process = process
        self.cdp_url = cdp_url
        self.profile = profile
        self.log_handle = log_handle
        self.sandbox_disabled = sandbox_disabled

    @property
    def http_url(self) -> str:
        return self.cdp_url.replace("ws://", "http://", 1).split("/devtools/", 1)[0]

    def alive(self) -> bool:
        return _is_our_chrome(self.process.pid, self.profile)

    def stop(self, timeout: float = 5.0) -> bool:
        pid = self.process.pid
        if not _is_our_chrome(pid, self.profile):
            (self.profile / "ember.pid").unlink(missing_ok=True)
            self._close_log()
            return False
        self.process.send_signal(signal.SIGTERM)
        if not _wait_gone(pid, self.profile, time.time() + timeout):
            self.process.kill()
            _wait_gone(pid, self.profile, time.time() + 2.0)
        (self.profile / "ember.pid").unlink(missing_ok=True)
        self._close_log()
        return True

    def _close_log(self) -> None:
        try:
            self.log_handle.close()
        except Exception:
            pass


def _spawn(binary: str, args: list[str], log_path: Path) -> tuple[subprocess.Popen, IO[str]]:
    log_handle = open(log_path, "a", buffering=1)
    process = subprocess.Popen(
        [binary, *args],
        stdout=subprocess.DEVNULL,
        stderr=log_handle,
        text=True,
        start_new_session=True,
    )
    return process, log_handle


def _await_banner(log_path: Path, process: subprocess.Popen, deadline: float) -> str | None:
    while time.time() < deadline:
        try:
            text = log_path.read_text(errors="replace")
        except OSError:
            text = ""
        match = _DEVTOOLS.search(text)
        if match:
            return match.group(1)
        if process.poll() is not None:
            return None
        time.sleep(0.05)
    return None


def launch(
    profile: str = "default",
    *,
    headless: bool = True,
    port: int = 0,
    url: str | None = None,
    timeout: float = 20.0,
    no_sandbox: bool | None = None,
) -> ChromeSession:
    binary = chrome_binary()
    if not binary:
        raise RuntimeError("no Chromium binary found; set EMBER_CHROME")

    directory = profile_dir(profile)
    log_path = directory / "chrome.log"
    if port == 0:
        port = _free_port()

    if no_sandbox is None:
        no_sandbox = os.environ.get("EMBER_CHROME_NO_SANDBOX") == "1"

    def arguments(sandbox_disabled: bool) -> list[str]:
        values = [
            f"--user-data-dir={directory}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-extensions",
            "--disable-dev-shm-usage",
            f"--remote-debugging-port={port}",
            f"--remote-allow-origins=http://127.0.0.1:{port},http://localhost:{port}",
        ]
        if sandbox_disabled:
            values.append("--no-sandbox")
        if headless:
            values.append("--headless=new")
        if url:
            values.append(url)
        return values

    process, log_handle = _spawn(binary, arguments(no_sandbox), log_path)
    (directory / "ember.pid").write_text(str(process.pid))
    cdp_url = _await_banner(log_path, process, time.time() + timeout)

    if not cdp_url and not no_sandbox:
        log_handle.close()
        try:
            process.kill()
        except OSError:
            pass
        process, log_handle = _spawn(binary, arguments(True), log_path)
        (directory / "ember.pid").write_text(str(process.pid))
        cdp_url = _await_banner(log_path, process, time.time() + timeout)
        no_sandbox = True

    if not cdp_url:
        log_handle.close()
        try:
            process.kill()
        except OSError:
            pass
        (directory / "ember.pid").unlink(missing_ok=True)
        raise RuntimeError("Chromium did not expose a DevTools endpoint; see chrome.log in the profile")

    return ChromeSession(process, cdp_url, directory, log_handle, bool(no_sandbox))


def pid_of(profile: str = "default") -> int | None:
    directory = profile_dir(profile)
    path = directory / "ember.pid"
    if not path.exists():
        return None
    try:
        pid = int(path.read_text().strip())
    except ValueError:
        path.unlink(missing_ok=True)
        return None
    if not _is_our_chrome(pid, directory):
        path.unlink(missing_ok=True)
        return None
    return pid


def stop_profile(profile: str = "default", timeout: float = 5.0) -> bool:
    directory = profile_dir(profile)
    pid = pid_of(profile)
    if pid is None:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        (directory / "ember.pid").unlink(missing_ok=True)
        return False
    if not _wait_gone(pid, directory, time.time() + timeout):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        _wait_gone(pid, directory, time.time() + 2.0)
    (directory / "ember.pid").unlink(missing_ok=True)
    return True


def is_running(profile: str = "default") -> bool:
    return pid_of(profile) is not None
