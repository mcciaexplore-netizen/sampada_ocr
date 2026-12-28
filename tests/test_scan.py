"""Run: .venv\\Scripts\\python tests\\test_scan.py   (no database, network or OCR model needed)"""
import base64
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.update(ACCESS_CODE="test-code", DATABASE_URL="postgresql://unused", GEMINI_API_KEY="test")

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

def client():
    from fastapi.testclient import TestClient

    import app
    return app, TestClient(app.app)


CODE = {"X-Access-Code": "test-code"}
PHOTO = {"image": base64.b64encode(b"x" * 2000).decode()}


def test_access_code_guards_every_api():
    _, c = client()
    for method, path, body in (("get", "/api/check", None), ("post", "/api/scan", PHOTO),
                               ("post", "/api/records", {"name": "A"}), ("get", "/api/export", None)):
        for headers in ({}, {"X-Access-Code": "wrong"}):
            r = c.request(method, path, json=body, headers=headers)
            assert r.status_code == 401, (path, r.status_code)
    assert c.get("/api/check", headers=CODE).status_code == 200
    assert c.get("/").status_code == 200  # the page itself holds no data


def test_access_code_may_hold_spaces_and_symbols():
    _, c = client()
    os.environ["ACCESS_CODE"] = "pune @ 2027!"
    try:  # the page sends it percent-encoded, as a header cannot carry every character
        assert c.get("/api/check", headers={"X-Access-Code": "pune%20%40%202027!"}).status_code == 200
    finally:
        os.environ["ACCESS_CODE"] = "test-code"


def test_app_stays_shut_without_an_access_code():
    _, c = client()
    os.environ["ACCESS_CODE"] = ""
    try:
        assert c.get("/api/export", headers=CODE).status_code == 503
    finally:
        os.environ["ACCESS_CODE"] = "test-code"


def scan_with(lines, cloud):
    app, c = client()
    asked = []
    app.store.under_limit = lambda: True
    app.reader.read = lambda data: lines
    app.gemini.read = lambda image, key: asked.append(1) or cloud
    r = c.post("/api/scan", json=PHOTO, headers=CODE)
    return r.status_code, r.json(), len(asked)


def test_gemini_is_not_asked_about_a_clear_label():
    status, body, asked = scan_with(LABEL + SENDER + FOOTER, None)
    assert (status, asked) == (200, 0)
    assert body == {**EXPECTED, "source": "ocr", "doubts": []}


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
    assert scan_with([], None)[0] == 502


def test_save_cleans_and_reports_the_sheet():
    app, c = client()
    saved = []
    app.store.save = lambda **row: saved.append(row)
    app.store.sync_sheet = lambda: "failed"
    r = c.post("/api/records", headers=CODE,
               json={"name": " Test\u202e Sample ", "address": "Pune 411000", "issue": "", "source": "nonsense"})
    assert r.json() == {"saved": True, "sheet": "failed"}
    assert saved == [{"name": "Test Sample", "address": "Pune 411000", "issue": "", "source": "ocr"}]
    assert c.post("/api/records", headers=CODE, json={"issue": "May 2027"}).status_code == 400


def test_excel_never_holds_formulas():
    from openpyxl import load_workbook

    app, c = client()
    app.store.records = lambda: [(1, "=HYPERLINK(\"http://x\")", "Pune", "May 2027", "ocr", "2026-12-28 10:00")]
    r = c.get("/api/export", headers=CODE)
    sheet = load_workbook(io.BytesIO(r.content)).active
    assert [x.value for x in sheet[1]] == ["ID", "Name", "Address", "Sampada issue", "Read by", "Saved (IST)"]
    assert sheet["B2"].data_type == "s" and sheet["B2"].value.startswith("=")


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("All scan tests passed.")
