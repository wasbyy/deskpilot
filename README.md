# DeskPilot

**Fast, GPU-free Computer Use for AI agents** — multi-monitor Windows (UI Automation + Monitor Fence + Human-Interrupt Guard) and isolated VNC virtual displays, exposed via a **zero-dependency MCP server** and CLI.

[Русская версия (README.ru.md)](README.ru.md) · [Architecture](docs/architecture.md) · [MCP Setup](docs/mcp-setup.md) · [Benchmarks](benchmarks/RESULTS.md)

---

## Why DeskPilot?

Most open-source computer-use wrappers break down on real workstations: they confuse mixed-DPI multi-monitor coordinates, fight you for the mouse cursor, pay cold-start overhead on every click, and burn seconds sending full screenshots to an LLM for every button press.

DeskPilot fixes those four bottlenecks on **CPU-only laptops** (zero PyTorch, zero CUDA):

1. **Multi-monitor aware with Monitor Fence:** sorts monitors left-to-right (`left`, `center`, `right`, `primary`), handles mixed DPI scaling (e.g., 175% + 100%) and negative X origins, ignores each monitor's own taskbar height during diffs, and **blocks clicks outside the pinned monitor**.
2. **Coexists with a human user:** prefers cursor-free Windows UI Automation patterns (`Invoke`, `Toggle`, `Select`, `Value`), waits briefly when you are actively moving the mouse elsewhere, and **immediately aborts a batch (`USER_INTERRUPTED`)** if you grab the cursor.
3. **One tool call instead of ten:** persistent background daemons keep OCR and UI Automation warm, cache template icons and self-healing routes (`UIA -> icon -> OCR -> relative coords`), and execute multi-step **batches** in a single model turn.
4. **Two independent modes in one package:** native Windows desktop control (`desktop_*`) **and** isolated VNC/RFB virtual displays (`vnc_*`, connects with `shared=1`, handles dynamic resize, never touches your host mouse or focus).

---

## Real Benchmarks (Same Form, Same Fast Model)

Measured on an Intel Core Ultra 5 125H laptop (**no NVIDIA GPU**, 3 mixed-DPI monitors). See full methodology in [benchmarks/RESULTS.md](benchmarks/RESULTS.md).

| Metric | Naive step-by-step screenshots | **DeskPilot** (UIA + batch) | Difference |
|---|---:|---:|---:|
| **End-to-end wall time** | **287.6 s** (4m 48s) | **22.1 s** | **13.0× faster** |
| **Time inside test app** | **272.1 s** | **25.1 s** *(batch: **2.82 s**)* | **10.8× faster** |
| **Tool calls** | **64** | **5** *(3 task + 2 cleanup)* | **12.8× fewer** |
| **Screenshots sent to LLM** | **15** | **0** | **−100%** |

**Primitive medians (1080×1920):** warm OCR **117 ms** (vs 423 ms cold, **3.62×**), diff-crop **49 ms** (vs 82 ms cold, **1.67×**), UIA tree read **82 ms**, icon template match **140 ms**, 7-step native form batch (including 1.2 s async app delay) **1.99 s**.  
**VNC / RFB RAM buffer (1280×720 mock):** frame read **0.63 ms**, tile diff-crop **5.03 ms**.

> **Honest scope note:** On pure web tasks, direct browser/DOM MCPs remain faster and avoid OCR typos (in our comparison: **2m 08s** browser MCP vs **2m 50s** DeskPilot GUI). Use browser MCPs for websites; use DeskPilot for **native Windows apps** and **isolated VNC desktops**.

---

## 60-Second Quickstart

**Requirements:** Windows 10/11, Python 3.10+.

```powershell
git clone https://github.com/your-org/deskpilot.git
cd deskpilot
pip install -e .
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

Use `--backend both` to expose both Windows desktop (`desktop_*`) and isolated VNC (`vnc_*`) tools. More options in [docs/mcp-setup.md](docs/mcp-setup.md).

### Quick CLI example

```powershell
# Inspect monitors and pin agent to the right display
deskpilot desktop screens
deskpilot desktop scope --display right

# Read interactive controls without taking a screenshot
deskpilot desktop tree --window "Notepad"

# Run a 7-step form + async wait + icon click in a single call
deskpilot desktop batch --file examples/batch_form_example.json
```

---

## Tool Overview

**Windows Desktop (`desktop_*`):** `desktop_screens`, `desktop_set_scope`, `desktop_windows`, `desktop_tree`, `desktop_click_element`, `desktop_set_value`, `desktop_ocr`, `desktop_diff_crop`, `desktop_click_text`, `desktop_wait`, `desktop_icon`, `desktop_input`, `desktop_route`, `desktop_batch`.

**Isolated VNC / RFB (`vnc_*`):** `vnc_status`, `vnc_ocr`, `vnc_diff_crop`, `vnc_click_text`, `vnc_wait`, `vnc_icon`, `vnc_input`, `vnc_route`, `vnc_batch`.

See [examples/skill_template.md](examples/skill_template.md) for a ready-to-paste agent routing prompt.

---

## Development & Tests

```powershell
pytest -v
ruff check src tests benchmarks
```

Both daemons bind exclusively to `127.0.0.1` and authenticate requests with a random per-run `X-Token`.

## License

[MIT](LICENSE)
