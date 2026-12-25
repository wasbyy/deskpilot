# MCP Setup Guide

DeskPilot ships a **zero-dependency stdio MCP server** (`deskpilot mcp`) that works with any MCP-compatible agent client.

## Install

```powershell
git clone https://github.com/your-org/deskpilot.git
cd deskpilot
pip install -e .
```

Requires **Windows 10/11** and **Python 3.10+**.

## Backends
- `--backend desktop` *(default)*: Windows multi-monitor tools (`desktop_*`).
- `--backend vnc`: isolated VNC/RFB virtual display tools (`vnc_*`).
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

### Environment Variables
| Variable | Default | Purpose |
|---|---|---|
| `DESKPILOT_DESKTOP_PORT` | `19890` | Localhost port for `desktop_daemon` |
| `DESKPILOT_VNC_DAEMON_PORT` | `19899` | Localhost port for `vnc_daemon` |
| `DESKPILOT_VNC_HOST` | `127.0.0.1` | Target VNC/RFB server host |
| `DESKPILOT_VNC_PORT` | `5999` | Target VNC/RFB server port |
| `DESKPILOT_VNC_KEY_BACKEND` | `rfb` | `rfb` (native KeyEvent) or `shell` |
| `DESKPILOT_VNC_KEY_CMD` | *(empty)* | Persistent shell command when using `shell` key backend |
| `DESKPILOT_CACHE_DIR` | `~/.deskpilot/desktop_cache` | Cache, icons, routes, token directory |
| `DESKPILOT_VNC_CACHE_DIR` | `~/.deskpilot/vnc_cache` | VNC cache directory |

## Security Notes
- Both daemons bind strictly to `127.0.0.1` and require a random per-run `X-Token` header stored in the local cache directory.
- Do not expose the daemon HTTP ports over a network interface.
