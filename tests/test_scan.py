"""Run: .venv\\Scripts\\python tests\\test_scan.py   (no database, network or OCR model needed)"""
import base64
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.update(ACCESS_CODE="test-code-123456", SESSION_SECRET="s" * 32, DATABASE_URL="postgresql://unused",
                  GEMINI_API_KEY="test", APPS_SCRIPT_URL="")

import sampada


def test_issue():
    assert sampada.clean_issue("60 | SAMPADA | AUGUST 2026") == "August 2026"
    assert sampada.clean_issue("June - July 2026") == "June-July 2026"
    assert sampada.clean_issue("May, 2027") == "May 2027"
    assert sampada.clean_issue("Pune 411016") == ""
    assert sampada.clean_issue(None) == ""


def test_sender_is_never_returned():
    for sender in ({"name": "Mahratta Chamber of Commerce, Industries and Agriculture", "address": "Pune 411016"},
                   {"address": "505 'A' Wing, MCCIA Trade Tower, ICC, 403, Senapati Bapat Road, Pune 411016"},
                   {"address": "505‘A’ Wing, MCCIA Trade Tower"}):
        assert sampada.clean_scan(sender) == {"name": "", "address": "", "issue": ""}
    assert sampada.clean_scan({"name": "RAHUL V. KULKARNI"})["name"] == "Rahul V. Kulkarni"


def line(text, x, y, conf=0.99, h=30):
    return {"text": text, "x": x, "y": y, "w": len(text) * h * 0.55, "h": h, "conf": conf}


LABEL = [line("MR. PRASHANT V. DESHPANDE", 100, 100), line("B-704 SAMPLE HEIGHTS, LANE NO 7", 100, 140),
         line("NEAR EXAMPLE VIDYALAYA, KARVE NAGAR,", 100, 180), line("PUNE - 411052", 100, 220)]
SENDER = [line("If undelivered Please Return to", 800, 600, h=20), line("Mahratta Chamber of Commerce", 800, 628, h=20),
          line("505 'A' Wing, MCCIA Trade Tower,", 800, 656, h=20),
          line("403, Senapati Bapat Road, Pune 411016", 800, 684, h=20)]
FOOTER = [line("60 | SAMPADA | AUGUST 2026", 500, 1000, h=20)]
EXPECTED = {"name": "Mr. Prashant V. Deshpande", "issue": "August 2026",
            "address": "B-704 SAMPLE HEIGHTS, LANE NO 7, NEAR EXAMPLE VIDYALAYA, KARVE NAGAR, PUNE - 411052"}


def test_parse_clean_label_has_no_doubts():
    assert sampada.parse(LABEL + SENDER + FOOTER) == (EXPECTED, [])


def test_parse_skips_to_line_and_member_code():
    top = [line("To,", 100, 20), line("M/12345", 100, 60)]
    fields, doubts = sampada.parse(top + LABEL + FOOTER)
    assert fields == EXPECTED and doubts == []


def test_parse_flags_what_it_is_unsure_of():
    assert sampada.parse(SENDER + FOOTER) == ({"name": "", "address": "", "issue": "August 2026"}, ["name", "address"])
    assert sampada.parse(LABEL)[1] == ["issue"]
    blurry = [LABEL[0], {**LABEL[1], "conf": 0.6}, *LABEL[2:]]
    assert sampada.parse(blurry + FOOTER)[1] == ["address"]
    assert sampada.parse([]) == ({"name": "", "address": "", "issue": ""}, ["name", "address", "issue"])


def test_parse_two_labels_is_doubtful():
    other = [line("MS. SECOND PERSON", 900, 100), line("Camp, Pune 411001", 900, 140)]
    assert {"name", "address"} <= set(sampada.parse(LABEL + other + FOOTER)[1])


def test_tilted_photo_reads_like_a_level_one():
    import numpy as np

    import reader

    lines = LABEL + SENDER + FOOTER
    for degrees in (-12, -4, 4, 12):
        a = np.radians(degrees)
        turn = np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]])
        boxes = [np.array([[l["x"], l["y"]], [l["x"] + l["w"], l["y"]], [l["x"] + l["w"], l["y"] + l["h"]],
                           [l["x"], l["y"] + l["h"]]]) @ turn for l in lines]
        levelled = reader.level(boxes, [l["text"] for l in lines], [l["conf"] for l in lines])
        assert sampada.parse(levelled) == (EXPECTED, []), degrees


