"""
loaniq_store.py - safe local lead storage + owner-PIN gate for the loaniq Streamlit app (no Streamlit import).

Why: the old local fallback read the whole .xlsx, appended one row in memory and wrote the whole file back. Two visitors
at the same moment each wrote their own copy, so one lead was lost. SQLite in WAL mode appends rows atomically.
The column set is the same LEAD_COLUMNS the app already sends to Google Sheets / Supabase, so every store looks alike.
"""
from __future__ import annotations

import hmac
import re
import sqlite3
import threading
import time
from pathlib import Path

_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def xl_safe(val) -> str:
    """Neutralise spreadsheet formulas ('=cmd', '+1', '-1', '@x') and control characters before a value reaches Excel or Sheets."""
    s = _ILLEGAL.sub("", str(val if val is not None else ""))
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def sanitize_tag(val, max_len: int = 60) -> str:
    """UTM tags and similar free text from the URL: letters, digits and _ - . only."""
    return re.sub(r"[^A-Za-z0-9_\-.]", "", str(val or ""))[:max_len]


class SqliteLeadStore:
    def __init__(self, db_path, columns: list[str]):
        self.path = str(db_path)
        self.cols = list(columns)
        self._lock = threading.Lock()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS leads (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                      + ", ".join(f'"{k}" TEXT' for k in self.cols) + ")")
            c.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=20000")
        return c

    def add(self, row: dict) -> int:
        vals = [xl_safe(row.get(k, "")) if isinstance(row.get(k, ""), str) else ("" if row.get(k) is None else str(row.get(k))) for k in self.cols]
        sql = f'INSERT INTO leads ({", ".join(chr(34) + k + chr(34) for k in self.cols)}) VALUES ({", ".join("?" * len(self.cols))})'
        with self._lock:
            c = self._conn()
            try:
                cur = c.execute(sql, vals)
                return int(cur.lastrowid)
            finally:
                c.close()

    def count(self) -> int:
        c = self._conn()
        try:
            return int(c.execute("SELECT COUNT(*) FROM leads").fetchone()[0])
        finally:
            c.close()

    def rows(self, limit: int = 100000) -> list[dict]:
        c = self._conn()
        try:
            c.row_factory = sqlite3.Row
            return [{k: r[k] for k in self.cols} for r in c.execute("SELECT * FROM leads ORDER BY id DESC LIMIT ?", (int(limit),))]
        finally:
            c.close()

    def import_once(self, tag: str, rows: list[dict]) -> int:
        """Import legacy rows (for example the old .xlsx) a single time. Returns how many were added."""
        c = self._conn()
        try:
            if c.execute("SELECT 1 FROM meta WHERE k=?", (f"imported:{tag}",)).fetchone():
                return 0
        finally:
            c.close()
        n = 0
        for r in reversed(rows):  # old file is newest-first in the owner view; keep time order
            self.add(r)
            n += 1
        c = self._conn()
        try:
            c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", (f"imported:{tag}", str(n)))
        finally:
            c.close()
        return n


class OwnerGate:
    """Constant-time PIN check with lock-out (default: 6 wrong tries -> 15 minutes). One shared instance per process."""

    def __init__(self, pin: str, max_tries: int = 6, lock_minutes: int = 15):
        self.pin = pin or ""
        self.max_tries = max_tries
        self.lock = lock_minutes * 60
        self._fails: list[float] = []
        self._mu = threading.Lock()

    def check(self, attempt: str) -> tuple[bool, str]:
        if not self.pin:
            return False, "Owner PIN is not configured."
        now = time.time()
        with self._mu:
            self._fails = [t for t in self._fails if now - t < self.lock]
            if len(self._fails) >= self.max_tries:
                return False, "Too many wrong attempts. Try again in a few minutes."
            if hmac.compare_digest(str(attempt).encode(), self.pin.encode()):
                self._fails.clear()
                return True, ""
            self._fails.append(now)
        return False, "Invalid owner PIN."
