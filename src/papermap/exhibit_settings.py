"""Per-library extraction defaults. Optional resources live outside the library."""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pymupdf

SCHEMA = """
CREATE TABLE IF NOT EXISTS exhibit_preferences (
 id INTEGER PRIMARY KEY CHECK(id=1), engine TEXT NOT NULL, language TEXT NOT NULL, dpi INTEGER NOT NULL
);
"""
DEFAULT = dict(engine="layout", language="eng", dpi=0)
LANGUAGES = ("off", "eng", "chi_sim", "chi_sim+eng")
MODEL = Path(sys.prefix) / "share" / "doclayout.onnx"


def tessdata():
    return Path(os.environ.get("TESSDATA_PREFIX") or Path(sys.prefix) / "share" / "tessdata")


def capabilities():
    layout = hasattr(pymupdf.Page, "get_layout") and importlib.util.find_spec("pymupdf.layout") is not None
    return dict(layout=layout,
                yolo=MODEL.is_file() and all(importlib.util.find_spec(m) for m in ("onnxruntime", "numpy", "PIL")),
                languages=[k for k in LANGUAGES if k == "off" or
                           all((tessdata() / (lang+".traineddata")).is_file() for lang in k.split("+"))])


def load(registry):
    registry.ensure_schema(SCHEMA)
    row = registry.one("SELECT engine,language,dpi FROM exhibit_preferences WHERE id=1")
    return dict(row) if row else DEFAULT.copy()


def validate(body):
    engine, language, dpi = (body.get(k) for k in DEFAULT)
    if (engine not in ("rules", "layout", "yolo") or language not in LANGUAGES
            or type(dpi) is not int or dpi not in (0, 144, 216, 288)):
        raise ValueError("请检查识别方式、语言与分辨率。")
    caps = capabilities()
    if engine == "yolo" and not caps["yolo"]:
        raise ValueError("未安装本地 DocLayout-YOLO 模型或运行环境。")
    if language not in caps["languages"]:
        raise ValueError("未安装所选 OCR 语言包。")
    return dict(engine=engine, language=language, dpi=dpi)


def save(registry, body):
    opts = validate(body)
    registry.ensure_schema(SCHEMA)
    registry.execute("INSERT OR REPLACE INTO exhibit_preferences VALUES(1,?,?,?)",
                     (opts["engine"], opts["language"], opts["dpi"]))
    return opts


def scale(registry, default):
    return load(registry)["dpi"]/72 or default
