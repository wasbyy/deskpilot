<p align="center">
  <img src="docs/assets/banner.jpg" alt="DeskPilot — Fast, GPU-Free Computer Use for AI Agents" width="100%">
</p>

<p align="center">
  <a href="https://github.com/wasbyy/deskpilot/actions/workflows/ci.yml"><img src="https://github.com/wasbyy/deskpilot/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/MCP-stdio%20%2F%20zero--deps-10B981" alt="MCP Native">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
</p>

<p align="center">
  <b>Fast, GPU-free Computer Use for AI agents</b> — pin an agent to one monitor while you keep working on the others, or drive an isolated VNC desktop without touching your mouse.
</p>

<p align="center">
  <a href="README.ru.md">Русская версия</a> ·
  <a href="#60-second-quickstart">Quickstart</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/mcp-setup.md">MCP Setup</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

---

## The Problem DeskPilot Solves

Most computer-use scripts break down on real workstations: they fight you for the mouse cursor, miscalculate coordinates across mixed-DPI monitors (e.g. `175%` + `100%`), burn seconds sending full screenshots to an LLM for every click, and blindly repeat dangerous buttons when an app lags.

DeskPilot fixes this on a **regular laptop without an NVIDIA GPU** (no PyTorch, no CUDA, no heavy local VLM):

| Capability | What it means in practice |
|---|---|
| **Monitor Fence & Human-Interrupt Guard** | Pin the agent to one monitor (`left` / `center` / `right`) while you work on the rest. Out-of-bounds clicks are blocked, and physical batches abort immediately (`USER_INTERRUPTED`) if you move the mouse. |
| **Native Windows Control First** | Reads interactive controls directly via Windows UI Automation (**35 ms**, **0 screenshots**) and clicks/types via native patterns without moving your cursor. Wakes up lazy Chromium/Electron trees automatically and captures occluded windows without stealing focus. |
| **Smart Vision When There Is No UI Tree** | For closed canvases and remote desktops: bilingual EN+RU OCR in RAM (`RapidOCR` + `OpenVINO`), template-free icon detection, and a 3-layer `ground` tool with edge-offset mini badges and coordinate rulers. |
| **Verified Batches Instead of 10 Round-Trips** | Runs multi-step UI sequences in one tool call with fast local `pre`/`post` checks, adaptive settle waiting, a write-ahead log (`WAL`) that **never auto-retries irreversible actions**, and a compact `recovery_packet` on failure. |
| **Isolated VNC / RFB Virtual Displays** | Connects to any VNC desktop with `shared=1` (never kicks your viewer), compresses frames **87.7×** losslessly (`ZRLE`), pushes updates without polling, and never touches your host cursor. |

---

## How It Works

```mermaid
flowchart LR
    LLM["AI Agent (Claude / Cursor / Codex / custom)"]
    MCP["DeskPilot MCP / CLI"]
    W1["Native Windows Apps\nCOM UIA (35 ms) · 0 screenshots"]
    W2["Canvases & Electron\nBilingual OCR + Icon Grounding"]
    W3["Isolated VNC Desktop\nZRLE (87.7×) · Push Updates"]
    SAFE["Speculative Batch Engine\npre/post guards · WAL · SQLite Graph"]

    LLM --> MCP --> SAFE
    SAFE --> W1
    SAFE --> W2
    SAFE --> W3
```

### 3-Layer Grounding Demo (`desktop_ground` / `vnc_ground`)

When an app exposes no accessibility tree, `ground` combines bilingual OCR, template-free icon detection, and non-occluding mini badges placed outside small icons — with an absolute coordinate ruler for exact fallback:

<p align="center">
  <img src="docs/assets/ground_demo.png" alt="DeskPilot 3-layer grounding with coordinate ruler and non-occluding mini icon badges" width="88%">
</p>

---

## Benchmarks

Measured locally on an **Intel Core Ultra 5 125H** laptop (**no NVIDIA GPU**, 3 mixed-DPI monitors `175% / 175% / 100%`, Python 3.13.2). Full methodology and raw JSON outputs live in [benchmarks/RESULTS.md](benchmarks/RESULTS.md).

<p align="center">
  <img src="docs/assets/benchmark_chart.png" alt="DeskPilot v0.2 Benchmarks Chart" width="100%">
</p>

