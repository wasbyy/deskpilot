"""DeskPilot CLI entry point: MCP server, daemon lifecycle, desktop and VNC commands."""

from __future__ import annotations

import argparse
import json
import sys

from deskpilot.daemon_client import DaemonClient
from deskpilot.mcp_server import serve_stdio


def _print(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))
    if not obj.get("ok", True):
        sys.exit(1)


def _load_json_arg(raw_json: str | None, file_path: str | None):
    if file_path:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    if raw_json:
        return json.loads(raw_json)
    return {}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="deskpilot", description="Fast, GPU-free Computer Use for AI agents")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # MCP stdio server
    p_mcp = sub.add_parser("mcp", help="Run zero-dependency MCP stdio server")
    p_mcp.add_argument("--backend", choices=["desktop", "vnc", "both"], default="desktop")
    p_mcp.add_argument("--vnc-host", default="127.0.0.1")
    p_mcp.add_argument("--vnc-port", type=int, default=5999)
    p_mcp.add_argument("--key-backend", choices=["rfb", "shell"], default="rfb")

    # Daemon management
    p_d = sub.add_parser("daemon", help="Manage background daemon processes")
    p_d.add_argument("action", choices=["start", "stop", "status", "autostart-status", "autostart-install", "autostart-remove"])
    p_d.add_argument("--mode", choices=["desktop", "vnc"], default="desktop")
    p_d.add_argument("--port", type=int, default=None)
    p_d.add_argument("--vnc-host", default="127.0.0.1")
    p_d.add_argument("--vnc-port", type=int, default=5999)
    p_d.add_argument("--key-backend", choices=["rfb", "shell"], default="rfb")

    # Desktop mode
    p_desk = sub.add_parser("desktop", help="Control Windows desktop (multi-monitor, UIA, OCR, batch)")
    p_desk.add_argument("op")
    p_desk.add_argument("--display", default="")
    p_desk.add_argument("--window", default="")
    p_desk.add_argument("--hwnd", type=int, default=0)
    p_desk.add_argument("--find", default="")
    p_desk.add_argument("--control-type", default="")
    p_desk.add_argument("--automation-id", default="")
    p_desk.add_argument("--value", default="")
    p_desk.add_argument("--region", default="")
    p_desk.add_argument("--out", default="")
    p_desk.add_argument("--cache-key", default="")
    p_desk.add_argument("--lang", default="en")
    p_desk.add_argument("--name", default="")
    p_desk.add_argument("--threshold", type=float, default=0.85)
    p_desk.add_argument("--index", type=int, default=0)
    p_desk.add_argument("--x", type=int, default=None)
    p_desk.add_argument("--y", type=int, default=None)
    p_desk.add_argument("--x2", type=int, default=None)
    p_desk.add_argument("--y2", type=int, default=None)
    p_desk.add_argument("--button", type=int, default=1)
    p_desk.add_argument("--double", action="store_true")
    p_desk.add_argument("--delta", type=int, default=0)
    p_desk.add_argument("--text", default="")
    p_desk.add_argument("--sequence", default="")
    p_desk.add_argument("--stable-sec", type=float, default=None)
    p_desk.add_argument("--timeout-sec", type=float, default=30.0)
    p_desk.add_argument("--max-depth", type=int, default=6)
    p_desk.add_argument("--max-nodes", type=int, default=120)
    p_desk.add_argument("--max-elements", type=int, default=120)
    p_desk.add_argument("--with-som", action="store_true")
    p_desk.add_argument("--som-out", default="")
    p_desk.add_argument("--zoom-region", default="")
    p_desk.add_argument("--no-incremental", action="store_true")
    p_desk.add_argument("--ignore-stale", action="store_true")
    p_desk.add_argument("--abort-on-jump", action="store_true")
    p_desk.add_argument("--jump-threshold", type=float, default=0.25)
    p_desk.add_argument("--batch-id", default="")
    p_desk.add_argument("--limit", type=int, default=50)
    p_desk.add_argument("--diff-only", action="store_true")
    p_desk.add_argument("--skip-ocr", action="store_true")
    p_desk.add_argument("--all-monitors", action="store_true")
    p_desk.add_argument("--allow-cross-monitor", action="store_true")
    p_desk.add_argument("--restore-cursor", action="store_true")
    p_desk.add_argument("--no-pattern", action="store_true")
    p_desk.add_argument("--dry-run", action="store_true")
    p_desk.add_argument("--json", dest="raw_json", default="")
    p_desk.add_argument("--file", dest="file_path", default="")

    # VNC mode
    p_vnc = sub.add_parser("vnc", help="Control an isolated VNC/RFB virtual display")
    p_vnc.add_argument("op")
    p_vnc.add_argument("--vnc-host", default="127.0.0.1")
    p_vnc.add_argument("--vnc-port", type=int, default=5999)
    p_vnc.add_argument("--key-backend", choices=["rfb", "shell"], default="rfb")
    p_vnc.add_argument("--find", default="")
    p_vnc.add_argument("--region", default="")
    p_vnc.add_argument("--out", default="")
    p_vnc.add_argument("--cache-key", default="vnc")
    p_vnc.add_argument("--lang", default="en")
    p_vnc.add_argument("--name", default="")
    p_vnc.add_argument("--threshold", type=float, default=0.85)
    p_vnc.add_argument("--index", type=int, default=0)
    p_vnc.add_argument("--x", type=int, default=-1)
    p_vnc.add_argument("--y", type=int, default=-1)
    p_vnc.add_argument("--button", type=int, default=1)
    p_vnc.add_argument("--double", action="store_true")
    p_vnc.add_argument("--delta", type=int, default=0)
    p_vnc.add_argument("--text", default="")
    p_vnc.add_argument("--sequence", default="")
    p_vnc.add_argument("--stable-sec", type=float, default=None)
    p_vnc.add_argument("--timeout-sec", type=float, default=30.0)
    p_vnc.add_argument("--max-elements", type=int, default=120)
    p_vnc.add_argument("--with-som", action="store_true")
    p_vnc.add_argument("--som-out", default="")
    p_vnc.add_argument("--zoom-region", default="")
    p_vnc.add_argument("--no-incremental", action="store_true")
    p_vnc.add_argument("--ignore-stale", action="store_true")
    p_vnc.add_argument("--abort-on-jump", action="store_true")
    p_vnc.add_argument("--jump-threshold", type=float, default=0.20)
    p_vnc.add_argument("--sync-fence", action="store_true")
    p_vnc.add_argument("--clipboard-op", choices=["get", "set"], default="get")
    p_vnc.add_argument("--batch-id", default="")
    p_vnc.add_argument("--limit", type=int, default=50)
    p_vnc.add_argument("--diff-only", action="store_true")
    p_vnc.add_argument("--skip-ocr", action="store_true")
    p_vnc.add_argument("--dry-run", action="store_true")
    p_vnc.add_argument("--json", dest="raw_json", default="")
    p_vnc.add_argument("--file", dest="file_path", default="")

    args = parser.parse_args(argv)

    if args.cmd == "mcp":
        serve_stdio(backend=args.backend, vnc_host=args.vnc_host, vnc_port=args.vnc_port, key_backend=args.key_backend)
        return

    if args.cmd == "daemon":
        client = DaemonClient(mode=args.mode, port=args.port, vnc_host=args.vnc_host, vnc_port=args.vnc_port, key_backend=args.key_backend)
        if args.action == "start":
            _print(client.ensure_started(wait_rfb=(args.mode == "vnc")))
        elif args.action == "stop":
            _print(client.stop())
        elif args.action == "autostart-status":
            _print(client.autostart_status())
        elif args.action == "autostart-install":
            _print(client.install_autostart())
        elif args.action == "autostart-remove":
            _print(client.remove_autostart())
        else:
            if client.is_alive():
                _print(client.request("GET", "/health", timeout=3.0))
            else:
                print(json.dumps({"ok": False, "daemon": "inactive", "mode": args.mode}))
        return

    if args.cmd == "desktop":
        c = DaemonClient("desktop")
        op = args.op.lower()
        if op == "screens":
            _print(c.get("/screens"))
        elif op == "scope":
            body = {}
            if args.display:
                body["display"] = args.display
            if args.restore_cursor:
                body["restore_cursor"] = True
            _print(c.post("/scope", body) if body else c.get("/scope"))
        elif op == "batch":
            data = _load_json_arg(args.raw_json, args.file_path)
            if isinstance(data, list):
                payload = {"steps": data, "stop_on_error": True}
            elif isinstance(data, dict):
                payload = {"steps": [data], "stop_on_error": True} if "steps" not in data else dict(data)
            else:
                _print({"ok": False, "error": "Invalid batch JSON: expected object or array of steps"})
                return
            if args.dry_run:
                payload["dry_run"] = True
            if args.abort_on_jump:
                payload["abort_on_unexpected_change"] = True
            if args.jump_threshold is not None:
                payload["jump_threshold"] = args.jump_threshold
            _print(c.post("/batch", payload))
        elif op == "route-save":
            route = _load_json_arg(args.raw_json, args.file_path)
            _print(c.post("/route/save", {"name": args.name, "route": route}))
        elif op == "route-run":
            _print(c.post("/route/run", {"name": args.name, "dry_run": args.dry_run, "ignore_stale": args.ignore_stale}))
        elif op in ("save-icon", "find-icon", "click-icon"):
            sub_op = op.split("-", 1)[0]
            _print(c.post(f"/icon/{sub_op}", {"name": args.name, "display": args.display, "region": args.region, "threshold": args.threshold, "index": args.index, "button": args.button, "double": args.double, "dry_run": args.dry_run}))
        else:
            endpoint_map = {
                "windows": "/windows",
                "focus": "/focus",
                "tree": "/tree",
                "ocr": "/ocr",
                "ground": "/ground",
                "graph-wal": "/graph/wal",
                "diff-crop": "/diff-crop",
                "screenshot": "/screenshot",
                "wait-stable": "/wait-stable",
                "wait-text": "/wait-text",
                "wait-element": "/wait-element",
                "click": "/click",
                "move": "/move",
                "drag": "/drag",
                "scroll": "/scroll",
                "type": "/type",
                "key": "/key",
                "click-element": "/click-element",
                "set-value": "/set-value",
                "click-text": "/click-text",
            }
            ep = endpoint_map.get(op)
            if not ep:
                _print({"ok": False, "error": f"Unknown desktop op: {op}"})
            payload = {
                "display": args.display,
                "window": args.window,
                "hwnd": args.hwnd,
                "find": args.find,
                "control_type": args.control_type,
                "automation_id": args.automation_id,
                "value": args.value,
                "region": args.region,
                "out": args.out,
                "cache_key": args.cache_key,
                "lang": args.lang,
                "index": args.index,
                "x": args.x,
                "y": args.y,
                "x2": args.x2,
                "y2": args.y2,
                "button": args.button,
                "double": args.double,
                "delta": args.delta,
                "text": args.text,
                "sequence": args.sequence,
                "timeout_sec": args.timeout_sec,
                "max_depth": args.max_depth,
                "max_nodes": args.max_nodes,
                "max_elements": args.max_elements,
                "with_som": args.with_som,
                "som_out": args.som_out,
                "zoom_region": args.zoom_region,
                "incremental": not args.no_incremental,
                "batch_id": args.batch_id or None,
                "limit": args.limit,
                "diff_only": args.diff_only,
                "skip_ocr": args.skip_ocr,
                "all_monitors": args.all_monitors,
                "allow_cross_monitor": args.allow_cross_monitor,
                "restore_cursor": True if args.restore_cursor else None,
                "no_pattern": args.no_pattern,
                "dry_run": args.dry_run,
            }
            if args.stable_sec is not None:
                payload["stable_sec"] = args.stable_sec
            _print(c.post(ep, payload))
        return

    if args.cmd == "vnc":
        c = DaemonClient("vnc", vnc_host=args.vnc_host, vnc_port=args.vnc_port, key_backend=args.key_backend)
        op = args.op.lower()
        if op == "status":
            _print(c.get("/health"))
        elif op == "batch":
            data = _load_json_arg(args.raw_json, args.file_path)
            if isinstance(data, list):
                payload = {"steps": data, "stop_on_error": True}
            elif isinstance(data, dict):
                payload = {"steps": [data], "stop_on_error": True} if "steps" not in data else dict(data)
            else:
                _print({"ok": False, "error": "Invalid batch JSON: expected object or array of steps"})
                return
            if args.dry_run:
                payload["dry_run"] = True
            if args.abort_on_jump:
                payload["abort_on_screen_jump"] = True
            if args.jump_threshold is not None:
                payload["jump_threshold"] = args.jump_threshold
            _print(c.post("/batch", payload))
        elif op == "route-save":
            route = _load_json_arg(args.raw_json, args.file_path)
            _print(c.post("/route/save", {"name": args.name, "route": route}))
        elif op == "route-run":
            _print(c.post("/route/run", {"name": args.name, "dry_run": args.dry_run, "ignore_stale": args.ignore_stale}))
        elif op in ("save-icon", "find-icon", "click-icon"):
            sub_op = op.split("-", 1)[0]
            _print(c.post(f"/icon/{sub_op}", {"name": args.name, "region": args.region, "threshold": args.threshold, "index": args.index, "button": args.button, "double": args.double, "dry_run": args.dry_run}))
        else:
            endpoint_map = {
                "ocr": "/ocr",
                "ground": "/ground",
                "graph-wal": "/graph/wal",
                "clipboard": "/clipboard",
                "diff-crop": "/diff-crop",
                "screenshot": "/screenshot",
                "wait-stable": "/wait-stable",
                "wait-text": "/wait-text",
                "click": "/click",
                "move": "/move",
                "scroll": "/scroll",
                "key": "/key",
                "click-text": "/click-text",
            }
            ep = endpoint_map.get(op)
            if not ep:
                _print({"ok": False, "error": f"Unknown vnc op: {op}"})
            payload = {
                "find": args.find,
                "region": args.region,
                "out": args.out,
                "cache_key": args.cache_key,
                "lang": args.lang,
                "index": args.index,
                "x": args.x,
                "y": args.y,
                "button": args.button,
                "double": args.double,
                "delta": args.delta,
                "text": args.text,
                "sequence": args.sequence,
                "timeout_sec": args.timeout_sec,
                "max_elements": args.max_elements,
                "with_som": args.with_som,
                "som_out": args.som_out,
                "zoom_region": args.zoom_region,
                "incremental": not args.no_incremental,
                "sync_fence": args.sync_fence,
                "op": args.clipboard_op,
                "batch_id": args.batch_id or None,
                "limit": args.limit,
                "diff_only": args.diff_only,
                "skip_ocr": args.skip_ocr,
                "dry_run": args.dry_run,
            }
            if args.stable_sec is not None:
                payload["stable_sec"] = args.stable_sec
            _print(c.post(ep, payload))


if __name__ == "__main__":
    main()
