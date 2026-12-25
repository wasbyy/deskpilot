"""SQLite (WAL) UI State Transition Graph, privacy-safe screen signatures, quarantine, and irreversible WAL."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time

import cv2
import numpy as np

_SENSITIVE_TITLE_RE = re.compile(
    r"password|пароль|passcode|login|log in|sign in|signin|вход|авторизац|оплат|checkout|payment|otp|2fa|cvv|пин[\s-]*код",
    re.IGNORECASE,
)


def _norm_title(title: str) -> str:
    return re.sub(r"\d+", "#", (title or "").strip())[:120]


def compute_desktop_sig(win_info: dict | None, uia_elements: list[dict] | None = None) -> dict:
    """Compute a privacy-safe structural screen signature (never stores typed user text or passwords)."""
    win = win_info or {}
    cls = str(win.get("class") or "")
    title = str(win.get("title") or "")
    title_mask = _norm_title(title)
    sensitive = bool(_SENSITIVE_TITLE_RE.search(title))
    tokens: list[str] = []
    for el in uia_elements or []:
        if el.get("is_password"):
            sensitive = True
        aid = str(el.get("automation_id") or "")
        ctype = str(el.get("type") or "")
        tokens.append(f"{ctype}:{aid[:32]}")
    tokens.sort()
    raw = f"{cls}|{title_mask}|" + ",".join(tokens[:60])
    sig = hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:12]
    return {"sig": sig, "kind": "desktop", "sensitive": sensitive, "title_mask": title_mask, "class": cls}


def dhash64(frame_bgr: np.ndarray, ignore_bottom_px: int = 48) -> int:
    """Compute a 64-bit difference hash with optional bottom taskbar masking."""
    h_full, w = frame_bgr.shape[:2]
    h = max(8, h_full - max(0, int(ignore_bottom_px)))
    crop = frame_bgr[:h, :w]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    diff = small[:, 1:] > small[:, :-1]
    val = 0
    for bit in diff.flatten():
        val = (val << 1) | (1 if bit else 0)
    return int(val)


def hamming_distance(a: int, b: int) -> int:
    return int((int(a) ^ int(b)).bit_count())


def compute_vnc_sig(
    frame_bgr: np.ndarray,
    ocr_lines: list[dict] | None = None,
    ignore_bottom_px: int = 48,
) -> dict:
    """Compute a masked 64-bit dHash + top anchor OCR tokens for pixel-only VNC screens."""
    dh = dhash64(frame_bgr, ignore_bottom_px=ignore_bottom_px)
    anchors: list[str] = []
    sensitive = False
    for ln in ocr_lines or []:
        txt = str(ln.get("text") or "").strip()
        if _SENSITIVE_TITLE_RE.search(txt):
            sensitive = True
        if len(txt) >= 3 and len(anchors) < 3:
            anchors.append(_norm_title(txt)[:32])
    sig = hashlib.sha1(f"{dh:016x}|{'|'.join(anchors)}".encode("utf-8")).hexdigest()[:12]
    return {"sig": sig, "kind": "vnc", "dhash": f"{dh:016x}", "anchors": anchors, "sensitive": sensitive}


class UIStateGraph:
    """Persistent SQLite WAL store for verified UI edges, quarantine status, and irreversible action WAL."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS states (
                    sig TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    dhash TEXT,
                    meta_json TEXT NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS edges (
                    name TEXT PRIMARY KEY,
                    from_sig TEXT NOT NULL,
                    to_sig TEXT,
                    selector_json TEXT NOT NULL,
                    anchor_json TEXT,
                    norm_xy_json TEXT,
                    ref_size_json TEXT,
                    ok_count INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    consec_fails INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    updated_at INTEGER NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS wal_intents (
                    wal_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    step_idx INTEGER NOT NULL,
                    step_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    state_sig_before TEXT,
                    status TEXT NOT NULL,
                    detail TEXT,
                    ts INTEGER NOT NULL
                )
                """
            )

    def upsert_state(self, state_info: dict) -> bool:
        if state_info.get("sensitive"):
            return False
        now = int(time.time())
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO states (sig, kind, dhash, meta_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(sig) DO UPDATE SET meta_json=excluded.meta_json, dhash=excluded.dhash, updated_at=excluded.updated_at
                """,
                (
                    state_info["sig"],
                    state_info.get("kind", "desktop"),
                    state_info.get("dhash"),
                    json.dumps(state_info, ensure_ascii=False),
                    now,
                ),
            )
        return True

    def save_edge(
        self,
        name: str,
        from_sig: str,
        selector: dict,
        to_sig: str | None = None,
        anchor: dict | None = None,
        norm_xy: list[float] | None = None,
        ref_size: list[int] | None = None,
        sensitive: bool = False,
    ) -> bool:
        # На экранах ввода паролей и оплаты кэширование координат и маршрутов отключено
        if sensitive:
            return False
        now = int(time.time())
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO edges (name, from_sig, to_sig, selector_json, anchor_json, norm_xy_json, ref_size_json, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                ON CONFLICT(name) DO UPDATE SET
                    from_sig=excluded.from_sig,
                    to_sig=COALESCE(excluded.to_sig, edges.to_sig),
                    selector_json=excluded.selector_json,
                    anchor_json=excluded.anchor_json,
                    norm_xy_json=excluded.norm_xy_json,
                    ref_size_json=excluded.ref_size_json,
                    consec_fails=0,
                    status='ACTIVE',
                    updated_at=excluded.updated_at
                """,
                (
                    name,
                    from_sig,
                    to_sig,
                    json.dumps(selector, ensure_ascii=False),
                    json.dumps(anchor, ensure_ascii=False) if anchor else None,
                    json.dumps(norm_xy) if norm_xy else None,
                    json.dumps(ref_size) if ref_size else None,
                    now,
                ),
            )
        return True

    def get_edge(self, name: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM edges WHERE name = ?", (name,)).fetchone()
        if not row:
            return None
        return {
            "name": row["name"],
            "from_sig": row["from_sig"],
            "to_sig": row["to_sig"],
            "selector": json.loads(row["selector_json"]),
            "anchor": json.loads(row["anchor_json"]) if row["anchor_json"] else None,
            "norm_xy": json.loads(row["norm_xy_json"]) if row["norm_xy_json"] else None,
            "ref_size": json.loads(row["ref_size_json"]) if row["ref_size_json"] else None,
            "ok_count": row["ok_count"],
            "fail_count": row["fail_count"],
            "consec_fails": row["consec_fails"],
            "status": row["status"],
            "updated_at": row["updated_at"],
        }

    def record_edge_outcome(self, name: str, ok: bool, to_sig: str | None = None, quarantine_after: int = 2) -> str | None:
        now = int(time.time())
        with self._lock, self._conn:
            row = self._conn.execute("SELECT consec_fails, status FROM edges WHERE name = ?", (name,)).fetchone()
            if not row:
                return None
            if ok:
                self._conn.execute(
                    """
                    UPDATE edges
                    SET ok_count = ok_count + 1, consec_fails = 0, status = 'ACTIVE',
                        to_sig = COALESCE(?, to_sig), updated_at = ?
                    WHERE name = ?
                    """,
                    (to_sig, now, name),
                )
                return "ACTIVE"
            fails = int(row["consec_fails"]) + 1
            new_status = "STALE" if fails >= quarantine_after else str(row["status"])
            self._conn.execute(
                """
                UPDATE edges
                SET fail_count = fail_count + 1, consec_fails = ?, status = ?, updated_at = ?
                WHERE name = ?
                """,
                (fails, new_status, now, name),
            )
            return new_status

    def find_similar_dhash(self, target_dhash_hex: str, max_distance: int = 4) -> list[dict]:
        target = int(target_dhash_hex, 16)
        with self._lock:
            rows = self._conn.execute("SELECT sig, dhash, meta_json FROM states WHERE dhash IS NOT NULL").fetchall()
        matches = []
        for r in rows:
            dist = hamming_distance(target, int(r["dhash"], 16))
            if dist <= max_distance:
                matches.append({"sig": r["sig"], "distance": dist, "meta": json.loads(r["meta_json"])})
        matches.sort(key=lambda m: m["distance"])
        return matches

    def write_wal_intent(self, wal_id: str, batch_id: str, step_idx: int, step_id: str, action: str, state_sig_before: str | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO wal_intents (wal_id, batch_id, step_idx, step_id, action, state_sig_before, status, ts)
                VALUES (?, ?, ?, ?, ?, ?, 'INTENT', ?)
                """,
                (wal_id, batch_id, int(step_idx), step_id, action, state_sig_before, int(time.time())),
            )

    def update_wal_status(self, wal_id: str, status: str, detail: str = "") -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE wal_intents SET status = ?, detail = ?, ts = ? WHERE wal_id = ?",
                (status, detail[:300], int(time.time()), wal_id),
            )

    def list_wal(self, batch_id: str | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            if batch_id:
                rows = self._conn.execute(
                    "SELECT * FROM wal_intents WHERE batch_id = ? ORDER BY step_idx ASC", (batch_id,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM wal_intents ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
