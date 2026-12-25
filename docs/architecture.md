# DeskPilot Architecture

DeskPilot is designed around one constraint: **real-world latency in Computer Use comes from model round-trips, cold process startups, full-screen image encoding, and fighting the user for one cursor** — not from missing a larger local GPU model.

## Two Independent Backends

```
AI Agent (Claude Code / Codex / Cursor / Antigravity / custom)
                │
                ▼  MCP stdio (JSON-RPC 2.0, zero extra deps) or CLI
        ┌───────┴────────┐
        │  DaemonClient  │  (HTTP 127.0.0.1 + random X-Token)
        └───┬────────┬───┘
            │        │
            ▼        ▼
  desktop_daemon   vnc_daemon
  (port 19890)     (port 19899)
```

### 1. Windows Multi-Monitor Daemon (`desktop_daemon.py`)
- **Monitor Fence (`scope`):** sorts monitors left-to-right and assigns `left` / `center` / `right` / `primary`. When pinned to one monitor, window lists, OCR, diff-crops, and waits are restricted to that display's bounds (using each monitor's own taskbar height), and any click outside the fence returns `OUT_OF_MONITOR_SCOPE`.
- **Per-Monitor DPI Aware v2:** handles mixed scaling (e.g., 175% + 175% + 100%) and negative X origins without coordinate drift.
- **Persistent UI Automation Worker (`uia_worker.ps1`):** keeps UIA assemblies warm and walks only interactive nodes with depth/node/time budgets. Prefers `InvokePattern`, `SelectionItemPattern`, `TogglePattern`, and `ValuePattern` (zero cursor hijack) before falling back to `SendInput`.
- **Persistent WinRT OCR Worker (`ocr_worker.ps1`):** keeps Windows OCR engines loaded in memory (no cold runtime load per call). Uses unique temporary PNG paths encoded at compression level 1 to avoid WinRT file locks.
- **Human-Interrupt Guard:** tracks expected cursor coordinates after physical moves inside a batch; if the user moves the mouse beyond `interrupt_px` (default 80 px), execution aborts immediately with `USER_INTERRUPTED`.
- **Self-Healing Route Cache:** stores targets with fallback order `UIA query -> template icon -> OCR regex -> window-relative norm_xy -> last_xy`.

### 2. Isolated VNC / RFB Virtual Display Daemon (`vnc_daemon.py`)
- **Persistent RFB 3.8 Client (`rfb_client.py`):** connects with `shared=1` so any interactive viewer can stay attached. Decodes `Raw`, `CopyRect`, `DesktopSize (-223)`, and `ExtendedDesktopSize (-308)` (only resetting the framebuffer when dimensions actually change).
- **Zero-Host-Interference Input:** pointer events go over RFB directly; keyboard defaults to native RFB `KeyEvent` (message type 4), with an optional pluggable shell bridge via `DESKPILOT_VNC_KEY_CMD`.
- **Screen-Jump Guard:** optional `abort_on_screen_jump` stops a batch and saves a ruled diff-crop if more than a threshold fraction of the screen changed unexpectedly before the next action.
- **Neutral & Portable:** works against any local or tunneled VNC/RFB server exposing a virtual desktop (headless containers, VMs, isolated remote desktops).

## Why No Local VLM?
Many laptops have no discrete NVIDIA GPU. DeskPilot runs smoothly on CPU-only machines (zero PyTorch/CUDA requirement) by combining native OS accessibility trees, built-in Windows OCR, vectorized NumPy tile diffing, and OpenCV template matching — leaving high-level planning to whichever LLM drives the agent.
