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


def add(owner: str, name: str, address: str, issue: str, source: str) -> tuple[int, bool]:
    """Back up a card once per person: the same card read again (spacing and punctuation aside) is the same record.
    Returns (id, was it already saved)."""
    same = "lower(regexp_replace({}, '[[:space:][:punct:]]', '', 'g'))"
    with connect() as c:
        found = c.execute(f"SELECT id, saved_at IS NOT NULL FROM sampada_records WHERE owner = %s AND "
                          f"{same.format('name')} = {same.format('%s::text')} AND "
                          f"{same.format('address')} = {same.format('%s::text')} AND issue = %s ORDER BY id LIMIT 1",
                          (owner, name, address, issue)).fetchone()
        if found:
            return found[0], found[1]
        return c.execute("INSERT INTO sampada_records (owner, name, address, issue, source) VALUES (%s, %s, %s, %s, %s) "
                         "RETURNING id", (owner, name, address, issue, source)).fetchone()[0], False


def delete(owner: str, record_id: int, unsaved_only: bool) -> str | None:
    """Remove this person's card. Returns the sheet it may be in ("" for none), or None if nothing was removed.
    A row that may be in a sheet is queued, so it is taken out even if Google does not answer now."""
    with connect() as c:
        row = c.execute("DELETE FROM sampada_records WHERE id = %s AND owner = %s AND (NOT %s OR saved_at IS NULL) "
                        "RETURNING sheet_id", (record_id, owner, unsaved_only)).fetchone()
        if row and row[0]:
            c.execute("INSERT INTO sampada_removals (sheet_id, record_id, owner) VALUES (%s, %s, %s)",
                      (row[0], record_id, owner))
    return None if row is None else row[0]


def save(owner: str, record_id: int, name: str, address: str, issue: str, sheet: str) -> str | None:
    """The person checked it: keep their corrections and queue it for its sheet. A record stays with the first
    sheet it was given. Returns that sheet ("" for none), or None if this person has no such card."""
    with connect() as c:
        row = c.execute("UPDATE sampada_records SET name = %s, address = %s, issue = %s, "
                        "sheet_id = CASE WHEN sheet_id = '' THEN %s ELSE sheet_id END, saved_at = now(), "
                        "synced_at = NULL WHERE id = %s AND owner = %s RETURNING sheet_id",
                        (name, address, issue, sheet, record_id, owner)).fetchone()
    return None if row is None else row[0]


def adopt(owner: str, sheet: str) -> None:
    """The cards this person saved with no sheet connected go to the one now connected."""
    with connect() as c:
        c.execute("UPDATE sampada_records SET sheet_id = %s WHERE owner = %s AND saved_at IS NOT NULL AND sheet_id = ''",
                  (sheet, owner))


def summary(owner: str, sheet: str) -> dict:
    """This person's cards: scanned, saved, and written to this sheet (to any sheet, if none is connected)."""
    with connect() as c:
        scanned, saved, written = c.execute(
            "SELECT count(*), count(saved_at), count(*) FILTER (WHERE synced_at IS NOT NULL AND (%s = '' OR sheet_id = %s)) "
            "FROM sampada_records WHERE owner = %s", (sheet, sheet, owner)).fetchone()
    return {"scanned": scanned, "saved": saved, "inSheet": written}


def records(owner: str, limit: int | None = None) -> list[tuple]:
    """This person's cards, newest first, in the order of TABLE_HEADERS."""
    with connect() as c:
        return c.execute(f"SELECT {_COLUMNS}, CASE WHEN saved_at IS NULL THEN '' ELSE 'Yes' END, "
                         "CASE WHEN synced_at IS NULL THEN '' ELSE 'Yes' END "
                         "FROM sampada_records WHERE owner = %s ORDER BY id DESC LIMIT %s", (owner, limit)).fetchall()


def _post(sheet: str, **body) -> tuple[str, str, dict]:
    """Send one request to the Apps Script: ("ok" or "failed", why, its reply)."""
    body = {"secret": os.getenv("APPS_SCRIPT_SECRET", ""), "sheetId": sheet, "headers": HEADERS, **body}
    try:
        req = urllib.request.Request(os.environ["APPS_SCRIPT_URL"], data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=45) as r:
            reply = json.load(r)
        status, message = reply.get("status"), str(reply.get("message", ""))[:300]
    except Exception as e:
        logging.error("sheet %s", e)
        return "failed", "Google did not answer.", {}
    if status == "ok" and reply.get("version") != 2:  # an older copy does not protect other "Sampada" tabs
        return "failed", "The Apps Script is an old copy. Paste the new one and deploy it as a New version.", reply
    return ("ok" if status == "ok" else "failed"), message, reply


def sync_sheet(sheet: str) -> tuple[str, str]:
    """Write this sheet's unwritten rows and take out its deleted ones. Status: "ok", "none" (no sheet given),
    "off" (server has no sheet link) or "failed" (kept for next time); the text says why. With nothing to send it
    still checks access."""
    if not os.getenv("APPS_SCRIPT_URL"):
        return "off", ""
    if not sheet:
        return "none", ""
    while True:
        with connect() as c:  # owner <> '': records from before sign-in are left as they are
            rows = c.execute(f"SELECT {_COLUMNS}, saved_at, owner FROM sampada_records WHERE saved_at IS NOT NULL "
                             "AND synced_at IS NULL AND sheet_id = %s AND owner <> '' ORDER BY id LIMIT 200",
                             (sheet,)).fetchall()
            gone = [r[0] for r in c.execute("SELECT record_id FROM sampada_removals WHERE sheet_id = %s", (sheet,))]
        status, message, _ = _post(sheet, rows=[r[:-2] for r in rows], remove=gone)
        if status != "ok":
            return status, message
        deleted_meanwhile = False
        with connect() as c:
            c.execute("DELETE FROM sampada_removals WHERE sheet_id = %s AND record_id = ANY(%s)", (sheet, gone))
            for *row, saved_at, owner in rows:
                # a card saved again while this was on its way stays unsent
                if c.execute("UPDATE sampada_records SET synced_at = now() WHERE id = %s AND saved_at = %s",
                             (row[0], saved_at)).rowcount:
                    continue
                # and one deleted while on its way has just been written back, so it is queued again
                deleted_meanwhile |= c.execute(
                    "INSERT INTO sampada_removals (sheet_id, record_id, owner) SELECT %s, %s, %s "
                    "WHERE NOT EXISTS (SELECT 1 FROM sampada_records WHERE id = %s)",
                    (sheet, row[0], owner, row[0])).rowcount == 1
        if not deleted_meanwhile and len(rows) < 200:
            return status, message


def sync_mine(owner: str) -> tuple[str, str]:
    """Retry everything of this person's that is waiting for a sheet. "none" if nothing was waiting."""
    if not os.getenv("APPS_SCRIPT_URL"):
        return "off", ""
    with connect() as c:
        sheets = [r[0] for r in c.execute(
            "SELECT sheet_id FROM sampada_records WHERE owner = %s AND saved_at IS NOT NULL AND synced_at IS NULL "
            "AND sheet_id <> '' UNION SELECT sheet_id FROM sampada_removals WHERE owner = %s", (owner, owner))]
    results = [sync_sheet(s) for s in sheets]  # one refusing sheet does not hold up the others
    return next((r for r in results if r[0] != "ok"), ("ok" if sheets else "none", ""))
