"""Sampada OCR web app.  Run:  .venv\\Scripts\\uvicorn app:app

A photo of a magazine's mailing panel is read on the server's CPU; Gemini is asked only when that reading is
missing or unsure of something. Photos are never stored; name, address and issue are stored only on Save.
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
def check():
    return {"ok": True}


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
    return {**fields, "source": source, "doubts": doubts}


@app.post("/api/records", dependencies=[Depends(signed_in)])
def save(body: dict):
    row = {k: sampada.clean_text(body.get(k), limit)
           for k, limit in (("name", 80), ("address", 300), ("issue", 40))}
    if not (row["name"] or row["address"]):
        raise HTTPException(400, "empty")
    store.save(**row, source="gemini" if body.get("source") == "gemini" else "ocr")
    return {"saved": True, "sheet": store.sync_sheet()}


@app.get("/api/export", dependencies=[Depends(signed_in)])
def export():
    book = Workbook()
    sheet = book.active
    sheet.title = "Sampada"
    sheet.append(store.HEADERS)
    for row in store.records():
        sheet.append(list(row))
        for cell in sheet[sheet.max_row]:
            if cell.data_type == "f":  # label text must never run as a formula
                cell.data_type = "s"
    for column, width in zip("ABCDEF", (8, 30, 70, 20, 10, 18)):
        sheet.column_dimensions[column].width = width
    out = io.BytesIO()
    book.save(out)
    return Response(out.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="sampada.xlsx"'})
