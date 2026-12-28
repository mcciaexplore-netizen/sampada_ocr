"""Sampada's own Postgres database and Google Sheet."""
from __future__ import annotations

import json
import logging
import os
import urllib.request
from pathlib import Path

import psycopg

READS_PER_MINUTE = 40  # shared by all phones, so a leaked access code cannot run up the Gemini bill
HEADERS = ["ID", "Name", "Address", "Sampada issue", "Read by", "Scanned (IST)"]  # the Google Sheet's columns
TABLE_HEADERS = HEADERS + ["Saved", "In sheet"]                                     # the app's table and Excel file
_COLUMNS = """id, name, address, issue, source,
  to_char(created_at AT TIME ZONE 'Asia/Kolkata', 'YYYY-MM-DD HH24:MI')"""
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


def add(name: str, address: str, issue: str, source: str) -> tuple[int, bool]:
    """Back up a card once: the same card read again (spacing and punctuation aside) is the same record.
    Returns (id, was it already saved)."""
    same = "lower(regexp_replace({}, '[[:space:][:punct:]]', '', 'g'))"
    with connect() as c:
        found = c.execute(f"SELECT id, saved_at IS NOT NULL FROM sampada_records WHERE {same.format('name')} = "
                          f"{same.format('%s::text')} AND {same.format('address')} = {same.format('%s::text')} "
                          "AND issue = %s ORDER BY id LIMIT 1", (name, address, issue)).fetchone()
        if found:
            return found[0], found[1]
        return c.execute("INSERT INTO sampada_records (name, address, issue, source) VALUES (%s, %s, %s, %s) RETURNING id",
                         (name, address, issue, source)).fetchone()[0], False


def delete(record_id: int, unsaved_only: bool) -> str | None:
    """Remove a card. Returns the sheet it may be in ("" for none), or None if nothing was removed."""
    with connect() as c:
        row = c.execute("DELETE FROM sampada_records WHERE id = %s AND (NOT %s OR saved_at IS NULL) RETURNING sheet_id",
                        (record_id, unsaved_only)).fetchone()
    return None if row is None else row[0]


def save(record_id: int, name: str, address: str, issue: str, sheet: str) -> bool:
    """The person checked it: keep their corrections and queue it for their sheet. False if there is no such card."""
    with connect() as c:
        return c.execute("UPDATE sampada_records SET name = %s, address = %s, issue = %s, sheet_id = %s, "
                         "saved_at = now(), synced_at = NULL WHERE id = %s",
                         (name, address, issue, sheet, record_id)).rowcount == 1


def adopt(sheet: str) -> None:
    """Cards saved while no sheet was connected go to the first sheet that is."""
    with connect() as c:
        c.execute("UPDATE sampada_records SET sheet_id = %s WHERE saved_at IS NOT NULL AND sheet_id = ''", (sheet,))


def summary(sheet: str) -> dict:
    """Cards scanned, saved, and written to this sheet (to any sheet, if none is connected)."""
    with connect() as c:
        scanned, saved, written = c.execute(
            "SELECT count(*), count(saved_at), count(*) FILTER (WHERE synced_at IS NOT NULL AND (%s = '' OR sheet_id = %s)) "
            "FROM sampada_records", (sheet, sheet)).fetchone()
    return {"scanned": scanned, "saved": saved, "inSheet": written}


def records(limit: int | None = None) -> list[tuple]:
    """Every card, newest first, in the order of TABLE_HEADERS."""
    with connect() as c:
        return c.execute(f"SELECT {_COLUMNS}, CASE WHEN saved_at IS NULL THEN '' ELSE 'Yes' END, "
                         "CASE WHEN synced_at IS NULL THEN '' ELSE 'Yes' END "
                         "FROM sampada_records ORDER BY id DESC LIMIT %s", (limit,)).fetchall()


def _post(sheet: str, **body) -> tuple[str, str, dict]:
    """Send one request to the Apps Script: ("ok" or "failed", why, its reply)."""
    body = {"secret": os.getenv("APPS_SCRIPT_SECRET", ""), "sheetId": sheet, "headers": HEADERS, **body}
    try:
        req = urllib.request.Request(os.environ["APPS_SCRIPT_URL"], data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            reply = json.load(r)
        status, message = reply.get("status"), str(reply.get("message", ""))[:300]
    except Exception as e:
        logging.error("sheet %s", e)
        return "failed", "Google did not answer.", {}
    return ("ok" if status == "ok" else "failed"), message, reply


def sync_sheet(sheet: str) -> tuple[str, str]:
    """Write this sheet's unwritten rows. Status: "ok", "none" (no sheet given), "off" (server has no sheet link)
    or "failed" (rows are kept for next time); the text says why. With nothing to write it still checks access."""
    if not os.getenv("APPS_SCRIPT_URL"):
        return "off", ""
    if not sheet:
        return "none", ""
    with connect() as c:
        rows = c.execute(f"SELECT {_COLUMNS} FROM sampada_records WHERE saved_at IS NOT NULL AND synced_at IS NULL "
                         "AND sheet_id = %s ORDER BY id LIMIT 200", (sheet,)).fetchall()
    status, message, _ = _post(sheet, rows=rows)
    if status == "ok":
        with connect() as c:
            c.execute("UPDATE sampada_records SET synced_at = now() WHERE id = ANY(%s)", ([r[0] for r in rows],))
    return status, message


def remove_from_sheet(sheet: str, record_id: int) -> tuple[str, str]:
    """Take a deleted card's row out of its sheet."""
    if not os.getenv("APPS_SCRIPT_URL"):
        return "off", ""
    status, message, reply = _post(sheet, rows=[], remove=[record_id])
    if status == "ok" and "removed" not in reply:  # an older copy of the script ignores "remove"
        return "failed", "The Apps Script is an old copy. Paste the new one and deploy it."
    return status, message
