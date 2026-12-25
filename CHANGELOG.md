# Changelog

All notable changes to DeskPilot are documented here.

## [Unreleased]

### Fixed
- **Mixed `ctypes` `RECT` collision breaking `PrintWindow`:** unified `win_capture.py` on `wintypes.RECT` to match `uia_worker.py`'s `GetWindowRect.argtypes` signature (fixes `TypeError: expected LP_RECT` on occluded window capture when COM UIA is active).
- **Horizontal word-to-line merge in `RapidOCR`:** merges adjacent PP-OCRv5 word boxes on the same baseline (while preserving separated toolbar icons) so multi-word `click-text`/`wait-text` queries match reliably (reduced live 96 DPI dark canvas strict CER from `43.8%` word-fragment mismatch to **`2.92%`** and raised bbox hit to **`100.0%`**).
- **RFB multi-rect resize & continuous updates:** `_apply_pending_resize()` applies pending `-223`/`-308` resizes on the first pixel rectangle (even multi-rect frames), re-arms `ContinuousUpdates` to the new dimensions, and validates ZRLE tile/RLE bounds strictly.
- **Real Win32 modal guard & COM fallback:** `check_modal` now detects owned windows whose owner is disabled (`.ShowDialog()`, WPF, Qt, MFC); `UiaWorker.call()` falls back to the PowerShell worker on unexpected COM failures.
- **Incremental OCR border expansion:** `recognize_incremental()` expands dirty regions to cover intersected previous lines completely instead of splitting long labels across patch edges.
- **Speculative batch safety & `DaemonClient` idempotency:** guards non-`dict` step entries (`INVALID_STEP`), always captures a failure evidence crop even without `pre`/`post`/`settle`, supports early `settle` exit on cheap `post` guards, forwards `lang` to `ocr_crop`, and prevents mutating `POST` auto-retries on freshly opened connections.
- **CLI, MCP, and coordinate validation:** exposed `--with-som`, `--zoom-region`, `--max-elements`, `--no-incremental`, `--ignore-stale`, `--abort-on-jump`, `--jump-threshold`, `--sync-fence`, `--clipboard-op`, `--batch-id`, and `--limit` in `cli.py`, aligned `mcp_server.py` tool schemas, and added explicit missing-coordinate checks in `desktop_daemon.py`.
- **Shell `xclip` safety:** redirects `xclip -in` stdout/stderr to `/dev/null` with a 50 ms settle before `ctrl+v`.
- **Side-monitor `parse_region`, persistent `scope.json`, and detached daemon launch:** `parse_region()` accepts negative/absolute virtual-desktop coordinates and converts them to monitor-relative bounds; `DesktopState` persists monitor scope in `scope.json` across restarts; `DaemonClient.ensure_started()` launches Windows daemons detached with `CREATE_BREAKAWAY_FROM_JOB` fallback so ephemeral shells do not kill the daemon.

### Added
- **Complex 5-phase live quality benchmark (`benchmarks/complex_app.ps1`, `benchmarks/run_complex_quality_bench.py`)** and 20-card multi-category RU+EN vision suite (`1.98%` strict CER, `100.0%` BBox, `100.0%` icon hit across 40 icons).
- **9 new regression tests** in `tests/test_audit_regressions.py` (**33 total** passing).

## [0.2.0] - 2026-12-25

### Added
- **Native COM UI Automation (`CUIAutomation8` on dedicated MTA thread):** replaces PowerShell subprocess IPC (`82 ms` tree walk) with single-RPC `FindAllBuildCache` (`35 ms`) and Win32 `EnumWindows` (`<1 ms`).
- **Chromium / Electron / WebView2 wake-up:** targeted `WM_GETOBJECT(OBJID_CLIENT)` on `Chrome_RenderWidgetHostHWND` when a window exposes `<=1` interactive node, without touching global `SPI_SETSCREENREADER`.
- **Occluded window capture & dirty-tile tracking:** `PrintWindow(PW_RENDERFULLCONTENT)` for background windows without raising focus, plus 64×64 NumPy dirty-tile extraction that filters taskbar strips and blinking text carets.
- **Bilingual RU+EN RAM OCR (`rapidocr` 3.x + `openvino`):** `eslav` `PP-OCRv5` mobile with dark-mode inversion, 2× cubic upscale on 96 DPI crops, Cyrillic/Latin homoglyph folding, incremental dirty-rect OCR, and automatic `WinRT` fallback.
- **3-layer grounding (`desktop_ground`, `vnc_ground`, `/ground`):** unified UIA + OCR + template-free icon index (MIT OpenCV gradient contour detector + optional external ONNX/OpenVINO YOLO via `DESKPILOT_ICON_MODEL`), edge-offset mini Set-of-Mark badges, and 1:1/2× ruler zoom crops.
- **Verified Speculative Batching & SQLite UI State Graph (`speculative.py`, `state_graph.py`):** `pre`/`post` guards, adaptive settle loops, `effect` (`readonly | reversible | irreversible`), WAL intent logging (`UNKNOWN_COMMIT` zero-retry protection), compact `recovery_packet`, password/login cache bypass, and 2-failure `STALE` edge quarantine.
- **Lossless VNC/RFB 3.8 upgrades (`rfb_client.py`):** `ZRLE (16)` (all RFC 6143 §7.7.8 subencodings via stdlib `zlib`), `ContinuousUpdates (-313)`, `Fence (-312)` (4-byte non-empty payload), double-buffered `-223`/`-308` resize, read-only `get_frame_view()`, dirty-rect ring, `try/finally` modifier release, and `xclip` + `ctrl+v` Cyrillic support on the optional shell key backend.
- **Persistent client & logon autostart:** HTTP/1.1 keep-alive pooling in `DaemonClient` and Windows `ONLOGON` Scheduled Task commands (`deskpilot daemon autostart-install|status|remove`).
- **Verification suite (`benchmarks/run_v2_verification.py`)** and 10 new unit/integration tests (23 total).

## [0.1.0] - 2026-12-25

### Added
- Initial release: multi-monitor Windows desktop daemon (Monitor Fence, Per-Monitor DPI v2, Human-Interrupt Guard, UIA, warm WinRT OCR, icon templates, route cache, batching), isolated VNC/RFB daemon (`Raw`, `CopyRect`, `shared=1`), zero-dependency MCP stdio server, CLI, and initial LLM A/B benchmark.
