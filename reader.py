"""Read a photo of the mailing panel on the server's CPU (RapidOCR). Turning logic adapted from the card scanner."""
from __future__ import annotations

import os
import threading

import cv2
import numpy as np
from rapidocr import RapidOCR

_ocr = None
_lock = threading.Lock()  # one photo on the CPU at a time


def _engine() -> RapidOCR:
    global _ocr
    if _ocr is None:
        _ocr = RapidOCR(params={
            "EngineConfig.onnxruntime.intra_op_num_threads": int(os.getenv("OCR_THREADS", "2")),
            "Det.limit_type": "max", "Det.limit_side_len": 1280, "Global.log_level": "error",
            # No per-line rotation check: read() turns a whole sideways or upside-down photo instead.
            "Global.use_cls": False})
    return _ocr


def _lines(img: np.ndarray) -> list[dict]:
    res = _engine()(img)
    return [] if res.txts is None else level(res.boxes, res.txts, res.scores)


def level(boxes, texts, scores) -> list[dict]:
    """Box corners (clockwise from top left) as lines of a level page. A handheld photo is rarely level, and a
    tilted line's upright outline is far taller than its letters, which breaks the grouping of lines."""
    slopes = [np.arctan2(*(b[1] - b[0])[::-1]) for b in boxes
              if np.linalg.norm(b[1] - b[0]) > 3 * np.linalg.norm(b[3] - b[0])]
    a = float(np.median(slopes)) if slopes else 0.0
    turn = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
    lines = []
    for box, text, score in zip(boxes, texts, scores):
        xs, ys = (np.asarray(box) @ turn).T
        if text.strip():
            lines.append({"text": text.strip(), "x": float(xs.min()), "y": float(ys.min()),
                          "w": float(np.ptp(xs)), "h": float(np.ptp(ys)), "conf": float(score)})
    return lines


def _sureness(lines: list[dict]) -> float:
    return sum(l["conf"] for l in lines) / len(lines) if lines else 0.0


def read(data: bytes) -> list[dict]:
    """Text lines with position, letter height and confidence, from an upright view of the photo."""
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return []
    with _lock:
        lines = _lines(img)
        # Sideways: most text boxes are then taller than wide.
        if lines and sum(l["h"] > 1.5 * l["w"] for l in lines) > len(lines) / 2:
            img = np.rot90(img).copy()
            lines = _lines(img)
        # Upside down reads with confidence near 0.7, upright near 0.98.
        if lines and _sureness(lines) < 0.85:
            lines = max(lines, _lines(np.rot90(img, 2).copy()), key=_sureness)
    return lines
