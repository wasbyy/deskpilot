# DeskPilot Benchmarks

All numbers below were measured locally on Windows 11 with **no discrete NVIDIA GPU**:
- **CPU:** Intel Core Ultra 5 125H (14 cores / 18 logical)
- **RAM:** 31.5 GB
- **GPU:** Integrated Intel Arc Graphics (Xe-LPG, 7 Xe-cores) + Intel AI Boost NPU
- **Runtime:** Python 3.13.2 AMD64, OpenVINO 2026.5.1 (`['CPU', 'GPU', 'NPU']`), RapidOCR 3.10.1
- **Displays:** 3 monitors with mixed scaling (`left` 3072×1920 @ 175%, `center` 3840×2160 @ 175%, `right` 1080×1920 @ 100%)
- **Target monitor for desktop benchmarks:** `right` (1080×1920 @ 100% DPI), leaving `left` and `center` untouched.

Reproduce both suites anytime:
```powershell
python benchmarks/run_primitives_bench.py
python benchmarks/run_v2_verification.py
python benchmarks/run_complex_quality_bench.py
```

---

## 1. v0.2 Verification Suite (`benchmarks/v2_verification_results.json`)

### 1a. Bilingual OCR & Template-Free Icon Synthetic Smoke Suite (96 DPI / 175% DPI, Light & Dark Themes)

Synthetic smoke suite of 4 UI cards (12 lines total, `640×220`) mixing Latin, Cyrillic, punctuation, and small textless icons (`"Ready: #42"`, `"WISE MALL"`, `"Статус: Готово #42"`, `"Заказ #109 — Оплачен"`, `"Проверка UI: OK"`, `"Поиск товара: 2026"`). Note: this is a fast reproducible smoke check rather than a 100+ screenshot benchmark like ScreenSpot-Pro.

| Backend | `strict_CER` | Text `Click-in-BBox` | Icon Hit Rate (`icon_cv`) | `p50` | `p95` |
|---|---:|---:|---:|---:|---:|
| `WinRT` (`en` only, v0.1 baseline) | **34.01%** | **66.7%** | 100.0% | **18.85 ms** | 19.07 ms |
| **`RapidOCR` (`eslav` `PP-OCRv5`, OpenVINO CPU)** | **4.76%** *(0.0% on 3/4 cards)* | **100.0%** | **100.0%** | 203.03 ms | 212.07 ms |

Engine comparison on the same 96 DPI mixed RU+EN card (`640×220`, warm average of 3 runs):
- **OpenVINO CPU:** **183.0 ms** (1×) / **180.7 ms** (1.5×)
- **ONNXRuntime CPU:** **993.1 ms** (1×) / **947.3 ms** (1.5×) — **OpenVINO is ~5.4× faster** on this laptop.

> **Trade-off note:** `RapidOCR` trades latency (~183–203 ms per crop on CPU) for **7.1× fewer character errors** and **100%** text bbox localization across Russian/English/dark/96-DPI screens. Use `DESKPILOT_OCR_BACKEND=winrt` if you need ~19 ms English-only checks; incremental dirty-rect OCR skips unchanged areas automatically.

### 1b. Mock RFB 3.8 (`1665×986` Office Frame, `127.0.0.1:0`)

| Mode | Full-Frame Wire Bytes | First Frame | `get_frame_view()` `p50`/`p95` | `RFB Fence` Echo |
|---|---:|---:|---:|---|
| `Raw (0)` (v0.1 baseline) | **6,566,776 B** (6.57 MB) | 14.45 ms | 0.0 ms *(v0.1 `.copy()` was 0.63 ms on 1280×720)* | `false` |
| **`ZRLE (16)` + `ContinuousUpdates` + `Fence`** | **74,850 B** (74.8 KB) | 17.80 ms | **<0.01 ms** | **`true`** |

**Compression ratio:** **87.7×** smaller full frame (**98.86%** bandwidth saved, lossless).
> **RFB Fence scope:** per TigerVNC `SConnection.cxx`, `Fence (-312)` guarantees RFB/TCP stream ordering only (it does not prove a nested remote client finished repainting), so v0.2 pairs `Fence` with the dirty-rect ring buffer and adaptive settle timing.

### 1c. Speculative Batch Stress & Live Right-Monitor Check

| Metric | v0.1 | **v0.2** | Improvement |
|---|---:|---:|---|
| Top-level window list | ~430 ms (UIA root walk) | **<1 ms** (`EnumWindows`) | Instant fence scoping |
| UIA tree read (form window) | 82.0 ms (PS1 `TreeWalker`) | **35.0 ms** (COM `MTA` `FindAllBuildCache`) | **2.34× faster** |
| Form batch (excl. 1.2 s app delay) | 785 ms overhead (7 steps) | **439 ms overhead** (8 steps: `[1639, 1660, 1619]`) | **1.79× lower overhead** |
| Sudden modal mid-batch (`10` runs) | No pre-guard | **10/10 blocked (`dispatched: false`)** | Zero misclicks |
| Irreversible step post-failure (`10` runs) | Blind retry risk | **0 false retries (`UNKNOWN_COMMIT`)** | WAL protected |
| Cursor fence violations (cursor-free prefix) | — | **0** | Safe parallel work |
| Focus transitions to `right` during cursor-free prefix | — | **1** *(initial form activation at start)* | Honest baseline |

---

## 2. Live LLM A/B Test (v0.1, Same Task, Same Model)

**Task:** Launch `benchmarks/bench_app.ps1` on the right monitor, fill `Name="Alex"`, `City="Berlin"`, `Note="Bench 2026"`, check `Confirm`, click `Process`, wait for the **1.2 s** async transition to `Ready: #42`, click the textless green checkmark icon, and verify `COMPLETED: OK`.

