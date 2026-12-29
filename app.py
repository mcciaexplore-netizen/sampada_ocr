"""Sampada OCR web app.  Run:  .venv\\Scripts\\uvicorn app:app

A photo of a magazine's mailing panel is read on the server's CPU; Gemini is asked only when that reading is
missing or unsure of something. Photos are never stored. Name, address and issue of every card read are backed
up in the database under the name of the person signed in, who alone sees them; Save keeps their corrections and
writes the row to their Google Sheet.
"""
from __future__ import annotations

import base64
import hmac
import io
import logging
import os
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).parent
if (ROOT / ".env").exists():  # local runs; on Vercel the settings are project environment variables
    for _line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"'))

from fastapi import Depends, FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response  # noqa: E402
from openpyxl import Workbook  # noqa: E402

import gemini  # noqa: E402
import reader  # noqa: E402
import sampada  # noqa: E402
import store  # noqa: E402

IMAGE_MAX_BYTES = 1_500_000
COOKIE = "sampada_session"
SESSION_DAYS = 7
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(HTTPException)
def error(_, e: HTTPException):
    return JSONResponse({"error": e.detail}, e.status_code)


# ---------------------------------------------------------------- sign-in: a name and the shared access code

def configured() -> None:
    """Saved records are people's names and home addresses: nothing opens until it is properly set up."""
    if (len(os.getenv("ACCESS_CODE", "").strip()) < 12 or len(os.getenv("SESSION_SECRET", "")) < 16
            or not os.getenv("DATABASE_URL")):
        raise HTTPException(503, "not-configured")


def _signature(text: str) -> str:
    # the access code is part of the key, so changing it signs everyone out
    key = os.environ["SESSION_SECRET"] + "\n" + os.environ["ACCESS_CODE"].strip()
    return hmac.new(key.encode(), text.encode(), "sha256").hexdigest()


def _person(name: str) -> dict:
    """The same name, ignoring case and extra spaces, is the same workspace on every device."""
    return {"name": name, "owner": unicodedata.normalize("NFKC", name).casefold()}


def current_user(request: Request) -> dict:
    configured()
    text, _, signature = request.cookies.get(COOKIE, "").rpartition(".")
    if not text or not hmac.compare_digest(signature.encode(), _signature(text).encode()):
        raise HTTPException(401, "sign-in")
    expires, _, name = text.partition(".")
    if time.time() > int(expires):
        raise HTTPException(401, "sign-in")
    return _person(base64.urlsafe_b64decode(name + "=" * (-len(name) % 4)).decode())


@app.post("/api/login")
def login(body: dict, request: Request, response: Response):
    configured()
    if not hmac.compare_digest(str(body.get("code") or "").strip().encode(), os.environ["ACCESS_CODE"].strip().encode()):
        time.sleep(1)  # the length of the code is what stops guessing; this only slows it
        raise HTTPException(401, "code")
    name = sampada.clean_text(body.get("name"), 60)
    if not name:
        raise HTTPException(400, "name")
    text = f"{int(time.time()) + SESSION_DAYS * 86400}.{base64.urlsafe_b64encode(name.encode()).decode().rstrip('=')}"
    response.set_cookie(COOKIE, f"{text}.{_signature(text)}", max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=request.url.hostname not in ("localhost", "127.0.0.1"))
    return _person(name)


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    return user


# ---------------------------------------------------------------- the app

@app.get("/")
def home():
    return FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/logo.png")
def logo():
    return FileResponse(ROOT / "logo.png")


@app.get("/api/check")
def check(sheet: str = "", user: dict = Depends(current_user)):
    return {"ok": True, "counts": store.summary(user["owner"], sampada.sheet_id(sheet))}


@app.get("/api/records")
def listing(sheet: str = "", user: dict = Depends(current_user)):
    return {"counts": store.summary(user["owner"], sampada.sheet_id(sheet)),
            "rows": store.records(user["owner"], limit=200)}


