"""Zero-dependency stdio MCP server (JSON-RPC 2.0) exposing DeskPilot desktop and VNC tools."""

from __future__ import annotations

import json
import sys
import traceback

from deskpilot import __version__
from deskpilot.daemon_client import DaemonClient

PROTOCOL_VERSION = "2024-11-05"

DESKTOP_TOOLS = [
    {
        "name": "desktop_screens",
        "description": "List all connected monitors with DPI, taskbar height, physical bounds, and aliases (left/center/right/primary).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "desktop_set_scope",
        "description": "Pin the agent to one monitor (Monitor Fence) or allow all monitors, and configure human-interrupt safety.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "display": {"type": "string", "description": "left | center | right | primary | all | index"},
                "respect_user": {"type": "boolean"},
                "restore_cursor": {"type": "boolean"},
                "interrupt_px": {"type": "integer"},
            },
        },
    },
    {
        "name": "desktop_windows",
        "description": "List visible windows (filtered to scoped monitor by default).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window": {"type": "string", "description": "Optional title/class regex filter"},
                "display": {"type": "string"},
                "all_monitors": {"type": "boolean"},
            },
        },
    },
    {
        "name": "desktop_tree",
        "description": "Read interactive Windows UI Automation elements (buttons, inputs, checkboxes, tabs) without taking screenshots.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window": {"type": "string"},
                "hwnd": {"type": "integer"},
                "find": {"type": "string"},
                "control_type": {"type": "string"},
                "automation_id": {"type": "string"},
                "max_depth": {"type": "integer"},
                "max_nodes": {"type": "integer"},
                "interactive_only": {"type": "boolean"},
                "all_monitors": {"type": "boolean"},
            },
        },
    },
    {
        "name": "desktop_click_element",
        "description": "Invoke a UI Automation element (prefers cursor-free Invoke/Select/Toggle pattern before falling back to SendInput click).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "display": {"type": "string"},
                "window": {"type": "string"},
                "hwnd": {"type": "integer"},
                "find": {"type": "string"},
                "control_type": {"type": "string"},
                "automation_id": {"type": "string"},
                "index": {"type": "integer"},
                "no_pattern": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
                "all_monitors": {"type": "boolean"},
            },
            "required": ["window"],
        },
    },
    {
        "name": "desktop_set_value",
        "description": "Set text in an input field via ValuePattern (cursor-free when supported, Unicode typing fallback otherwise).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "display": {"type": "string"},
                "window": {"type": "string"},
                "hwnd": {"type": "integer"},
                "find": {"type": "string"},
                "control_type": {"type": "string"},
                "automation_id": {"type": "string"},
                "value": {"type": "string"},
                "index": {"type": "integer"},
                "dry_run": {"type": "boolean"},
                "all_monitors": {"type": "boolean"},
            },
            "required": ["window", "value"],
        },
    },
    {
        "name": "desktop_ocr",
        "description": "Run warm local Windows OCR on the scoped monitor (or region) and return text lines with exact absolute coordinates.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "display": {"type": "string"},
                "hwnd": {"type": "integer"},
                "region": {"type": "string", "description": "x,y,w,h relative to display"},
                "find": {"type": "string"},
                "diff_only": {"type": "boolean"},
                "incremental": {"type": "boolean"},
                "lang": {"type": "string", "description": "BCP-47 language code, e.g. en or ru"},
                "cache_key": {"type": "string"},
                "max_lines": {"type": "integer"},
            },
        },
    },
    {
        "name": "desktop_diff_crop",
        "description": "Compare current monitor frame against cached previous frame; returns NO_CHANGE or saves a cropped PNG with coordinate rulers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "display": {"type": "string"},
                "cache_key": {"type": "string"},
                "out": {"type": "string"},
            },
        },
    },
    {
        "name": "desktop_click_text",
        "description": "Find text via warm OCR and click its center in one step.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "find": {"type": "string"},
                "display": {"type": "string"},
                "region": {"type": "string"},
                "lang": {"type": "string"},
                "index": {"type": "integer"},
                "button": {"type": "integer"},
                "double": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["find"],
        },
    },
    {
        "name": "desktop_wait",
        "description": "Wait locally for screen stability, OCR text appearance, or a UI Automation element without extra model turns.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["stable", "text", "element"]},
                "display": {"type": "string"},
                "window": {"type": "string"},
                "find": {"type": "string"},
                "control_type": {"type": "string"},
                "automation_id": {"type": "string"},
                "region": {"type": "string"},
                "lang": {"type": "string"},
                "stable_sec": {"type": "number"},
                "timeout_sec": {"type": "number"},
                "skip_ocr": {"type": "boolean"},
            },
            "required": ["mode"],
        },
    },
    {
        "name": "desktop_icon",
        "description": "Save, find, or click a template icon image (for textless buttons or canvas icons).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["save", "find", "click"]},
                "name": {"type": "string"},
                "display": {"type": "string"},
                "region": {"type": "string"},
                "threshold": {"type": "number"},
                "index": {"type": "integer"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["op", "name"],
        },
    },
    {
        "name": "desktop_input",
        "description": "Send low-level DPI-aware pointer or keyboard input inside the scoped monitor (click/move/drag/scroll/type/key).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["click", "move", "drag", "scroll", "type", "key"]},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "x2": {"type": "integer"},
                "y2": {"type": "integer"},
                "button": {"type": "integer"},
                "double": {"type": "boolean"},
                "delta": {"type": "integer"},
                "text": {"type": "string"},
                "sequence": {"type": "string", "description": "Comma-separated chords e.g. ctrl+a,ctrl+c,enter"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "desktop_route",
        "description": "Save or run a self-healing target/route (UIA -> icon -> OCR -> relative coordinates).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["save", "run"]},
                "name": {"type": "string"},
                "route": {"type": "object"},
                "ignore_stale": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["op", "name"],
        },
    },
    {
        "name": "desktop_ground",
        "description": "3-layer grounding for closed canvases/Electron/unknown UI: unified UIA + bilingual RapidOCR + template-free icon index, optional edge-offset mini SoM marks, and 1:1/2x zoom crop with coordinate ruler.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "display": {"type": "string"},
                "window": {"type": "string"},
                "hwnd": {"type": "integer"},
                "region": {"type": "string"},
                "zoom_region": {"type": "string", "description": "Optional x,y,w,h region for 1:1/2x ruler zoom"},
                "with_som": {"type": "boolean"},
                "skip_ocr": {"type": "boolean"},
                "max_elements": {"type": "integer"},
            },
        },
    },
    {
        "name": "desktop_batch",
        "description": "Execute a multi-step speculative batch in one tool call with pre/post guards, adaptive settle, WAL commits for irreversible steps, and a compact recovery_packet on failure.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {"type": "array", "items": {"type": "object"}},
                "stop_on_error": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
                "abort_on_unexpected_change": {"type": "boolean"},
                "abort_on_screen_jump": {"type": "boolean"},
                "jump_threshold": {"type": "number"},
                "display": {"type": "string"},
            },
            "required": ["steps"],
        },
    },
]

