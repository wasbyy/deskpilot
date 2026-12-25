"""Persistent Python wrapper around the PowerShell Windows UI Automation worker."""

from __future__ import annotations

import json
import os
import subprocess
import threading

CREATE_NO_WINDOW = 0x08000000


class UiaWorker:
    def __init__(self, worker_ps1: str | None = None):
        if worker_ps1 is None:
            worker_ps1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uia_worker.ps1")
        self.worker_ps1 = worker_ps1
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._seq = 0

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                self.worker_ps1,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )

    def call(self, cmd: str, **kwargs) -> dict:
        with self._lock:
            self._seq += 1
            payload = {"id": self._seq, "cmd": cmd, **kwargs}
            try:
                return self._send_locked(payload)
            except Exception:
                self._stop_locked()
                return self._send_locked(payload)

    def _send_locked(self, payload: dict) -> dict:
        self._ensure_started()
        assert self._proc is not None and self._proc.stdin and self._proc.stdout
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise RuntimeError("UIA worker closed unexpectedly")
        return json.loads(line)

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin:
                proc.stdin.write('{"id":0,"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.wait(timeout=1.5)
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            self._stop_locked()