def test_an_address_line_is_not_passed_off_as_the_name():
    # the name line was not read at all (struck through, glare)
    assert "name" in sampada.parse(LABEL[2:] + FOOTER)[1]


def test_commas_are_followed_by_a_space():
    glued = [LABEL[0], line("KARVE ROAD,KOTHRUD,PUNE - 411038", 100, 140)]
    assert sampada.parse(glued + FOOTER)[0]["address"] == "KARVE ROAD, KOTHRUD, PUNE - 411038"


# ---------------------------------------------------------------- the web app

def client(name="Asha"):
    """The app, and a browser signed in as `name` (None: not signed in)."""
    from fastapi.testclient import TestClient

    import app
    app.store.summary = lambda owner, sheet: {"scanned": 0, "saved": 0, "inSheet": 0}
    c = TestClient(app.app, base_url="https://testserver")  # the sign-in cookie only travels over https
    if name:
        assert c.post("/api/login", json={"name": name, "code": CODE}).status_code == 200
    return app, c


CODE = "test-code-123456"
PHOTO = {"image": base64.b64encode(b"x" * 2000).decode()}
APIS = (("get", "/api/me", None), ("get", "/api/check", None), ("post", "/api/scan", PHOTO),
        ("post", "/api/records", {"name": "A"}), ("get", "/api/records", None), ("delete", "/api/records/1", None),
        ("post", "/api/sheet", {"sheet": "x"}), ("post", "/api/sync", {}), ("get", "/api/export", None))


def test_sign_in_guards_every_api():
    _, c = client(None)
    for method, path, body in APIS:
        for headers in ({}, {"X-Access-Code": CODE}, {"Cookie": "sampada_session=9999999999.QXNoYQ.forged"}):
            r = c.request(method, path, json=body, headers=headers)
            assert r.status_code == 401, (path, headers, r.status_code)
    assert c.get("/").status_code == 200  # the page itself holds no data


def test_sign_in_needs_the_code_and_a_name():
    app, c = client(None)
    waited = []
    sleep, app.time.sleep = app.time.sleep, waited.append
    try:
        for code in ("", "wrong", CODE + "x"):
            r = c.post("/api/login", json={"name": "Asha", "code": code})
            assert r.status_code == 401 and not r.cookies, code
        assert waited == [1, 1, 1]  # guessing is slowed
    finally:
        app.time.sleep = sleep
    assert c.post("/api/login", json={"name": "   ", "code": CODE}).status_code == 400
    r = c.post("/api/login", json={"name": "  Asha   KULKARNI ", "code": f" {CODE} "})
    assert r.json() == {"name": "Asha KULKARNI", "owner": "asha kulkarni"}
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie and CODE not in cookie
    assert c.get("/api/me").json() == {"name": "Asha KULKARNI", "owner": "asha kulkarni"}
    assert c.post("/api/logout").status_code == 200
    assert c.get("/api/me").status_code == 401


def test_a_session_ends_when_it_expires_or_the_code_changes():
    app, c = client()
    assert c.get("/api/me").status_code == 200
    now = app.time.time
    app.time.time = lambda: now() + 8 * 86400
    try:
        assert c.get("/api/me").status_code == 401
    finally:
        app.time.time = now
    os.environ["ACCESS_CODE"] = "another-code-123"
    try:
        assert c.get("/api/me").status_code == 401
    finally:
        os.environ["ACCESS_CODE"] = CODE


def test_app_stays_shut_until_it_is_set_up():
    _, c = client()
    for setting, weak in (("ACCESS_CODE", ""), ("ACCESS_CODE", "short-code1"), ("SESSION_SECRET", ""),
                          ("SESSION_SECRET", "short"), ("DATABASE_URL", "")):
        good = os.environ[setting]
        os.environ[setting] = weak
        try:
            assert c.get("/api/export").status_code == 503, (setting, weak)
            assert c.post("/api/login", json={"name": "Asha", "code": weak}).status_code == 503, (setting, weak)
        finally:
            os.environ[setting] = good