VNC_TOOLS = [
    {
        "name": "vnc_status",
        "description": "Check VNC daemon health, framebuffer size, connection state, and resize counter.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "vnc_ocr",
        "description": "Run warm OCR on the live VNC framebuffer without taking over the host mouse or focus.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "region": {"type": "string"},
                "find": {"type": "string"},
                "diff_only": {"type": "boolean"},
                "incremental": {"type": "boolean"},
                "lang": {"type": "string"},
                "cache_key": {"type": "string"},
                "max_lines": {"type": "integer"},
            },
        },
    },
    {
        "name": "vnc_diff_crop",
        "description": "Return NO_CHANGE or save a cropped ruled diff image from the live VNC framebuffer.",
        "inputSchema": {
            "type": "object",
            "properties": {"cache_key": {"type": "string"}, "out": {"type": "string"}},
        },
    },
    {
        "name": "vnc_click_text",
        "description": "Find text via OCR on the VNC display and click it in one step.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "find": {"type": "string"},
                "region": {"type": "string"},
                "lang": {"type": "string"},
                "index": {"type": "integer"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["find"],
        },
    },
    {
        "name": "vnc_wait",
        "description": "Wait locally for the VNC framebuffer to stabilize or show target text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["stable", "text"]},
                "find": {"type": "string"},
                "region": {"type": "string"},
                "lang": {"type": "string"},
                "stable_sec": {"type": "number"},
                "timeout_sec": {"type": "number"},
                "skip_ocr": {"type": "boolean"},
            },
            "required": ["mode"],
        },
    },
    {
        "name": "vnc_icon",
        "description": "Save, find, or click a template icon on the VNC display.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["save", "find", "click"]},
                "name": {"type": "string"},
                "region": {"type": "string"},
                "threshold": {"type": "number"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["op", "name"],
        },
    },
    {
        "name": "vnc_input",
        "description": "Send pointer or keyboard events to the isolated VNC display (click/move/scroll/key).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["click", "move", "scroll", "key"]},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "button": {"type": "integer"},
                "double": {"type": "boolean"},
                "delta": {"type": "integer"},
                "text": {"type": "string"},
                "sequence": {"type": "string"},
                "sync_fence": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "vnc_route",
        "description": "Save or run a resize-resilient target/route on the VNC display.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["save", "run"]},
                "name": {"type": "string"},
                "route": {"type": "object"},
                "ignore_stale": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["op", "name"],
        },
    },
    {
        "name": "vnc_ground",
        "description": "3-layer grounding on the pixel-only VNC display: bilingual RapidOCR + template-free icon boxes, optional mini SoM marks, and 2x ruler zoom crop.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "region": {"type": "string"},
                "zoom_region": {"type": "string"},
                "with_som": {"type": "boolean"},
                "max_elements": {"type": "integer"},
            },
        },
    },
    {
        "name": "vnc_batch",
        "description": "Execute multiple VNC actions in one speculative round-trip with pre/post guards, adaptive settle, WAL commits, and recovery_packet.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {"type": "array", "items": {"type": "object"}},
                "stop_on_error": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
                "abort_on_screen_jump": {"type": "boolean"},
                "jump_threshold": {"type": "number"},
            },
            "required": ["steps"],
        },
    },
]


