# Agent Skill Template for DeskPilot

Use this template inside your coding agent's skills/instructions folder so the model chooses the fastest, least intrusive path automatically.

## Tool Routing Order
1. Files, data, shell tasks -> direct CLI / Python (no GUI).
2. Websites and web apps -> browser MCP (Playwright / DevTools).
3. Native Windows desktop apps -> `deskpilot` MCP (`desktop_*` tools):
   - Always call `desktop_set_scope` first to pin to one dedicated monitor (`left`, `center`, or `right`) when working alongside a human. Use `all` only when full desktop control is explicitly granted.
   - Start with `desktop_windows` + `desktop_tree` (zero screenshots).
   - Prefer `desktop_set_value` and `desktop_click_element` (cursor-free patterns when available).
   - Fall back to `desktop_ocr`, `desktop_click_text`, `desktop_icon`, or `desktop_diff_crop` only for custom canvases or textless icons.
   - Group known sequences into a single `desktop_batch` call.
4. Isolated virtual displays / VMs -> `deskpilot` MCP (`vnc_*` tools). All vision and input stay strictly inside the VNC framebuffer and never steal the host cursor.

## Safety Rules
- Never loop more than 2 attempts on the same UI target; switch strategy or report the blocker.
- Respect `USER_INTERRUPTED`: if the human moves the mouse during a batch, stop immediately and ask before retrying.
- Use `dry_run: true` when testing new coordinates or routes.
