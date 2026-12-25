"""Pluggable keyboard backend for VNC mode: native RFB KeyEvent (default) or custom shell command."""

from __future__ import annotations

import os
import shlex
import subprocess
import threading
import time

CREATE_NO_WINDOW = 0x08000000


class ShellKeyBackend:
    """Persistent shell bridge driven by DESKPILOT_VNC_KEY_CMD (optional, e.g. for custom X11 key tools)."""

    def __init__(self, shell_cmd: str):
        self.shell_cmd = shell_cmd
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._seq = 0

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            shlex.split(self.shell_cmd, posix=False),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=False,
            bufsize=0,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

    def send_raw(self, line: str) -> tuple[int, str]:
        with self._lock:
            self._ensure_started()
            assert self._proc is not None and self._proc.stdin and self._proc.stdout
            self._seq += 1
            marker = f"__DESKPILOT_DONE_{self._seq}__"
            self._proc.stdin.write(f"{line}\necho {marker} $?\n".encode("utf-8"))
            self._proc.stdin.flush()
            out: list[str] = []
            rc = 0
            while True:
                raw = self._proc.stdout.readline()
                if not raw:
                    raise RuntimeError("Shell key backend closed unexpectedly")
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if text.startswith(marker + " "):
                    try:
                        rc = int(text.split()[-1])
                    except ValueError:
                        rc = 1
                    break
                out.append(text)
            return rc, "\n".join(out)

    def send_key(self, text: str = "", sequence: str = "", hold_ms: int = 40) -> dict:
        t0 = time.perf_counter()
        cmds: list[str] = []
        if text:
            if any(ord(ch) > 127 for ch in text):
                # Обход потери первого Unicode keysym в Xvnc: кладём UTF-8 в буфер через xclip и вставляем Ctrl+V
                quoted = shlex.quote(text)
                cmds.append(
                    f"(command -v xclip >/dev/null 2>&1 && printf %s {quoted} | xclip -selection clipboard -in >/dev/null 2>&1 && sleep 0.05 && xdotool key --clearmodifiers ctrl+v) "
                    f"|| xdotool type --delay {int(hold_ms)} --clearmodifiers -- {quoted}"
                )
            else:
                cmds.append(f"xdotool type --delay {int(hold_ms)} --clearmodifiers -- {shlex.quote(text)}")
        if sequence:
            keys = [p.strip() for p in sequence.split(",") if p.strip()]
            if keys:
                cmds.append(f"xdotool key --delay {int(hold_ms)} " + " ".join(shlex.quote(k) for k in keys))
        if not cmds:
            return {"ok": True, "via": "shell", "ms": 0}
        rc, out = self.send_raw(" && ".join(cmds))
        return {"ok": rc == 0, "via": "shell", "error": out if rc != 0 else None, "ms": int((time.perf_counter() - t0) * 1000)}

    def close(self) -> None:
        with self._lock:
            if self._proc is None:
                return
            try:
                if self._proc.poll() is None and self._proc.stdin:
                    self._proc.stdin.write(b"exit\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=1.5)
            except Exception:
                pass
            try:
                if self._proc.poll() is None:
                    self._proc.kill()
            except Exception:
                pass
            self._proc = None


def build_key_backend(rfb_client, mode: str = "rfb"):
    mode_norm = (mode or "rfb").strip().lower()
    if mode_norm == "shell":
        cmd = os.environ.get("DESKPILOT_VNC_KEY_CMD", "").strip()
        if not cmd:
            raise ValueError("Set DESKPILOT_VNC_KEY_CMD when using --key-backend shell")
        return ShellKeyBackend(cmd)
    return rfb_client