def test_an_old_copy_of_the_sheet_script_is_reported():
    import json
    import urllib.request

    import store

    def answer(reply):
        urllib.request.urlopen = lambda req, timeout: io.BytesIO(json.dumps(reply).encode())
        return store._post(SHEET, rows=[])[:2]

    real = urllib.request.urlopen
    os.environ["APPS_SCRIPT_URL"] = "http://stub.invalid"
    try:
        assert answer({"status": "ok", "version": 2}) == ("ok", "")
        assert answer({"status": "ok", "removed": 0})[0] == "failed"  # it would overwrite a foreign "Sampada" tab
        assert answer({"status": "error", "message": "Wrong secret."}) == ("failed", "Wrong secret.")
    finally:
        urllib.request.urlopen = real
        os.environ["APPS_SCRIPT_URL"] = ""


def scan_with(lines, cloud):
    app, c = client()
    asked = []
    app.store.under_limit = lambda: True
    app.reader.read = lambda data: lines
    app.gemini.read = lambda image, key: asked.append(1) or cloud
    STORED.clear()
    app.store.add = lambda owner, **row: STORED.append(row) or (7, False)
    r = c.post("/api/scan", json=PHOTO)
    return r.status_code, r.json(), len(asked)


STORED = []


def test_gemini_is_not_asked_about_a_clear_label():
    status, body, asked = scan_with(LABEL + SENDER + FOOTER, None)
    assert (status, asked) == (200, 0)
    assert body == {**EXPECTED, "source": "ocr", "doubts": [], "id": 7, "saved": False}
    assert STORED == [{**EXPECTED, "source": "ocr"}]  # backed up before anyone taps Save


def test_gemini_is_asked_when_the_reading_is_doubtful():
    cloud = {"name": "Prashant Deshpande", "address": "", "issue": "JULY 2026"}
    status, body, asked = scan_with(LABEL, cloud)
    assert (status, asked, body["source"]) == (200, 1, "gemini")
    # Gemini wins where it read something; the CPU reading fills what it left empty
    assert body["name"] == "Prashant Deshpande" and body["issue"] == "July 2026"
    assert body["address"] == EXPECTED["address"] and body["doubts"] == []


def test_partial_reading_survives_gemini_being_down():
    status, body, _ = scan_with(LABEL, None)
    assert status == 200 and body["source"] == "ocr" and body["doubts"] == ["issue"]
    assert scan_with([], None)[0] == 502 and STORED == []
    assert scan_with([], {"name": "", "address": "", "issue": ""})[1]["id"] is None and STORED == []


SHEET = "1AbCdEfGhIjKlMnOpQrStUvWxYz_0123456789-abc"


def test_a_reading_without_name_or_address_is_not_kept():
    status, body, _ = scan_with(FOOTER, None)  # only the month was read
    assert status == 200 and body["id"] is None and body["issue"] == "August 2026" and STORED == []


def test_saving_a_card_that_was_not_kept_adds_it():
    app, c = client()
    added, saved = [], []
    app.store.add = lambda owner, **row: added.append((owner, row)) or (9, False)
    app.store.save = lambda owner, rid, **row: saved.append(rid) or ""
    app.store.sync_sheet = lambda sheet: ("none", "")
    r = c.post("/api/records", json={"id": None, "name": "Typed By Hand", "address": "", "issue": ""})
    assert r.status_code == 200 and saved == [9]
    assert added == [("asha", {"name": "Typed By Hand", "address": "", "issue": "", "source": "ocr"})]


def test_delete_also_takes_the_row_out_of_its_sheet():
    app, c = client()
    sent = []
    app.store.sync_sheet = lambda sheet: sent.append(sheet) or ("ok", "")
    app.store.delete = lambda owner, rid, unsaved_only: SHEET
    r = c.delete("/api/records/5")
    assert r.json() == {"deleted": True, "sheet": "ok", "message": ""} and sent == [SHEET]
    sent.clear()
    app.store.delete = lambda owner, rid, unsaved_only: ""  # never went to a sheet
    assert c.delete("/api/records/6").json()["sheet"] == "none" and sent == []
    app.store.delete = lambda owner, rid, unsaved_only: None
    assert c.delete("/api/records/7").json() == {"deleted": False}


