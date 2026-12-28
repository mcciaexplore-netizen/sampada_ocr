"""What a Sampada mailing panel says: picks name, address and issue out of OCR lines, and cleans them. No I/O here."""
from __future__ import annotations

import re

_HIDDEN = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_ISSUE = re.compile(rf"\b({_MONTHS})\b(?:\s*[-–&/]\s*({_MONTHS})\b)?[\s,'|-]*(20\d{{2}})\b", re.I)
# The "If undelivered please return to" box is MCCIA's own address. It must never be returned.
_SENDER = re.compile(r"mahratta\s*chamber|505\W{0,3}A\W{0,3}wing", re.I)
_SENDER_BOX = re.compile(_SENDER.pattern + r"|undelivered|return\s*to", re.I)
_PIN = re.compile(r"(?<!\d)[1-9]\d{2}\s?\d{3}(?!\d)")
_SURE = 0.90  # OCR confidence under this is shown to Gemini
# Words of an address line: a "name" holding one means the real name line was probably missed.
_PLACE = re.compile(r"\b(road|rd|lane|nagar|marg|peth|chowk|colony|society|plot|flat|floor|building|apartments?|"
                    r"heights|park|sector|near|opp|midc)\b", re.I)


def clean_text(value, limit: int) -> str:
    """Collapse whitespace and strip control and direction-override characters."""
    return " ".join(_HIDDEN.sub(" ", str(value or "")).split())[:limit]


def sheet_id(value) -> str:
    """A Google Sheet's ID from its link or the ID itself, or ""."""
    text = str(value or "").strip()
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", text) or re.fullmatch(r"([A-Za-z0-9_-]{20,})", text)
    return m[1] if m else ""


def clean_issue(value) -> str:
    """"SAMPADA | AUGUST 2026" -> "August 2026" (also "June-July 2026"), or "" without a month and year."""
    m = _ISSUE.search(str(value or ""))
    if not m:
        return ""
    second = f"-{m[2].capitalize()}" if m[2] else ""
    return f"{m[1].capitalize()}{second} {m[3]}"


def clean_scan(out: dict) -> dict:
    name, address = clean_text(out.get("name"), 80), clean_text(out.get("address"), 300)
    if _SENDER.search(name) or _SENDER.search(address):
        name = address = ""
    # names printed in capitals ("RAHUL V. KULKARNI") read better as "Rahul V. Kulkarni"
    if name == name.upper() and re.search(r"[A-Z]{2}", name):
        name = re.sub(r"(^|[\s.'-])([^\W\d_])", lambda m: m[1] + m[2].upper(), name.lower())
    return {"name": name if any(c.isalpha() for c in name) else "", "address": address,
            "issue": clean_issue(out.get("issue"))}


def _follows(above: dict, below: dict) -> bool:
    """`below` is the next printed line of the same block as `above`."""
    gap = below["y"] - (above["y"] + above["h"])
    overlap = min(above["x"] + above["w"], below["x"] + below["w"]) - max(above["x"], below["x"])
    return below["y"] - above["y"] > 0.5 * below["h"] and gap < 1.2 * below["h"] and overlap > 0


def _rows(lines: list[dict]) -> list[dict]:
    """Join pieces the OCR split across one printed row ("PUNE" + "411052")."""
    rows: list[dict] = []
    for line in sorted(lines, key=lambda l: l["x"]):
        for row in rows:
            level = abs((row["y"] + row["h"] / 2) - (line["y"] + line["h"] / 2)) < 0.5 * line["h"]
            if level and -line["h"] < line["x"] - (row["x"] + row["w"]) < 1.5 * line["h"]:
                row.update(text=f"{row['text']} {line['text']}", w=line["x"] + line["w"] - row["x"],
                           conf=min(row["conf"], line["conf"]))
                break
        else:
            rows.append(dict(line))
    return sorted(rows, key=lambda l: (l["y"], l["x"]))


def _is_heading(text: str) -> bool:
    """"To," or a member number sitting above the name."""
    digits, letters = sum(c.isdigit() for c in text), sum(c.isalpha() for c in text)
    return text.strip(" ,.:-").lower() == "to" or digits >= max(letters, 1)


def _labels(lines: list[dict]) -> list[list[dict]]:
    """Address labels: each a PIN code line together with the lines stacked above it."""
    blocks = []
    for pin in (l for l in lines if _PIN.search(l["text"])):
        block = [pin]
        while above := [l for l in lines if _follows(l, block[0])]:
            block.insert(0, max(above, key=lambda l: l["y"]))
        while len(block) > 1 and _is_heading(block[0]["text"]):
            block.pop(0)
        blocks.append(block)
    return blocks


def parse(lines: list[dict]) -> tuple[dict, list[str]]:
    """(fields, names of the fields that are missing or unsure)."""
    rows = _rows(lines)
    sender = [l for l in rows if _SENDER_BOX.search(l["text"])]
    for row in rows:  # top to bottom, so the box grows downwards from its first line
        if row not in sender and any(_follows(s, row) for s in sender):
            sender.append(row)
    footer = [l for l in rows if "sampada" in l["text"].lower()]
    blocks = _labels([l for l in rows if l not in sender and l not in footer])

    block = max(blocks, key=len, default=[])
    name = block[0] if len(block) > 1 else None
    rest = block[1:] if name else block
    issues = (clean_issue(l["text"]) for l in footer + rows)
    fields = clean_scan({"name": name["text"] if name else "",
                         "address": re.sub(r",(?=[^\s\d])", ", ", ", ".join(l["text"].strip(" ,") for l in rest)),
                         "issue": next(filter(None, issues), "")})

    unsure = {
        "name": len(blocks) > 1 or not fields["name"] or name["conf"] < _SURE or any(c.isdigit() for c in name["text"])
        or bool(_PLACE.search(name["text"])),
        "address": len(blocks) > 1 or not fields["address"] or any(l["conf"] < _SURE for l in rest),
        "issue": not fields["issue"],
    }
    return fields, [k for k, v in unsure.items() if v]
