"""Each person's private records and Google Sheet, against a real Postgres. It EMPTIES the tables, so it only
runs on a database on this computer:

    $env:TEST_DATABASE_URL = "postgresql://user@127.0.0.1:5432/sampada_test"
    .venv\\Scripts\\python tests\\test_people.py
"""
import base64
import io
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

URL = os.getenv("TEST_DATABASE_URL", "")
if not URL:
    print("Skipped: set TEST_DATABASE_URL to an empty Postgres database on this computer.")
    sys.exit(0)
if urlsplit(URL).hostname not in ("127.0.0.1", "localhost"):
    sys.exit("Refused: TEST_DATABASE_URL must point at this computer, as the tables are emptied.")

sys.path.insert(0, str(Path(__file__).parent.parent))
# set before app.py loads .env, so nothing here can reach the live database, Gemini or Google
os.environ.update(DATABASE_URL=URL, ACCESS_CODE="test-code-123456", SESSION_SECRET="s" * 32,
                  GEMINI_API_KEY="", APPS_SCRIPT_URL="http://stub.invalid", APPS_SCRIPT_SECRET="x")

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

import app  # noqa: E402
import store  # noqa: E402

SHEET_A, SHEET_B = "A" * 40, "B" * 40
PHOTO = {"image": base64.b64encode(b"x" * 2000).decode()}

# ---------------------------------------------------------------- a stand-in for Google

SHEETS: dict = {}   # sheet id -> {row id: row}
BROKEN: set = set()  # sheets Google refuses
DURING: list = []    # run once while a request is "in flight"


def google(sheet, rows=(), remove=()):
    if DURING:
        DURING.pop()()
    if sheet in BROKEN:
        return "failed", "Share the sheet", {}
    tab = SHEETS.setdefault(sheet, {})
    for record_id in remove:
        tab.pop(record_id, None)
    for row in rows:
        tab[row[0]] = list(row)
    return "ok", "", {}


store._post = google


def card(name, issue="May 2027"):
    return {"name": name, "address": "1 Sample Road, Pune 411000", "issue": issue}


def reads(name):
    """The next scan reads this card."""
    app.reader.read = lambda data: []
    app.sampada.parse = lambda lines: (card(name), [])


def person(name):
    c = TestClient(app.app, base_url="https://testserver")
    assert c.post("/api/login", json={"name": name, "code": "test-code-123456"}).status_code == 200
    return c


def scan(c, name):
    reads(name)
    r = c.post("/api/scan", json=PHOTO)
    assert r.status_code == 200, r.text
    return r.json()


def save(c, record, name, sheet=""):
    return c.post("/api/records", json={"id": record, **card(name), "sheet": sheet})


def connect(c, sheet):
    r = c.post("/api/sheet", json={"sheet": sheet})
    assert r.status_code == 200, r.text
    return r.json()


def listed(c, sheet=""):
    return c.get("/api/records", params={"sheet": sheet}).json()


def names(c):
    return sorted(row[1] for row in listed(c)["rows"])


def in_sheet(sheet):
    return sorted(row[1] for row in SHEETS.get(sheet, {}).values())


def fresh():
    with store.connect() as c:
        c.execute("TRUNCATE sampada_records, sampada_removals, scan_reads RESTART IDENTITY")
    SHEETS.clear()
    BROKEN.clear()
    DURING.clear()


def raw():
    with store.connect() as c:
        return c.execute("SELECT * FROM sampada_records ORDER BY id").fetchall()


# ---------------------------------------------------------------- tests

def test_one_person_cannot_see_edit_or_delete_anothers_record():
    fresh()
    asha, ravi = person("Asha"), person("Ravi")
    record = scan(asha, "Asha's Reader")["id"]
    assert save(asha, record, "Asha's Reader", SHEET_A).status_code == 200
    before = raw()

    assert names(ravi) == [] and listed(ravi)["counts"] == {"scanned": 0, "saved": 0, "inSheet": 0}
    assert ravi.get("/api/check", params={"sheet": SHEET_A}).json()["counts"]["inSheet"] == 0
    book = load_workbook(io.BytesIO(ravi.get("/api/export").content)).active
    assert book.max_row == 1
    assert save(ravi, record, "Changed by Ravi", SHEET_B).status_code == 404
    assert ravi.delete(f"/api/records/{record}").json() == {"deleted": False}
    assert ravi.delete(f"/api/records/{record}?unsaved=true").json() == {"deleted": False}
    ravi.post("/api/sync", json={})

    assert raw() == before and in_sheet(SHEET_A) == ["Asha's Reader"]
    assert names(asha) == ["Asha's Reader"]


def test_the_same_name_is_the_same_workspace_on_any_device():
    fresh()
    scan(person("Asha Kulkarni"), "One")
    assert names(person("  asha   KULKARNI ")) == ["One"]
    assert names(person("Asha")) == []
    scan(person("\u0906\u0936\u093e"), "Two")  # Marathi names stay different people
    assert names(person("\u0930\u0935\u0940")) == [] and names(person("\u0906\u0936\u093e")) == ["Two"]


