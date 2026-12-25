# DeskPilot Architecture (v0.2)

DeskPilot targets real developer workstations **without discrete NVIDIA GPUs** (no PyTorch/CUDA requirement). It splits Computer Use into three concrete execution tracks behind one MCP stdio server and CLI:

```
AI Agent (Claude Code / Codex / Cursor / Antigravity / custom)
                │
                ▼  MCP stdio (JSON-RPC 2.0, zero extra deps) or CLI
        ┌───────┴────────┐
        │  DaemonClient  │  (HTTP/1.1 keep-alive 127.0.0.1 + random X-Token)
        └───┬────────┬───┘
            │        │
            ▼        ▼
  desktop_daemon   vnc_daemon
  (port 19890)     (port 19899)
   ├─ Speculative batch engine (pre/post, adaptive settle, WAL, recovery_packet)
   ├─ SQLite WAL UIStateGraph (privacy-safe signatures, STALE quarantine)
   ├─ RAM OCR (RapidOCR eslav PP-OCRv5 / OpenVINO, WinRT fallback)
   └─ Icon detector (MIT OpenCV proposal + optional external OpenVINO YOLO)
```

## Three Operating Tracks

### Track 1 — Native Windows Controls (`desktop_daemon.py` + `uia_worker.py`)
- **Monitor Fence & Per-Monitor DPI Aware v2:** sorts monitors left-to-right (`left` / `center` / `right` / `primary`), handles mixed DPI scaling (e.g., 175% + 175% + 100%) and negative X origins, masks each display's taskbar height, and blocks out-of-fence clicks with `OUT_OF_MONITOR_SCOPE`.
- **Native COM `CUIAutomation8` on an MTA thread:** sets `sys.coinit_flags = 0` before importing `comtypes` (required by Microsoft Learn for UIA event handling). Top-level windows are listed in `<1 ms` via Win32 `EnumWindows`; element trees are fetched in one cross-process RPC via `FindAllBuildCache` (**35 ms** median vs **82 ms** in v0.1 PowerShell).
- **Cursor-free Input Cascade:** `TogglePattern` first for checkboxes, then `InvokePattern` / `SelectionItemPattern` / `ValuePattern` / `LegacyIAccessible.DoDefaultAction` / `PostMessage(BM_CLICK)` before falling back to `SendInput` under the `interrupt_px` guard.
- **Persistent Lifecycle:** optional Windows `ONLOGON` Scheduled Task (`pythonw.exe`, interactive session) removes the ~1.1 s cold start from ephemeral agent shells.

### Track 2 — Closed Canvases, Electron & WebView2
- **Targeted Accessibility Wake-up:** sends `SendMessageTimeout(WM_GETOBJECT, 0, OBJID_CLIENT)` only to `Chrome_RenderWidgetHostHWND` children when an Electron/Chromium window exposes `<=1` interactive node, avoiding the global `SPI_SETSCREENREADER` flag.
- **Occluded Window Capture:** `PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT)` reads background windows without raising focus (falling back to `BitBlt` when DWM returns a blank surface).
- **Dirty-Tile Tracking (`win_capture.py`):** 64×64 NumPy tile diffs ignore taskbar strips and thin blinking text carets (`<= 8×48 px`) so settle loops exit as soon as real UI redraw completes.
- **Bilingual RAM OCR & 3-Layer Grounding (`/ground`):** `RapidOCR` 3.x (`eslav_PP-OCRv5_rec_mobile` on OpenVINO CPU, `use_cls=False`) runs directly on NumPy arrays with dark-mode inversion, 2× cubic upscale on 96 DPI crops, homoglyph folding during regex matching, and incremental union-rect updates. Combined with template-free icon boxes (OpenCV gradient contours with text-center/IoU suppression, or optional external ONNX/OpenVINO detector via `DESKPILOT_ICON_MODEL`), `/ground` emits a unified JSON index, edge-offset mini SoM marks (icons only), and optional 1:1/2× ruler zoom crops.

### Track 3 — Isolated VNC / RFB 3.8 Virtual Displays (`vnc_daemon.py` + `rfb_client.py`)
- **Lossless `ZRLE (16)` + `ContinuousUpdates (-313)`:** implements all RFC 6143 §7.7.8 subencodings (`0`, `1`, `2..16`, `128`, `130..255`) using stdlib `zlib` and NumPy vectorization (**87.7× compression** on a synthetic `1665×986` office frame). Continuous push mode eliminates 30 ms polling round-trips.
- **`Fence (-312)` Scope:** always sends a non-empty 4-byte payload (mitigating historical CVE-2017-7393). Note that RFB `Fence` guarantees ordering inside the RFB/TCP stream only — it does **not** prove remote X11 or nested thin-client rendering has finished, so DeskPilot combines `Fence` with its dirty-rect ring buffer and adaptive settle window.
- **Atomic Resize & Input Safety:** `-223` and `-308` (`ExtendedDesktopSize`) validate `reason`/`status` and keep the previous frame visible until the new size arrives (no black frames). `send_key()` releases all held modifiers inside `finally:`. Optional shell backend uses `xclip -selection clipboard` + `ctrl+v` for non-ASCII/Cyrillic strings when `xclip` is available.

## Verified Speculative Batching & SQLite State Graph
- **`speculative.py`:** every batch step may declare `id`, `effect` (`readonly | reversible | irreversible`), `idempotent`, `retry.max`, `pre`, `settle`, and `post`. Irreversible steps write `INTENT` to the SQLite WAL before dispatch and **never auto-retry** after `dispatched=True`. Aborts return a structured `recovery_packet` (`status`, `failed_step.dispatched`, `violated_guard`, `committed_prefix`, `remaining_ids`, `env`, ruled failure crop) alongside v0.1 fields.
- **`state_graph.py`:** stores `states`, `edges`, and `wal_intents` in SQLite (`journal_mode=WAL`). Windows signatures hash class, digit-masked title, and sorted control roles/IDs (never typed text); VNC signatures use taskbar-masked 64-bit `dHash` plus top anchor OCR tokens. Two consecutive failures quarantine an edge as `STALE`. Password/login screens (`is_password=True` or login/payment titles) automatically disable caching.

## License Purity
This repository ships **MIT-licensed code only**. No third-party AGPL model weights (such as `OmniParser` `icon_detect/model.pt`) are bundled. Users who want neural icon detection can supply their own ONNX/OpenVINO model path via `DESKPILOT_ICON_MODEL`.
