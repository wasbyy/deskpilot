# DeskPilot

**Fast, GPU-free Computer Use for AI agents** — multi-monitor Windows (native COM UI Automation, Monitor Fence, dirty-tile capture, bilingual RapidOCR, verified speculative batching) and isolated VNC/RFB virtual displays (`ZRLE`, `ContinuousUpdates`, `Fence`), exposed via a **zero-dependency MCP server** and CLI.

[Русская версия (README.ru.md)](README.ru.md) · [Architecture](docs/architecture.md) · [MCP Setup](docs/mcp-setup.md) · [Benchmarks](benchmarks/RESULTS.md)

---

## What's New in v0.2.0

1. **Native COM `CUIAutomation8` on a dedicated MTA thread:** replaces PowerShell subprocess IPC (`82 ms` tree walk) with cached `FindAllBuildCache` reads (**35.0 ms**, **2.34× faster**) and Win32 `EnumWindows` (**<1 ms**). Includes targeted `WM_GETOBJECT(OBJID_CLIENT)` wake-up for lazy Chromium/Electron/WebView2 trees, `TogglePattern`-first checkbox handling, `LegacyIAccessible.DoDefaultAction` / `BM_CLICK` cascade, and `PrintWindow(PW_RENDERFULLCONTENT)` capture for occluded windows without stealing focus.
2. **Bilingual RU+EN OCR in RAM + 3-layer grounding (`desktop_ground` / `vnc_ground`):** optional `rapidocr` 3.x + `openvino` (`eslav` `PP-OCRv5` mobile, dark-mode inversion, 2× cubic upscale on 96 DPI, homoglyph folding, incremental dirty-rect updates) drops `strict_CER` from **34.01%** (WinRT `en`) to **4.76%** and lifts text `Click-in-BBox` from **66.7%** to **100.0%**. Template-free icon detection (built-in MIT OpenCV morphological detector + optional external ONNX/OpenVINO YOLO via `DESKPILOT_ICON_MODEL`) adds edge-offset mini Set-of-Mark badges and 1:1/2× ruler zoom crops.
3. **Verified Speculative Batching + SQLite UI State Graph:** `batch` steps now accept `id`, `effect` (`readonly | reversible | irreversible`), `idempotent`, `pre`, `settle` (`mode: "auto"` with blinking-caret and taskbar filtering), and `post` guards. Irreversible actions write a `WAL` intent before dispatch, **never auto-retry** on ambiguous outcome (`UNKNOWN_COMMIT`), and return a compact `recovery_packet` (`dispatched`, `committed_prefix`, `violated_guard`, failure crop) on abort. Password/login windows automatically bypass route caching.
4. **Lossless VNC/RFB 3.8 upgrade:** adds `ZRLE (16)` (**87.7× compression** on a synthetic `1665×986` office frame: **74.8 KB** vs **6.57 MB** `Raw`), `ContinuousUpdates (-313)`, `Fence (-312)` (non-empty 4-byte payload), double-buffered `-223`/`-308` resize (zero black frames), read-only `get_frame_view()`, dirty-rect ring, `try/finally` modifier release, and `xclip` + `ctrl+v` Cyrillic typing support on the optional shell backend.
5. **Persistent lifecycle:** HTTP/1.1 keep-alive connection pooling plus Windows `ONLOGON` Scheduled Task helpers (`deskpilot daemon autostart-install`).

---

## Real Benchmarks (Intel Core Ultra 5 125H, No NVIDIA GPU)

See full methodology and raw outputs in [benchmarks/RESULTS.md](benchmarks/RESULTS.md).

### Live LLM A/B Test (Same Form, Same Fast Model)

| Metric | Naive step-by-step screenshots | **DeskPilot** (UIA + batch) | Difference |
|---|---:|---:|---:|
| **End-to-end wall time** | **287.6 s** (4m 48s) | **22.1 s** | **13.0× faster** |
| **Time inside test app** | **272.1 s** | **25.1 s** *(batch: **2.82 s**)* | **10.8× faster** |
| **Tool calls** | **64** | **5** *(3 task + 2 cleanup)* | **12.8× fewer** |
| **Screenshots sent to LLM** | **15** | **0** | **−100%** |

### v0.2 Verification Suite (`benchmarks/run_v2_verification.py`)

