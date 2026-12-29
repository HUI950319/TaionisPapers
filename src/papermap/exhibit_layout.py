"""Offline page layout. No model fetches or untrusted code loading at runtime."""
from __future__ import annotations

import hashlib
import logging
from functools import lru_cache

import pymupdf

from . import exhibit_settings as settings

# DocStructBench 1024 ONNX, wybxc/DocLayout-YOLO-DocStructBench-onnx, 89c9fe9.
MODEL_SHA256 = "fece9af02f618b603ff7921ccec6861d13e7e1f9830e091dfb7e8ad9311e5b21"


@lru_cache(maxsize=1)
def _session(path, mtime):
    import onnxruntime as ort

    model = path.read_bytes()
    if hashlib.sha256(model).hexdigest() != MODEL_SHA256:
        raise ValueError("DocLayout-YOLO model checksum mismatch")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 3
    return ort.InferenceSession(model, opts, providers=["CPUExecutionProvider"])


def yolo(page):
    import numpy as np
    from PIL import Image

    path = settings.MODEL
    session = _session(path, path.stat().st_mtime_ns)
    size = 1024
    zoom = size / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False, colorspace=pymupdf.csRGB)
    im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    x, y = (size-pix.width)//2, (size-pix.height)//2
    padded = Image.new("RGB", (size, size), (114, 114, 114))
    padded.paste(im, (x, y))
    data = np.asarray(padded, dtype=np.float32).transpose(2, 0, 1)[None] / 255
    rows = session.run(None, {"images": data})[0][0]
    for x0, y0, x1, y1, prob, cls in rows:
        if prob >= .35 and cls in (3, 5):
            box = pymupdf.Rect((x0-x)/zoom, (y0-y)/zoom, (x1-x)/zoom, (y1-y)/zoom)
            yield ("picture" if cls == 3 else "table"), box & page.rect


def regions(page, engine, warnings=None):
    """Return unpadded rectangles in displayed page coordinates."""
    areas = {"picture": [], "table": []}
    if engine == "rules":
        return areas

    def failed(name, exc):
        logging.getLogger(__name__).warning("Skipping %s on page %d: %s", name, page.number+1, exc)
        if warnings is not None and name not in warnings:
            warnings.append(name)

    if engine == "yolo":
        try:
            for kind, box in yolo(page):
                areas[kind].append(box)
        except Exception as exc:  # Inference backends can fail independently of PDF parsing.
            failed("DocLayout-YOLO", exc)
    if hasattr(page, "get_layout"):
        try:
            page.get_layout()
            info = getattr(page, "layout_information", None)
            if info is None and engine == "layout" and warnings is not None and "PyMuPDF Layout" not in warnings:
                warnings.append("PyMuPDF Layout")
            for *coords, kind in info or []:
                if kind in areas and len(coords) == 4:
                    areas[kind].append((pymupdf.Rect(coords) * page.rotation_matrix) & page.rect)
        except Exception as exc:
            failed("PyMuPDF Layout", exc)
    elif engine == "layout" and warnings is not None and "PyMuPDF Layout" not in warnings:
        warnings.append("PyMuPDF Layout")
    return areas