def test_discard_never_removes_a_saved_card():
    app, c = client()
    asked = []
    app.store.delete = lambda owner, rid, unsaved_only: asked.append((owner, rid, unsaved_only))
    c.delete("/api/records/5?unsaved=true")
    c.delete("/api/records/5")
    assert asked == [("asha", 5, True), ("asha", 5, False)]


def test_sheet_link_or_id():
    assert sampada.sheet_id(f"https://docs.google.com/spreadsheets/d/{SHEET}/edit?gid=0#gid=0") == SHEET
    assert sampada.sheet_id(f"  {SHEET} ") == SHEET
    for bad in ("", None, "hello", "https://example.com/d/abc", "a b c d e f g h i j k l m n"):
        assert sampada.sheet_id(bad) == "", bad


def test_save_updates_the_scanned_record_and_sends_it_to_its_sheet():
    app, c = client()
    saved, sent = [], []
    app.store.save = lambda owner, rid, **row: saved.append((owner, rid, row)) or (SHEET if rid == 7 else None)
    app.store.sync_sheet = lambda sheet: sent.append(sheet) or ("failed", "Share the sheet")
    r = c.post("/api/records", json={"id": 7, "name": " Test\u202e Sample ", "address": "Pune 411000",
                                     "issue": "", "sheet": SHEET})
    assert r.json() == {"saved": True, "sheet": "failed", "message": "Share the sheet"}
    assert saved == [("asha", 7, {"name": "Test Sample", "address": "Pune 411000", "issue": "", "sheet": SHEET})]
    assert sent == [SHEET]
    assert c.post("/api/records", json={"id": 7, "issue": "May 2027"}).status_code == 400
    assert c.post("/api/records", json={"id": 8, "name": "Gone"}).status_code == 404
    assert c.post("/api/records", json={"id": "7", "name": "Text id"}).status_code == 400


def test_connecting_a_sheet_checks_access_then_sends_what_no_sheet_has():
    app, c = client()
    log = []
    app.store.adopt = lambda owner, sheet: log.append("adopt " + owner)
    app.store.sync_sheet = lambda sheet: log.append("send") or ("ok", "")
    r = c.post("/api/sheet", json={"sheet": f"https://docs.google.com/spreadsheets/d/{SHEET}/edit"})
    assert r.json() == {"id": SHEET, "connected": True, "status": "ok", "message": ""}
    assert log == ["send", "adopt asha", "send"]
    log.clear()
    app.store.sync_sheet = lambda sheet: log.append("send") or ("failed", "Share the sheet")
    r = c.post("/api/sheet", json={"sheet": SHEET}).json()
    assert r["status"] == "failed" and r["connected"] is False
    assert log == ["send"]  # nothing is handed to a sheet that cannot be written
    assert c.post("/api/sheet", json={"sheet": "nonsense"}).status_code == 400


def test_tracker_and_table():
    app, c = client()
    counts = {"scanned": 3, "saved": 2, "inSheet": 1}
    app.store.summary = lambda owner, sheet: counts
    app.store.records = lambda owner, limit=None: [(2, "B", "Pune", "May 2027", "ocr", "2026-12-28 10:00", "Yes", "")]
    assert c.get("/api/check").json() == {"ok": True, "counts": counts}
    assert c.get("/api/records").json() == {
        "counts": counts, "rows": [[2, "B", "Pune", "May 2027", "ocr", "2026-12-28 10:00", "Yes", ""]]}


def test_excel_holds_every_scan_and_never_a_formula():
    from openpyxl import load_workbook

    app, c = client()
    app.store.records = lambda owner, limit=None: [
        (1, "=HYPERLINK(\"http://x\")", "Pune", "May 2027", "ocr", "2026-12-28 10:00", "", "")]
    r = c.get("/api/export")
    sheet = load_workbook(io.BytesIO(r.content)).active
    assert [x.value for x in sheet[1]] == ["ID", "Name", "Address", "Sampada issue", "Read by", "Scanned (IST)",
                                           "Saved", "In sheet"]
    assert sheet["B2"].data_type == "s" and sheet["B2"].value.startswith("=")


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("All scan tests passed.")
