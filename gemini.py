"""Backup reader: Gemini looks at the photo when the CPU reading is missing or unsure of something."""
from __future__ import annotations

import json
import logging
import os
import urllib.request

PROMPT = """This is a photo of the mailing panel of Sampada, a monthly magazine posted in India by the Mahratta Chamber of Commerce.
The photo may be sideways or upside down, and pen strokes may be drawn across the text.
Return:
- name: the recipient's name from the address label, as printed. The recipient is the person the magazine was posted to.
- address: the recipient's postal address from that same label, without the name, on one line, including the PIN code. Keep the spelling as printed.
- issue: the magazine's month and year from the page footer, for example "AUGUST 2026".
Ignore completely the box that begins "If undelivered Please Return to" and ends "Pune 411016". It is the sender's own address: never return any part of it.
Use an empty string for anything that is not in the photo or cannot be read. Never guess."""


def read(image: str, key: str) -> dict | None:
    """`image` is a base64 JPEG. None if no model answered."""
    body = json.dumps({
        "contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": "image/jpeg", "data": image}},
                                                {"text": PROMPT}]}],
        "generationConfig": {
            "temperature": 0, "responseMimeType": "application/json",
            "responseSchema": {"type": "OBJECT", "required": ["name", "address", "issue"],
                               "properties": {n: {"type": "STRING"} for n in ("name", "address", "issue")}},
        },
    }).encode()
    # Tried in order, so a busy or retired model does not stop scanning.
    for model in (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"):
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=12) as r:
                parts = json.load(r)["candidates"][0]["content"]["parts"]
            out = json.loads("".join(p.get("text", "") for p in parts))
            if isinstance(out, dict):
                return out
        except Exception as e:  # any failure means: try the next model
            logging.error("gemini %s %s", model, e)
    return None
