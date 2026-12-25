"""Zero-dependency HTTP keep-alive client and lifecycle manager (incl. ONLOGON autostart) for DeskPilot."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

from deskpilot.desktop_daemon import DEFAULT_CACHE_DIR as DESKTOP_CACHE_DIR
from deskpilot.desktop_daemon import DEFAULT_PORT as DESKTOP_PORT
from deskpilot.vnc_daemon import DEFAULT_CACHE_DIR as VNC_CACHE_DIR
from deskpilot.vnc_daemon import DEFAULT_PORT as VNC_PORT

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
AUTOSTART_TASK_NAME = "DeskPilotDesktopDaemon"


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
        self._conn_lock = threading.Lock()
        self._conn: http.client.HTTPConnection | None = None
        self._conn_timeout: float = 90.0

    def _read_token(self) -> str:
        if not os.path.exists(self.token_file):
            return ""
        with open(self.token_file, "r", encoding="ascii", errors="ignore") as f:
            return f.read().strip()

    def _close_conn_locked(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def close(self) -> None:
        with self._conn_lock:
            self._close_conn_locked()

    def request(self, method: str, endpoint: str, body: dict | None = None, timeout: float = 90.0) -> dict:
        token = self._read_token()
        if not token:
            raise RuntimeError(f"Daemon token not found: {self.token_file}")
        headers = {"X-Token": token, "Connection": "keep-alive"}
        data = None
        if method.upper() == "POST":
            data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        last_exc: Exception | None = None
        is_get = method.upper() == "GET"
        retryable_idle = (
            http.client.RemoteDisconnected,
            http.client.BadStatusLine,
            ConnectionAbortedError,
            BrokenPipeError,
            ConnectionResetError,
        )
        with self._conn_lock:
            for attempt in range(2):
                reused = self._conn is not None and abs(self._conn_timeout - timeout) <= 0.5
                try:
                    if not reused:
                        self._close_conn_locked()
                        self._conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
                        self._conn_timeout = timeout
                    self._conn.request(method.upper(), endpoint, body=data, headers=headers)
                    resp = self._conn.getresponse()
                    raw = resp.read().decode("utf-8", errors="replace")
                    if resp.will_close:
                        self._close_conn_locked()
                    try:
                        return json.loads(raw)
                    except Exception:
                        return {"ok": False, "error": f"HTTP {resp.status}: {raw}"}
                except (http.client.HTTPException, OSError) as exc:
                    last_exc = exc
                    self._close_conn_locked()
                    # Мутирующий POST повторяем только при обрыве уже использованного keep-alive соединения
                    if attempt == 0 and (is_get or (reused and isinstance(exc, retryable_idle))):
                        continue
                    break
        assert last_exc is not None
        raise last_exc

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
        if os.name == "nt":
            # Отрываем демон от Job Object временной оболочки, чтобы он жил между вызовами
            flags_breakaway = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
            flags_detached = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            try:
                subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags_breakaway,
                )
            except OSError:
                subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags_detached,
                )
        else:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        deadline = time.perf_counter() + wait_timeout
        last_h = None
        while time.perf_counter() < deadline:
            time.sleep(0.1)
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
        self.close()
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

    def _autostart_exe(self) -> str:
        # pythonw.exe запускает демон без консольного окна в интерактивной сессии пользователя
        py_dir = os.path.dirname(os.path.abspath(sys.executable))
        cand = os.path.join(py_dir, "pythonw.exe")
        if os.path.exists(cand):
            return cand
        return shutil.which("pythonw.exe") or sys.executable

    def autostart_status(self, task_name: str = AUTOSTART_TASK_NAME) -> dict:
        if os.name != "nt":
            return {"ok": False, "supported": False, "error": "ONLOGON Scheduled Task is Windows-only"}
        res = subprocess.run(
            ["schtasks.exe", "/Query", "/TN", task_name, "/FO", "LIST"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        installed = res.returncode == 0
        return {
            "ok": True,
            "supported": True,
            "task_name": task_name,
            "installed": installed,
            "detail": (res.stdout or res.stderr).strip()[:400],
        }

    def install_autostart(self, task_name: str = AUTOSTART_TASK_NAME) -> dict:
        if os.name != "nt":
            return {"ok": False, "supported": False, "error": "ONLOGON Scheduled Task is Windows-only"}
        exe = self._autostart_exe()
        tr = f'"{exe}" -X utf8 -m {self.module} --port {self.port} --cache-dir "{self.cache_dir}"'
        if self.mode == "vnc":
            tr += f" --vnc-host {self.vnc_host} --vnc-port {self.vnc_port} --key-backend {self.key_backend}"
        res = subprocess.run(
            ["schtasks.exe", "/Create", "/F", "/SC", "ONLOGON", "/IT", "/TN", task_name, "/TR", tr],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        return {
            "ok": res.returncode == 0,
            "task_name": task_name,
            "command": tr,
            "output": (res.stdout or res.stderr).strip(),
        }

    def remove_autostart(self, task_name: str = AUTOSTART_TASK_NAME) -> dict:
        if os.name != "nt":
            return {"ok": False, "supported": False, "error": "ONLOGON Scheduled Task is Windows-only"}
        res = subprocess.run(
            ["schtasks.exe", "/Delete", "/F", "/TN", task_name],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        return {
            "ok": res.returncode == 0,
            "task_name": task_name,
            "output": (res.stdout or res.stderr).strip(),
        }