| Check | v0.1 / Baseline | **v0.2** | Result |
|---|---:|---:|---|
| UIA window list (`EnumWindows`) | ~430 ms (UIA root walk) | **<1 ms** | Instant scoping |
| UIA tree read (form controls) | 82.0 ms (PS1 `TreeWalker`) | **35.0 ms** (COM `MTA`) | **2.34× faster** |
| Form batch overhead (excl. 1.2 s timer) | 785 ms (7 steps) | **439 ms** (8 steps) | **1.79× lower overhead** |
| OCR `strict_CER` / `Click-in-BBox` (RU+EN, 96/175%, dark/light) | 34.01% / 66.7% (`WinRT en`) | **4.76% / 100.0%** (`RapidOCR OV`) | **7.1× fewer errors** |
| Icon hit rate (without templates) | Manual template only | **100.0%** (`icon_cv`) | Zero template setup |
| Mock RFB `1665×986` full frame | 6,566,776 B (`Raw`) | **74,850 B** (`ZRLE`) | **87.7× smaller** |
| Speculative modal guard / irreversible no-retry | Blind batch | **10/10 blocked / 0 false retries** | Safe failure stop |

> **Honest scope note:** On pure web tasks, direct browser/DOM MCPs remain faster (in our comparison: **2m 08s** browser MCP vs **2m 50s** DeskPilot GUI). Use browser MCPs for websites; use DeskPilot for **native Windows apps**, closed canvases/Electron, and **isolated VNC desktops**. Also note that `RapidOCR` trades speed (**~183–203 ms** per crop on CPU) for high multilingual accuracy; set `DESKPILOT_OCR_BACKEND=winrt` if you need ~19 ms English-only crops. On OpenVINO vs ONNXRuntime CPU (`eslav` `PP-OCRv5` 1× crop): **183.0 ms** vs **993.1 ms** (**5.4× faster** with OpenVINO).

---

## 60-Second Quickstart

**Requirements:** Windows 10/11, Python 3.10+ (tested on Python 3.13.2 AMD64).

```powershell
git clone https://github.com/wasbyy/deskpilot.git
cd deskpilot

# Base install (native COM UIA, WinRT OCR fallback, OpenCV icons, ZRLE VNC, MCP)
pip install -e .

# Recommended: adds bilingual RU+EN RapidOCR + OpenVINO runtime
pip install -e ".[vision]"
```

### Connect to any MCP client (Claude Desktop, Cursor, Antigravity, Windsurf)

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

Use `--backend both` to expose both Windows desktop (`desktop_*`) and isolated VNC (`vnc_*`) tools. All env vars and autostart commands are in [docs/mcp-setup.md](docs/mcp-setup.md).

### Quick CLI examples

```powershell
# Pin agent to the right display and inspect interactive controls without screenshots
deskpilot desktop screens
deskpilot desktop scope --display right
deskpilot desktop tree --window "Notepad"

# 3-layer grounding (UIA + bilingual OCR + icon boxes + optional mini SoM & ruler zoom)
deskpilot desktop ground --window "MyApp"

# Run a verified speculative batch (pre/post guards + WAL + recovery_packet)
deskpilot desktop batch --file examples/batch_form_example.json

# Optional: start desktop daemon automatically on Windows logon (eliminates ~1.1 s cold start)
deskpilot daemon autostart-install --mode desktop
```

---

## Tool Overview

**Windows Desktop (`desktop_*`):** `desktop_screens`, `desktop_set_scope`, `desktop_windows`, `desktop_tree`, `desktop_click_element`, `desktop_set_value`, `desktop_ocr`, `desktop_ground`, `desktop_diff_crop`, `desktop_click_text`, `desktop_wait`, `desktop_icon`, `desktop_input`, `desktop_route`, `desktop_batch`.

**Isolated VNC / RFB (`vnc_*`):** `vnc_status`, `vnc_ocr`, `vnc_ground`, `vnc_diff_crop`, `vnc_click_text`, `vnc_wait`, `vnc_icon`, `vnc_input`, `vnc_route`, `vnc_batch`.

See [examples/skill_template.md](examples/skill_template.md) for a ready-to-paste agent routing prompt.

---

## Development, Tests & License Purity

```powershell
pytest -v
ruff check src tests benchmarks
python benchmarks/run_v2_verification.py
```

Both daemons bind exclusively to `127.0.0.1` and authenticate requests with a random per-run `X-Token`. This repository contains **MIT-licensed code only** (no bundled AGPL model weights). You may optionally point `DESKPILOT_ICON_MODEL` at your own ONNX/OpenVINO UI detector.

## License

[MIT](LICENSE)
