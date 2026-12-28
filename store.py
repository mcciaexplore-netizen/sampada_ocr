"""Sampada's own Postgres database and Google Sheet."""
from __future__ import annotations

import json
import logging
import os
import urllib.request
from pathlib import Path

import psycopg

READS_PER_MINUTE = 40  # shared by all phones, so a leaked access code cannot run up the Gemini bill
HEADERS = ["ID", "Name", "Address", "Sampada issue", "Read by", "Saved (IST)"]
_SELECT = """SELECT id, name, address, issue, source,
  to_char(created_at AT TIME ZONE 'Asia/Kolkata', 'YYYY-MM-DD HH24:MI') FROM sampada_records"""
_ready = False


def connect():
    """One connection per request; leaving the `with` block commits. DATABASE_URL is the pooled address."""
    global _ready
    c = psycopg.connect(os.environ["DATABASE_URL"], prepare_threshold=None, connect_timeout=10)
    if not _ready:
        c.execute("SELECT pg_advisory_xact_lock(hashtext('sampada_schema'))")
        for sql in sorted((Path(__file__).parent / "db" / "migrations").glob("*.sql")):
            c.execute(sql.read_text(encoding="utf-8"))
        c.commit()
        _ready = True
    return c


def under_limit() -> bool:
    """True if another read is allowed this minute."""
    with connect() as c:
        c.execute("LOCK TABLE scan_reads IN SHARE ROW EXCLUSIVE MODE")
        c.execute("DELETE FROM scan_reads WHERE t < now() - interval '1 hour'")
        allowed = c.execute("SELECT count(*) FROM scan_reads WHERE t > now() - interval '1 minute'").fetchone()[0] \
            < READS_PER_MINUTE
        if allowed:
            c.execute("INSERT INTO scan_reads DEFAULT VALUES")
    return allowed


def save(name: str, address: str, issue: str, source: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO sampada_records (name, address, issue, source) VALUES (%s, %s, %s, %s)",
                  (name, address, issue, source))


def records() -> list[tuple]:
    with connect() as c:
        return c.execute(_SELECT + " ORDER BY id").fetchall()


def sync_sheet() -> str:
    """Send every row not yet in the sheet: "ok", "off" (no sheet set up) or "failed" (kept for next time)."""
    url = os.getenv("APPS_SCRIPT_URL")
    if not url:
        return "off"
    with connect() as c:
        rows = c.execute(_SELECT + " WHERE synced_at IS NULL ORDER BY id LIMIT 200").fetchall()
    if not rows:
        return "ok"
    body = {"secret": os.getenv("APPS_SCRIPT_SECRET", ""), "headers": HEADERS, "rows": rows}
    try:
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            reply = json.load(r)
        if reply.get("status") != "ok":
            raise ValueError(reply.get("message"))
    except Exception as e:
        logging.error("sheet %s", e)
        return "failed"
    with connect() as c:
        c.execute("UPDATE sampada_records SET synced_at = now() WHERE id = ANY(%s)", ([r[0] for r in rows],))
    return "ok"
