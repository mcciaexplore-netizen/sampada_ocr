"""Sampada OCR web app.  Run:  .venv\\Scripts\\uvicorn app:app

A photo of a magazine's mailing panel is read on the server's CPU; Gemini is asked only when that reading is
missing or unsure of something. Photos are never stored. Name, address and issue of every card read are backed
up in the database; Save keeps the person's corrections and writes the row to their Google Sheet.
"""
from __future__ import annotations

import base64
import hmac
import io
import logging
import os
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).parent
if (ROOT / ".env").exists():  # local runs; on Vercel the settings are project environment variables
    for _line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"'))

from fastapi import Depends, FastAPI, Header, HTTPException  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response  # noqa: E402
from openpyxl import Workbook  # noqa: E402

import gemini  # noqa: E402
import reader  # noqa: E402
import sampada  # noqa: E402
import store  # noqa: E402

IMAGE_MAX_BYTES = 1_500_000
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(HTTPException)
def error(_, e: HTTPException):
    return JSONResponse({"error": e.detail}, e.status_code)


def signed_in(x_access_code: str = Header("")):
    """Saved records are people's names and home addresses: without a configured code nothing opens."""
    code = os.getenv("ACCESS_CODE", "")
    if not code or not os.getenv("DATABASE_URL"):
        raise HTTPException(503, "not-configured")
    if not hmac.compare_digest(unquote(x_access_code).encode(), code.encode()):
        raise HTTPException(401, "code")


@app.get("/")
def home():
    return FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/logo.png")
def logo():
    return FileResponse(ROOT / "logo.png")


@app.get("/api/check", dependencies=[Depends(signed_in)])
def check(sheet: str = ""):
    return {"ok": True, "counts": store.summary(sampada.sheet_id(sheet))}


@app.get("/api/records", dependencies=[Depends(signed_in)])
def listing(sheet: str = ""):
    return {"counts": store.summary(sampada.sheet_id(sheet)), "rows": store.records(limit=200)}


@app.post("/api/sheet", dependencies=[Depends(signed_in)])
def connect_sheet(body: dict):
    sheet = sampada.sheet_id(body.get("sheet"))
    if not sheet:
        raise HTTPException(400, "sheet-id")
    status, message = store.sync_sheet(sheet)  # proves it can be written before anything is queued for it
    if status == "ok":
        store.adopt(sheet)
        status, message = store.sync_sheet(sheet)
    return {"id": sheet, "status": status, "message": message}


@app.post("/api/scan", dependencies=[Depends(signed_in)])
def scan(body: dict):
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
    record, saved = store.add(**fields, source=source) if fields["name"] or fields["address"] else (None, False)
    return {**fields, "source": source, "doubts": doubts, "id": record, "saved": saved}


@app.post("/api/records", dependencies=[Depends(signed_in)])
def save(body: dict):
    row = {k: sampada.clean_text(body.get(k), limit)
           for k, limit in (("name", 80), ("address", 300), ("issue", 40))}
    record = body.get("id")
    if not (record is None or type(record) is int) or not (row["name"] or row["address"]):
        raise HTTPException(400, "empty")
    if record is None:  # nothing was kept at scan time, and the person typed it in
        record = store.add(**row, source="ocr")[0]
    sheet = sampada.sheet_id(body.get("sheet"))
    if not store.save(record, **row, sheet=sheet):
        raise HTTPException(404, "gone")
    status, message = store.sync_sheet(sheet)
    return {"saved": True, "sheet": status, "message": message}


@app.delete("/api/records/{record_id}", dependencies=[Depends(signed_in)])
def delete_record(record_id: int, unsaved: bool = False):
    """unsaved=true is "Discard": it never removes a card someone saved."""
    sheet = store.delete(record_id, unsaved)
    if sheet is None:
        return {"deleted": False}
    status, message = store.remove_from_sheet(sheet, record_id) if sheet else ("none", "")
    return {"deleted": True, "sheet": status, "message": message}


@app.get("/api/export", dependencies=[Depends(signed_in)])
def export():
    book = Workbook()
    sheet = book.active
    sheet.title = "Sampada"
    sheet.append(store.TABLE_HEADERS)
    for row in store.records():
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