def test_already_saved_is_per_person():
    fresh()
    asha, ravi = person("Asha"), person("Ravi")
    first = scan(asha, "Same Card")
    save(asha, first["id"], "Same Card")
    assert scan(asha, "Same Card") | {"doubts": []} == {**first, "saved": True, "doubts": []}
    other = scan(ravi, "Same Card")
    assert other["saved"] is False and other["id"] != first["id"]


def test_connect_sends_only_that_persons_unsent_records_all_of_them():
    fresh()
    asha, ravi = person("Asha"), person("Ravi")
    for n in range(205):  # more than one batch
        store.save("asha", store.add("asha", f"Reader {n}", "Pune", "May 2027", "ocr")[0],
                   f"Reader {n}", "Pune", "May 2027", "")
    save(ravi, scan(ravi, "Ravi's Reader")["id"], "Ravi's Reader")
    assert connect(asha, SHEET_A) == {"id": SHEET_A, "connected": True, "status": "ok", "message": ""}
    assert len(SHEETS[SHEET_A]) == 205 and "Ravi's Reader" not in in_sheet(SHEET_A)
    assert listed(asha, SHEET_A)["counts"] == {"scanned": 205, "saved": 205, "inSheet": 205}
    connect(asha, SHEET_B)
    assert in_sheet(SHEET_B) == []  # already sent, so they stay where they are


def test_a_record_keeps_the_sheet_it_went_to():
    fresh()
    asha = person("Asha")
    record = scan(asha, "Keeper")["id"]
    save(asha, record, "Keeper", SHEET_A)
    save(asha, record, "Keeper Corrected", SHEET_B)
    assert in_sheet(SHEET_A) == ["Keeper Corrected"] and in_sheet(SHEET_B) == []
    save(asha, record, "Keeper Again", "")  # sheet disconnected in this browser
    assert in_sheet(SHEET_A) == ["Keeper Again"]
    assert asha.delete(f"/api/records/{record}").json()["sheet"] == "ok"
    assert in_sheet(SHEET_A) == []


def test_failed_sends_and_deletes_are_retried_by_sync():
    fresh()
    asha = person("Asha")
    record = scan(asha, "Retry")["id"]
    BROKEN.add(SHEET_A)
    assert save(asha, record, "Retry", SHEET_A).json()["sheet"] == "failed"
    assert asha.post("/api/sync", json={}).json() == {"sheet": "failed", "message": "Share the sheet"}
    BROKEN.clear()
    assert asha.post("/api/sync", json={}).json() == {"sheet": "ok", "message": ""}
    assert in_sheet(SHEET_A) == ["Retry"]

    BROKEN.add(SHEET_A)
    assert asha.delete(f"/api/records/{record}").json()["sheet"] == "failed"
    assert in_sheet(SHEET_A) == ["Retry"] and names(asha) == []
    BROKEN.clear()
    asha.post("/api/sync", json={})
    assert in_sheet(SHEET_A) == []
    assert asha.post("/api/sync", json={}).json() == {"sheet": "none", "message": ""}


def test_a_delete_or_an_edit_while_sending_is_not_lost():
    fresh()
    asha = person("Asha")
    record = scan(asha, "Racer")["id"]
    DURING.append(lambda: store.delete("asha", record, False))  # deleted before Google has the row
    save(asha, record, "Racer", SHEET_A)
    assert in_sheet(SHEET_A) == []

    record = scan(asha, "Editor")["id"]
    DURING.append(lambda: store.save("asha", record, "Edited Since", "Pune", "May 2027", SHEET_A))
    save(asha, record, "Editor", SHEET_A)
    assert listed(asha, SHEET_A)["counts"]["inSheet"] == 0  # the newer text is still to be sent
    asha.post("/api/sync", json={})
    assert in_sheet(SHEET_A) == ["Edited Since"]


def test_records_from_before_sign_in_are_left_alone():
    fresh()
    with store.connect() as c:  # as the old app wrote them: no owner; one in a sheet, one still waiting
        c.execute("INSERT INTO sampada_records (name, address, issue, source, saved_at, sheet_id, synced_at) VALUES "
                  "('Old Sent', 'Pune', '', 'ocr', now(), %s, now()), ('Old Waiting', 'Pune', '', 'ocr', now(), %s, NULL), "
                  "('Old Unsaved', 'Pune', '', 'ocr', NULL, '', NULL)", (SHEET_A, SHEET_A))
    SHEETS[SHEET_A] = {1: [1, "Old Sent"]}
    before = raw()
    asha = person("Asha")
    connect(asha, SHEET_A)
    asha.post("/api/sync", json={})
    assert asha.delete("/api/records/1").json() == {"deleted": False}
    assert save(asha, 2, "Mine now").status_code == 404
    record = scan(asha, "New")["id"]
    save(asha, record, "New", SHEET_A)
    assert names(asha) == ["New"] and raw()[:3] == before
    assert in_sheet(SHEET_A) == ["New", "Old Sent"]  # the old row is not overwritten


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("All private-workspace tests passed.")