class McpDispatcher:
    def __init__(self, backend: str = "desktop", vnc_host: str = "127.0.0.1", vnc_port: int = 5999, key_backend: str = "rfb"):
        self.backend = backend.lower()
        self.desktop = DaemonClient("desktop") if self.backend in ("desktop", "both") else None
        self.vnc = DaemonClient("vnc", vnc_host=vnc_host, vnc_port=vnc_port, key_backend=key_backend) if self.backend in ("vnc", "both") else None

    def list_tools(self) -> list[dict]:
        tools: list[dict] = []
        if self.desktop is not None:
            tools.extend(DESKTOP_TOOLS)
        if self.vnc is not None:
            tools.extend(VNC_TOOLS)
        return tools

    def call_tool(self, name: str, args: dict) -> dict:
        if name.startswith("desktop_"):
            if self.desktop is None:
                return {"ok": False, "error": "Desktop backend is disabled"}
            return self._call_desktop(name, args)
        if name.startswith("vnc_"):
            if self.vnc is None:
                return {"ok": False, "error": "VNC backend is disabled"}
            return self._call_vnc(name, args)
        return {"ok": False, "error": f"Unknown tool: {name}"}

    def _call_desktop(self, name: str, args: dict) -> dict:
        c = self.desktop
        assert c is not None
        if name == "desktop_screens":
            return c.get("/screens")
        if name == "desktop_set_scope":
            return c.post("/scope", args)
        if name == "desktop_windows":
            return c.post("/windows", args)
        if name == "desktop_tree":
            return c.post("/tree", args)
        if name == "desktop_click_element":
            return c.post("/click-element", args)
        if name == "desktop_set_value":
            return c.post("/set-value", args)
        if name == "desktop_ocr":
            return c.post("/ocr", args)
        if name == "desktop_diff_crop":
            return c.post("/diff-crop", args)
        if name == "desktop_click_text":
            return c.post("/click-text", args)
        if name == "desktop_wait":
            mode = args.get("mode", "stable")
            return c.post(f"/wait-{mode}", args)
        if name == "desktop_icon":
            op = args.get("op", "find")
            return c.post(f"/icon/{op}", args)
        if name == "desktop_input":
            op = args.get("op", "click")
            return c.post(f"/{op}", args)
        if name == "desktop_route":
            op = args.get("op", "run")
            return c.post(f"/route/{op}", args)
        if name == "desktop_ground":
            return c.post("/ground", args)
        if name == "desktop_batch":
            return c.post("/batch", args)
        return {"ok": False, "error": f"Unhandled desktop tool: {name}"}

    def _call_vnc(self, name: str, args: dict) -> dict:
        c = self.vnc
        assert c is not None
        if name == "vnc_status":
            return c.get("/health")
        if name == "vnc_ocr":
            return c.post("/ocr", args)
        if name == "vnc_diff_crop":
            return c.post("/diff-crop", args)
        if name == "vnc_click_text":
            return c.post("/click-text", args)
        if name == "vnc_wait":
            mode = args.get("mode", "stable")
            return c.post(f"/wait-{mode}", args)
        if name == "vnc_icon":
            op = args.get("op", "find")
            return c.post(f"/icon/{op}", args)
        if name == "vnc_input":
            op = args.get("op", "click")
            return c.post(f"/{op}", args)
        if name == "vnc_route":
            op = args.get("op", "run")
            return c.post(f"/route/{op}", args)
        if name == "vnc_ground":
            return c.post("/ground", args)
        if name == "vnc_batch":
            return c.post("/batch", args)
        return {"ok": False, "error": f"Unhandled vnc tool: {name}"}


def _write_msg(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve_stdio(backend: str = "desktop", vnc_host: str = "127.0.0.1", vnc_port: int = 5999, key_backend: str = "rfb") -> None:
    dispatcher = McpDispatcher(backend=backend, vnc_host=vnc_host, vnc_port=vnc_port, key_backend=key_backend)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req_id = None
        try:
            msg = json.loads(line)
            req_id = msg.get("id")
            method = msg.get("method", "")
            params = msg.get("params") or {}

            if method.startswith("notifications/"):
                continue
            if method == "initialize":
                client_proto = params.get("protocolVersion") or PROTOCOL_VERSION
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": client_proto if client_proto in ("2024-11-05", "2025-03-26", "2025-06-18") else PROTOCOL_VERSION,
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "deskpilot", "version": __version__},
                        },
                    }
                )
            elif method == "ping":
                _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "tools/list":
                _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {"tools": dispatcher.list_tools()}})
            elif method == "tools/call":
                tname = params.get("name", "")
                targs = params.get("arguments") or {}
                res = dispatcher.call_tool(tname, targs)
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                            "isError": not bool(res.get("ok", True)),
                        },
                    }
                )
            elif req_id is not None:
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    }
                )
        except Exception as exc:
            sys.stderr.write(f"[deskpilot-mcp] {exc}\n{traceback.format_exc()}\n")
            sys.stderr.flush()
            if req_id is not None:
                _write_msg(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32603, "message": str(exc)},
                    }
                )
