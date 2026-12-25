"""End-to-end stdio JSON-RPC test for the zero-dependency DeskPilot MCP server."""

from __future__ import annotations

import json
import subprocess
import sys


def _rpc(proc: subprocess.Popen[str], obj: dict) -> dict | None:
    assert proc.stdin and proc.stdout
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()
    if "id" not in obj:
        return None
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout unexpectedly"
    return json.loads(line)


def test_mcp_stdio_protocol():
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "deskpilot", "mcp", "--backend", "both"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    try:
        init_res = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        assert init_res is not None
        assert init_res["result"]["serverInfo"]["name"] == "deskpilot"

        _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        list_res = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert list_res is not None
        names = {t["name"] for t in list_res["result"]["tools"]}
        assert {"desktop_screens", "desktop_tree", "desktop_batch", "vnc_status", "vnc_batch"}.issubset(names)

        call_res = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "desktop_screens", "arguments": {}}})
        assert call_res is not None
        assert call_res["result"]["isError"] is False
        payload = json.loads(call_res["result"]["content"][0]["text"])
        assert payload["ok"] is True
        assert len(payload["screens"]) >= 1
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=5)
        # Cleanly stop the auto-started desktop daemon
        subprocess.run([sys.executable, "-X", "utf8", "-m", "deskpilot", "daemon", "stop", "--mode", "desktop"], check=False)