| Check | Baseline | **DeskPilot v0.2** | Result |
|---|---:|---:|---|
| **Live LLM form task** *(same fast model)* | 287.6 s *(64 calls, 15 screenshots)* | **22.1 s** *(5 calls, 0 screenshots)* | **13.0× faster** *(4–6× even on 1 undisturbed monitor)* |
| **Windows UIA tree read** | 82.0 ms *(v0.1 PowerShell)* | **35.0 ms** *(COM MTA)* | **2.34× faster** (`<1 ms` window list) |
| **Form batch overhead** *(excl. 1.2 s app timer)* | 785 ms *(7 steps)* | **439 ms** *(8 steps)* | **1.79× lower overhead** |
| **OCR smoke suite** *(RU+EN, 96/175%, dark/light)* | 34.01% CER / 66.7% BBox *(WinRT en)* | **4.76% CER / 100.0% BBox** *(RapidOCR OV)* | **7.1× fewer errors** *(100% icon hit)* |
| **20-card RU+EN vision suite** *(100 lines, 40 icons)* | 47.73% CER *(WinRT en)* / 25.44% *(ru)* | **1.98% CER / 100% BBox / 100% icons** | **166 ms p50** *(2.92% on live dark canvas)* |
| **5-phase live workbench** *(modal, occluded, shift, canvas)* | Fragile blind clicks | **All 5 phases passed (`100%`)** | Zero fence violations |
| **VNC `1665×986` full frame** *(mock RFB)* | 6.57 MB *(Raw)* | **74.8 KB** *(ZRLE lossless)* | **87.7× smaller** |
| **Mid-batch stress test** *(modal / irreversible)* | Blind batch | **10/10 blocked / 0 false retries** | Safe failure stop |

> **Honest trade-offs:**
> - **Websites:** use a browser/DOM MCP for web pages — in our comparison, direct browser control was faster (**2m 08s** vs **2m 50s** GUI). DeskPilot is built for **native Windows apps**, closed canvases/Electron, and **isolated VNC desktops**.
> - **OCR speed vs accuracy:** `RapidOCR` takes ~**183–203 ms** per crop on CPU (5.4× faster on OpenVINO than ONNXRuntime's 993 ms) in exchange for accurate bilingual Russian+English reading; set `DESKPILOT_OCR_BACKEND=winrt` if you want ~19 ms English-only checks.

---

## 60-Second Quickstart

**Requirements:** Windows 10/11, Python 3.10+.

```powershell
git clone https://github.com/wasbyy/deskpilot.git
cd deskpilot

# Base install (native COM UIA, WinRT OCR fallback, OpenCV icons, ZRLE VNC, MCP)
pip install -e .

# Recommended: adds bilingual RU+EN RapidOCR + OpenVINO runtime
pip install -e ".[vision]"
```

### Connect to Any MCP Client (Claude Desktop, Cursor, Antigravity, Windsurf)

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

Use `--backend both` to expose both Windows desktop (`desktop_*`) and isolated VNC (`vnc_*`) tools. See [docs/mcp-setup.md](docs/mcp-setup.md) for all environment variables and `ONLOGON` autostart setup.

### Quick CLI Examples

```powershell
# Pin agent to the right display and read controls without screenshots
deskpilot desktop screens
deskpilot desktop scope --display right
deskpilot desktop tree --window "Notepad"

# 3-layer grounding for closed canvases / Electron apps
deskpilot desktop ground --window "MyApp"

# Run a verified speculative batch with pre/post guards and WAL protection
deskpilot desktop batch --file examples/batch_form_example.json

# Optional: eliminate cold start by launching the daemon at Windows logon
deskpilot daemon autostart-install --mode desktop
```

---

## MCP Tools

- **Windows Desktop (`desktop_*`):** `desktop_screens`, `desktop_set_scope`, `desktop_windows`, `desktop_tree`, `desktop_click_element`, `desktop_set_value`, `desktop_ocr`, `desktop_ground`, `desktop_diff_crop`, `desktop_click_text`, `desktop_wait`, `desktop_icon`, `desktop_input`, `desktop_route`, `desktop_batch`.
- **Isolated VNC / RFB (`vnc_*`):** `vnc_status`, `vnc_ocr`, `vnc_ground`, `vnc_diff_crop`, `vnc_click_text`, `vnc_wait`, `vnc_icon`, `vnc_input`, `vnc_route`, `vnc_batch`.

Ready-to-paste agent routing prompt: [examples/skill_template.md](examples/skill_template.md).

---

## Security, Tests & License

- Both daemons bind strictly to `127.0.0.1` with a random per-run `X-Token`.
- Password and login windows automatically bypass route caching.
- **Pure MIT codebase** — no bundled AGPL weights (external ONNX/OpenVINO icon detectors are optional via `DESKPILOT_ICON_MODEL`).

```powershell
pytest -v
ruff check src tests benchmarks
python benchmarks/run_v2_verification.py
```

See [CHANGELOG.md](CHANGELOG.md) for release notes. Licensed under [MIT](LICENSE).
