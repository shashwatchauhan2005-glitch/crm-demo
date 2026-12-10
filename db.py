"""Storage and the app clock.

Uses a SQLite file on your own computer, or Postgres when DATABASE_URL is set (needed on Vercel,
where files are not kept between requests).
"""
import os
import sqlite3
import threading
import time

import config

POSTGRES = bool(config.DATABASE_URL)

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS contacts (
  id {ID}, wa_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  property TEXT DEFAULT '', budget TEXT DEFAULT '', preferred_visit TEXT DEFAULT '',
  visit_at {REAL}, stage TEXT DEFAULT 'New', notes TEXT DEFAULT '',
  ai_enabled INTEGER DEFAULT 1, needs_human INTEGER DEFAULT 0, human_reason TEXT DEFAULT '',
  expecting TEXT DEFAULT '', opt_in INTEGER DEFAULT 0, stopped INTEGER DEFAULT 0,
  created_at {REAL} NOT NULL, last_in_at {REAL});
CREATE TABLE IF NOT EXISTS messages (
  id {ID}, contact_id INTEGER NOT NULL REFERENCES contacts(id),
  direction TEXT NOT NULL, sender TEXT NOT NULL, kind TEXT DEFAULT 'text', body TEXT NOT NULL,
  wa_id TEXT UNIQUE, status TEXT DEFAULT '', error TEXT DEFAULT '', created_at {REAL} NOT NULL);
CREATE INDEX IF NOT EXISTS idx_messages_contact ON messages(contact_id, id);
CREATE TABLE IF NOT EXISTS followups (
  id {ID}, contact_id INTEGER NOT NULL REFERENCES contacts(id),
  kind TEXT NOT NULL, due_at {REAL} NOT NULL, status TEXT DEFAULT 'pending',
  reason TEXT DEFAULT '', sent_at {REAL});
CREATE TABLE IF NOT EXISTS campaigns (
  id {ID}, name TEXT NOT NULL, template TEXT NOT NULL,
  audience TEXT NOT NULL, created_at {REAL} NOT NULL);
CREATE TABLE IF NOT EXISTS campaign_recipients (
  id {ID}, campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
  contact_id INTEGER NOT NULL REFERENCES contacts(id), status TEXT DEFAULT 'queued',
  message_id INTEGER, error TEXT DEFAULT '', UNIQUE(campaign_id, contact_id));
CREATE TABLE IF NOT EXISTS consent_log (
  id {ID}, contact_id INTEGER NOT NULL, action TEXT NOT NULL,
  source TEXT NOT NULL, created_at {REAL} NOT NULL);
CREATE TABLE IF NOT EXISTS knowledge (
  id {ID}, question TEXT NOT NULL, keywords TEXT NOT NULL, answer TEXT NOT NULL);
""".format(ID="SERIAL PRIMARY KEY" if POSTGRES else "INTEGER PRIMARY KEY",
           REAL="DOUBLE PRECISION" if POSTGRES else "REAL")

if POSTGRES:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    IntegrityError = psycopg.IntegrityError
    _pool = None
    _pool_lock = threading.Lock()

    def _get_pool():
        global _pool
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=4, open=True,
                                       check=ConnectionPool.check_connection,
                                       kwargs={"autocommit": True, "row_factory": dict_row})
            return _pool

    def _execute(sql, args, returning=False):
        if args:
            sql = sql.replace("%", "%%").replace("?", "%s")
        if returning:
            sql += " RETURNING id"
        with _get_pool().connection() as conn:
            cur = conn.execute(sql, args or None)
            fetched = cur.fetchall() if cur.description else []
            return fetched, cur.rowcount
else:
    IntegrityError = sqlite3.IntegrityError

    def _execute(sql, args, returning=False):
        conn = sqlite3.connect(config.DB_PATH, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            cur = conn.execute(sql, args)
            fetched = [dict(r) for r in cur.fetchall()]
            if returning:
                fetched = [{"id": cur.lastrowid}] if cur.rowcount else []
            return fetched, cur.rowcount
        finally:
            conn.close()


def rows(sql, *args):
    return [dict(r) for r in _execute(sql, args)[0]]


def one(sql, *args):
    found = rows(sql, *args)
    return found[0] if found else None


def run(sql, *args):
    """Run one write. Returns rows changed."""
    return _execute(sql, args)[1]


def insert(sql, *args):
    """Run one INSERT. Returns the new row's id, or None if nothing was inserted."""
    fetched, _ = _execute(sql, args, returning=True)
    return fetched[0]["id"] if fetched else None


def close():
    global _pool
    if POSTGRES and _pool:
        with _pool_lock:
            _pool.close(timeout=0.4)
            _pool = None


def init():
    if not POSTGRES:
        _execute("PRAGMA journal_mode=WAL", ())
    for statement in SCHEMA.split(";"):
        if statement.strip():
            _execute(statement, ())


def clear():
    for table in ("campaign_recipients", "campaigns", "followups", "messages",
                  "consent_log", "contacts", "knowledge", "settings"):
        run(f"DELETE FROM {table}")


# --- Clock. The demo can skip ahead to show follow-ups; live mode uses real time. ---
def now():
    if config.MODE == "live":
        return time.time()
    row = one("SELECT value FROM settings WHERE key='clock_offset'")
    return time.time() + (float(row["value"]) if row else 0)


def set_now(target):
    run("INSERT INTO settings(key, value) VALUES('clock_offset', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", str(target - time.time()))
