"""Zero-dependency HTTP client and lifecycle manager for DeskPilot daemons."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

from deskpilot.desktop_daemon import DEFAULT_CACHE_DIR as DESKTOP_CACHE_DIR
from deskpilot.desktop_daemon import DEFAULT_PORT as DESKTOP_PORT
from deskpilot.vnc_daemon import DEFAULT_CACHE_DIR as VNC_CACHE_DIR
from deskpilot.vnc_daemon import DEFAULT_PORT as VNC_PORT

CREATE_NO_WINDOW = 0x08000000


def _port_open(port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class DaemonClient:
    def __init__(
        self,
        mode: str = "desktop",
        port: int | None = None,
        cache_dir: str | None = None,
        vnc_host: str = "127.0.0.1",
        vnc_port: int = 5999,
        key_backend: str = "rfb",
    ):
        self.mode = mode.lower()
        if self.mode == "vnc":
            self.port = int(port or os.environ.get("DESKPILOT_VNC_DAEMON_PORT", VNC_PORT))
            self.cache_dir = cache_dir or os.environ.get("DESKPILOT_VNC_CACHE_DIR", VNC_CACHE_DIR)
            self.module = "deskpilot.vnc_daemon"
        else:
            self.port = int(port or os.environ.get("DESKPILOT_DESKTOP_PORT", DESKTOP_PORT))
            self.cache_dir = cache_dir or os.environ.get("DESKPILOT_CACHE_DIR", DESKTOP_CACHE_DIR)
            self.module = "deskpilot.desktop_daemon"
        self.vnc_host = vnc_host
        self.vnc_port = int(vnc_port)
        self.key_backend = key_backend
        self.token_file = os.path.join(self.cache_dir, "daemon.token")
        self.pid_file = os.path.join(self.cache_dir, "daemon.pid")

    def _read_token(self) -> str:
        if not os.path.exists(self.token_file):
            return ""
        with open(self.token_file, "r", encoding="ascii", errors="ignore") as f:
            return f.read().strip()

    def request(self, method: str, endpoint: str, body: dict | None = None, timeout: float = 90.0) -> dict:
        token = self._read_token()
        if not token:
            raise RuntimeError(f"Daemon token not found: {self.token_file}")
        url = f"http://127.0.0.1:{self.port}{endpoint}"
        headers = {"X-Token": token}
        data = None
        if method.upper() == "POST":
            data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except Exception:
                return {"ok": False, "error": f"HTTP {exc.code}: {raw}"}

    def is_alive(self) -> bool:
        if not _port_open(self.port):
            return False
        try:
            h = self.request("GET", "/health", timeout=2.5)
            return bool(h.get("ok"))
        except Exception:
            return False

    def ensure_started(self, wait_timeout: float = 8.0, wait_rfb: bool = False) -> dict:
        if self.is_alive():
            return self.request("GET", "/health", timeout=3.0)
        os.makedirs(self.cache_dir, exist_ok=True)
        cmd = [sys.executable, "-X", "utf8", "-m", self.module, "--port", str(self.port), "--cache-dir", self.cache_dir]
        if self.mode == "vnc":
            cmd += ["--vnc-host", self.vnc_host, "--vnc-port", str(self.vnc_port), "--key-backend", self.key_backend]
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        deadline = time.perf_counter() + wait_timeout
        last_h = None
        while time.perf_counter() < deadline:
            time.sleep(0.15)
            if self.is_alive():
                last_h = self.request("GET", "/health", timeout=3.0)
                if not wait_rfb or last_h.get("rfb_connected"):
                    return last_h
        if last_h is not None:
            return last_h
        raise RuntimeError(f"DeskPilot {self.mode} daemon failed to start on port {self.port}")

    def stop(self) -> dict:
        if self.is_alive():
            try:
                self.request("POST", "/shutdown", {}, timeout=3.0)
            except Exception:
                pass
            time.sleep(0.25)
        if os.path.exists(self.pid_file):
            try:
                os.remove(self.pid_file)
            except OSError:
                pass
        return {"ok": True, "mode": self.mode, "stopped": True}

    def post(self, endpoint: str, body: dict | None = None, timeout: float = 90.0) -> dict:
        self.ensure_started(wait_rfb=(self.mode == "vnc"))
        return self.request("POST", endpoint, body or {}, timeout=timeout)

    def get(self, endpoint: str, timeout: float = 15.0) -> dict:
        self.ensure_started(wait_rfb=(self.mode == "vnc"))
        return self.request("GET", endpoint, None, timeout=timeout)