@app.post("/api/sheet")
def connect_sheet(body: dict, user: dict = Depends(current_user)):
    sheet = sampada.sheet_id(body.get("sheet"))
    if not sheet:
        raise HTTPException(400, "sheet-id")
    status, message = store.sync_sheet(sheet)  # proves it can be written before anything is queued for it
    connected = status == "ok"
    if connected:
        store.adopt(user["owner"], sheet)
        status, message = store.sync_sheet(sheet)
    return {"id": sheet, "connected": connected, "status": status, "message": message}


@app.post("/api/sync")
def sync(user: dict = Depends(current_user)):
    status, message = store.sync_mine(user["owner"])
    return {"sheet": status, "message": message}


@app.post("/api/scan")
def scan(body: dict, user: dict = Depends(current_user)):
    image = body.get("image")
    try:
        data = base64.b64decode(image, validate=True)
    except (TypeError, ValueError):
        raise HTTPException(400, "image") from None
    if not 750 <= len(data) <= IMAGE_MAX_BYTES:
        raise HTTPException(400, "image")
    if not store.under_limit():
        raise HTTPException(429, "busy")

    try:
        lines = reader.read(data)
    except Exception:
        logging.exception("ocr")
        lines = []  # Gemini still gets its chance
    fields, doubts = sampada.parse(lines)
    source, key = "ocr", os.getenv("GEMINI_API_KEY")
    if doubts and key:
        answer = gemini.read(image, key)
        if answer is not None:
            cloud = sampada.clean_scan(answer)
            fields = {k: cloud[k] or v for k, v in fields.items()}
            source, doubts = "gemini", [k for k, v in fields.items() if not v]
        elif not any(fields.values()):
            raise HTTPException(502, "reader-down")
    # A reading with neither a name nor an address is noise: it is shown, but not kept.
    record, saved = (store.add(user["owner"], **fields, source=source) if fields["name"] or fields["address"]
                     else (None, False))
    return {**fields, "source": source, "doubts": doubts, "id": record, "saved": saved}


@app.post("/api/records")
def save(body: dict, user: dict = Depends(current_user)):
    row = {k: sampada.clean_text(body.get(k), limit)
           for k, limit in (("name", 80), ("address", 300), ("issue", 40))}
    record = body.get("id")
    if not (record is None or type(record) is int) or not (row["name"] or row["address"]):
        raise HTTPException(400, "empty")
    if record is None:  # nothing was kept at scan time, and the person typed it in
        record = store.add(user["owner"], **row, source="ocr")[0]
    sheet = store.save(user["owner"], record, **row, sheet=sampada.sheet_id(body.get("sheet")))
    if sheet is None:
        raise HTTPException(404, "gone")
    status, message = store.sync_sheet(sheet)
    return {"saved": True, "sheet": status, "message": message}


@app.delete("/api/records/{record_id}")
def delete_record(record_id: int, unsaved: bool = False, user: dict = Depends(current_user)):
    """unsaved=true is "Discard": it never removes a card someone saved."""
    sheet = store.delete(user["owner"], record_id, unsaved)
    if sheet is None:
        return {"deleted": False}
    status, message = store.sync_sheet(sheet) if sheet else ("none", "")
    return {"deleted": True, "sheet": status, "message": message}


@app.get("/api/export")
def export(user: dict = Depends(current_user)):
    book = Workbook()
    sheet = book.active
    sheet.title = "Sampada"
    sheet.append(store.TABLE_HEADERS)
    for row in store.records(user["owner"]):
        sheet.append(list(row))
        for cell in sheet[sheet.max_row]:
            if cell.data_type == "f":  # label text must never run as a formula
                cell.data_type = "s"
    for column, width in zip("ABCDEFGH", (8, 30, 70, 20, 10, 18, 8, 10)):
        sheet.column_dimensions[column].width = width
    out = io.BytesIO()
    book.save(out)
    return Response(out.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="sampada.xlsx"'})
