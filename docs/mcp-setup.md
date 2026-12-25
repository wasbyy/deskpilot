# MCP Setup Guide

DeskPilot ships a **zero-dependency stdio MCP server** (`deskpilot mcp`) that works with any MCP-compatible agent client.

## Install

```powershell
git clone https://github.com/wasbyy/deskpilot.git
cd deskpilot

# Base install (native COM UIA, WinRT fallback OCR, OpenCV icon detection, ZRLE VNC, MCP)
pip install -e .

# Recommended: bilingual RU+EN RapidOCR + OpenVINO runtime
pip install -e ".[vision]"
```

Requires **Windows 10/11** and **Python 3.10+** (verified on Python 3.13.2 AMD64). Do **not** install `onnxruntime-directml` and `onnxruntime-openvino` into the same environment (they overwrite the shared `onnxruntime` namespace).

## Backends
- `--backend desktop` *(default)*: Windows multi-monitor tools (`desktop_*`, incl. `desktop_ground`).
- `--backend vnc`: isolated VNC/RFB virtual display tools (`vnc_*`, incl. `vnc_ground`).
- `--backend both`: exposes both sets in one MCP server.

## Configuration Examples

### Generic MCP JSON (Claude Desktop / Cursor / Antigravity / Windsurf)

```json
{
  "mcpServers": {
    "deskpilot": {
      "command": "deskpilot",
      "args": ["mcp", "--backend", "desktop"]
    }
  }
}
```

To enable both Windows desktop and a local VNC virtual display on `127.0.0.1:5999`:

```json
{
  "mcpServers": {
    "deskpilot": {
      "command": "deskpilot",
      "args": ["mcp", "--backend", "both", "--vnc-host", "127.0.0.1", "--vnc-port", "5999"]
    }
  }
}
```

### Claude Code CLI

```powershell
claude mcp add deskpilot -- deskpilot mcp --backend desktop
```

### Optional Windows Logon Autostart

Eliminates daemon cold-start latency (~1.1 s) from ephemeral shell commands:

```powershell
deskpilot daemon autostart-install --mode desktop
deskpilot daemon autostart-status --mode desktop
deskpilot daemon autostart-remove --mode desktop
```

### Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `DESKPILOT_DESKTOP_PORT` | `19890` | Localhost port for `desktop_daemon` |
| `DESKPILOT_VNC_DAEMON_PORT` | `19899` | Localhost port for `vnc_daemon` |
| `DESKPILOT_UIA_BACKEND` | `com` | `com` (native `CUIAutomation8` MTA) or `ps1` (rollback fallback) |
| `DESKPILOT_OCR_BACKEND` | `auto` | `auto`, `rapidocr`, or `winrt` |
| `DESKPILOT_OCR_ENGINE` | `openvino` | `openvino` or `onnxruntime` for RapidOCR |
| `DESKPILOT_OCR_REC_LANG` | `eslav` | `eslav` (RU/UK/BE+EN) or `cyrillic` |
| `DESKPILOT_ICON_MODEL` | *(empty)* | Optional path to external ONNX/OpenVINO YOLO UI detector |
| `DESKPILOT_VNC_HOST` | `127.0.0.1` | Target VNC/RFB server host |
| `DESKPILOT_VNC_PORT` | `5999` | Target VNC/RFB server port |
| `DESKPILOT_VNC_ZRLE` | `1` | Enable lossless `ZRLE (16)` encoding (`0` to rollback to Raw) |
| `DESKPILOT_VNC_CONTINUOUS` | `1` | Enable `ContinuousUpdates (-313)` push mode |
| `DESKPILOT_VNC_FENCE` | `1` | Enable `Fence (-312)` TCP stream barrier |
| `DESKPILOT_VNC_KEY_BACKEND` | `rfb` | `rfb` (native KeyEvent) or `shell` |
| `DESKPILOT_VNC_KEY_CMD` | *(empty)* | Persistent shell command when using `shell` key backend |
| `DESKPILOT_CACHE_DIR` | `~/.deskpilot/desktop_cache` | Cache, icons, SQLite graph, WAL, token directory |
| `DESKPILOT_VNC_CACHE_DIR` | `~/.deskpilot/vnc_cache` | VNC cache directory |

## Security Notes
- Both daemons bind strictly to `127.0.0.1` and require a random per-run `X-Token` header stored in the local cache directory.
- Do not expose daemon HTTP ports over a network interface.
- Password/login windows automatically bypass `UIStateGraph` route caching.
