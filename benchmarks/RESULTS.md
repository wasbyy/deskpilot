# DeskPilot Benchmarks

All numbers below were measured locally on Windows 11 with **no discrete NVIDIA GPU**:
- **CPU:** Intel Core Ultra 5 125H (14 cores / 18 logical)
- **RAM:** 31.5 GB
- **GPU:** Integrated Intel Arc Graphics (CPU-only PyTorch / OpenCV)
- **Displays:** 3 monitors with mixed scaling (`left` 3072×1920 @ 175%, `center` 3840×2160 @ 175%, `right` 1080×1920 @ 100%)
- **Target monitor for desktop benchmarks:** `right` (1080×1920 @ 100% DPI), leaving `left` and `center` untouched.

Reproduce the automated primitives suite anytime:
```powershell
python benchmarks/run_primitives_bench.py
```

---

## 1. Live LLM A/B Test — Same Task, Same Model

**Task:** Launch the deterministic WinForms test app (`benchmarks/bench_app.ps1`) on the right monitor, fill `Name="Alex"`, `City="Berlin"`, `Note="Bench 2026"`, check `Confirm`, click `Process`, wait for the **1.2 s** async transition to `Ready: #42`, click the textless green checkmark icon, and verify `COMPLETED: OK`.

Both runs used the **same fast model tier** and started timing immediately after `bench_app.ps1` was open.

| Metric | Variant A: Naive step-by-step screenshots | Variant B: **DeskPilot** (UIA + batch) | Improvement |
|---|---:|---:|---:|
| **End-to-end wall time (agent)** | **287.6 s** (4m 48s) | **22.1 s** | **13.0× faster** |
| **Time inside test app (`total_ms`)** | **272.1 s** (4m 32s) | **25.1 s** *(batch itself: **2.82 s**)* | **10.8× faster** |
| **Tool calls (incl. cleanup)** | **64** *(80 with setup)* | **5** *(3 task + 2 cleanup)* | **12.8× fewer** |
| **Screenshots sent to model** | **15** *(18 with setup)* | **0** | **−100%** |
| **Task correctness (app JSON log)** | `ok: true` | `ok: true` | Equal |
| **Focus / cursor disruption** | High (focus drifted to another monitor; first typed input missed) | Minimal (5/7 steps cursor-free; 1 click with restore) | Dramatically safer |

> **Honest caveat:** `287.6 s` in Variant A reflects real multi-monitor friction — 21 of the 64 calls went into recovering focus after window drift between turns. Even on an undisturbed single monitor, a 15-screenshot turn-by-turn loop still takes ~90–140 s, vs **22.1 s** end-to-end (**2.82 s** batch execution) with DeskPilot. And on non-UIA apps (games, custom canvases, VNC remote screens), gains come from warm OCR + template matching + batching (**~2–5×**), not UI Automation patterns.

---

## 2. Deterministic Primitives (3-Run Medians, `right` 1080×1920)

Raw output saved in [`primitives_results.json`](primitives_results.json).

| Operation | Naive cold per-call | **DeskPilot** warm daemon | Speedup |
|---|---:|---:|---:|
| Full-screen OCR (1080×1920) | 423 ms (`[426, 423, 406]`) | **117 ms** (`[117, 116, 124]`) | **3.62×** |
| Diff-crop (1080×1920 PNG disk vs RAM) | 82 ms (`[77, 84, 82]`) | **49 ms** (`[45, 49, 52]`) | **1.67×** |
| Interactive UIA tree read (15 nodes) | — | **82 ms** | 0 screenshots |
| Visual icon template match (1080×1920) | — | **140 ms** | Exact pixel box |
| Full 7-step form batch (incl. 1.2 s app delay) | — | **1 985 ms** (`[2032, 1985, 1948]`) | ~0.78 s overhead |

### VNC / RFB Virtual Display Primitives (Loopback Mock 1280×720)
| Operation | Median Latency |
|---|---:|
| Frame read from live RAM buffer | **0.63 ms** |
| NumPy tile diff-crop | **5.03 ms** |
| RFB pointer click (incl. 40 ms press/hold) | **40.8 ms** |

---

## 3. When NOT to Use DeskPilot (Web Search Comparison)

On a multi-page e-commerce lookup (switching delivery address + opening 3 product cards, same fast model):

| Approach | Time | Tool calls | Data quality |
|---|---:|---:|---|
| Direct browser tab control (DOM/accessibility tree) | **2m 08s** | 37 | Exact text & URLs, background tab |
| DeskPilot GUI on a side monitor | **2m 50s** | **15** | Found same cards; 1 OCR typo in seller name, brief focus hop |
| Built-in preview browser | **~3m 23s** | 27 | Most detailed card inspection, fully background |

**Takeaway:** use a browser MCP for websites, and use **DeskPilot** for native Windows desktop apps and isolated VNC virtual displays where no DOM exists.