| Metric | Variant A: Naive step-by-step screenshots | Variant B: **DeskPilot** (UIA + batch) | Improvement |
|---|---:|---:|---:|
| **End-to-end wall time (agent)** | **287.6 s** (4m 48s) | **22.1 s** | **13.0× faster** |
| **Time inside test app (`total_ms`)** | **272.1 s** (4m 32s) | **25.1 s** *(batch itself: **2.82 s**)* | **10.8× faster** |
| **Tool calls (incl. cleanup)** | **64** *(80 with setup)* | **5** *(3 task + 2 cleanup)* | **12.8× fewer** |
| **Screenshots sent to model** | **15** *(18 with setup)* | **0** | **−100%** |
| **Task correctness (app JSON log)** | `ok: true` | `ok: true` | Equal |

> **Honest caveat:** `287.6 s` in Variant A reflects real multi-monitor friction — 21 of the 64 calls went into recovering focus after window drift between turns. Even on an undisturbed single monitor, a 15-screenshot turn-by-turn loop takes ~90–140 s.

---

## 3. Deterministic Primitives (v0.1, 3-Run Medians, `right` 1080×1920)

Raw output saved in [`primitives_results.json`](primitives_results.json).

| Operation | Naive cold per-call | v0.1 warm daemon | Speedup |
|---|---:|---:|---:|
| Full-screen WinRT OCR (1080×1920) | 423 ms | **117 ms** | **3.62×** |
| Diff-crop (1080×1920 PNG disk vs RAM) | 82 ms | **49 ms** | **1.67×** |
| Interactive UIA tree read (15 nodes) | — | 82 ms *(now **35 ms** in v0.2)* | 0 screenshots |
| Visual icon template match (1080×1920) | — | **140 ms** | Exact pixel box |

---

## 4. Complex 5-Phase Live Workbench & 20-Card Vision Benchmark (`benchmarks/complex_quality_results.json`)

Added after an end-to-end audit to test harder real-world scenarios on the `right` monitor (`1080×1920 @ 100%`) plus a broader 5-category bilingual vision suite (`20` cards, `100` RU+EN lines, `40` textless icons).

### 4a. 20-Card Multi-Category Vision Suite (`96/175 DPI`, Light/Dark, Dense Tables, Codes & Punctuation)

| Backend | `strict_CER` | `folded_CER` | `Click-in-BBox` | Icon Hit (`40` icons) | `p50` | `p95` |
|---|---:|---:|---:|---:|---:|---:|
| `WinRT` (`en`) | 47.73% | 35.13% | 84.0% | 100.0% | 21.06 ms | 28.93 ms |
| `WinRT` (`ru`) | 25.44% | 24.01% | 85.0% | 100.0% | 21.75 ms | 27.04 ms |
| **`RapidOCR` (`eslav` `PP-OCRv5`, OpenVINO)** | **1.98%** | **1.73%** | **100.0%** | **100.0%** | 166.15 ms | 220.96 ms |

Per-category `RapidOCR` breakdown (`strict_CER` / `BBox` / `p50`):
- `96dpi_light`: **1.00%** / **100.0%** / 166.0 ms
- `96dpi_dark`: **0.56%** / **100.0%** / 163.6 ms
- `175dpi_mixed`: **0.58%** (`0.29%` folded) / **100.0%** / 169.4 ms
- `dense_table_96dpi`: **4.62%** (`3.85%` folded) / **100.0%** / 182.6 ms
- `codes_punctuation_dark`: **2.00%** / **100.0%** / 168.0 ms

### 4b. Live 5-Phase Workbench (`benchmarks/complex_app.ps1`, Ground-Truth App Log)

| Phase | Check | Result |
|---|---|---|
| 1. Mixed RU+EN UIA batch | 4 fields (`ООО «Вектор-М»`, `INV-2026/09-№42`, etc.) + checkbox, 0 screenshots | **`ok: true`**, **351 ms**, **0** cursor fence violations |
| 2. Real WinForms modal dialog | `ShowDialog()` popup caught mid-batch by `GW_OWNER` + `!IsWindowEnabled` | **`MODAL_BLOCKED`**, `dispatched: false`, crop saved, modal confirmed |
| 3. Occluded window + shifted dark route | `PrintWindow` OCR under occluding window + `route-run` after `+85,+60` shift & dark theme | **`marker recalled: true`**, **`route ok: true`** (`strategy: ocr`) |
| 4a. Live 96 DPI dark ClearType canvas OCR | `RapidOCR` (with horizontal word-to-line merge) vs `WinRT ru` vs `WinRT en` | **2.92% CER / 100.0% BBox / 3/3 icons** (252 ms) vs `8.76%` (`WinRT ru`) / `42.34%` (`WinRT en`) |
| 4b. Spinner settle + template-free `ground` | `wait-stable` over 700 ms animation → `ground` locates new green checkmark → click | **`STABLE`** (1,341 ms), **found & clicked** (`ground: 357 ms`), **`WORKBENCH_DONE: 100%`** |

---

## 5. When NOT to Use DeskPilot (Web Search Comparison)

On a multi-page e-commerce lookup (switching delivery address + opening 3 product cards, same fast model):

| Approach | Time | Tool calls | Data quality |
|---|---:|---:|---|
| Direct browser tab control (DOM/accessibility tree) | **2m 08s** | 37 | Exact text & URLs, background tab |
| DeskPilot GUI on a side monitor | **2m 50s** | **15** | Found same cards; 1 OCR typo in seller name, brief focus hop |
| Built-in preview browser | **~3m 23s** | 27 | Most detailed card inspection, fully background |

**Takeaway:** use a browser MCP for websites, and use **DeskPilot** for native Windows desktop apps, closed canvases/Electron, and isolated VNC virtual displays where no DOM exists.
