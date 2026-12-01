"""内容寻址的数据质量记录；生产 CSV 路径和字段契约保持不变。"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .atomic import fingerprint, write_json


_DOMAINS = {"stock_data", "index_data", "concept_data_new", "industry_data", "ths_industry_data",
            "1min", "5min", "minute5", "minute5_board", "minute_board_synth", "minute_ths", "etf_index_db"}


def metadata_path(path, version):
    path = Path(path).resolve()
    root = next((p.parent for p in reversed(path.parents) if p.name in _DOMAINS), path.parent)
    identity = hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()
    return root / "_meta" / "datasets" / identity / f"{version}.json"


def write_metadata(path, version, record):
    """必须在对应数据替换前完成；旧文件仍匹配其旧版本记录。"""
    value = dict(record, path=str(Path(path).resolve()), sha256=version, state="complete")
    write_json(value, metadata_path(path, version))


def read_metadata(path, version=None):
    """历史无记录时明确返回未知，不能猜测历史写入源。"""
    version = version or fingerprint(path)
    manifest = metadata_path(path, version)
    if not manifest.exists():
        return {"state": "unverified", "history_source": "unknown"}
    value = json.loads(manifest.read_text(encoding="utf-8"))
    if (value.get("state") != "complete" or value.get("sha256") != version
            or Path(value.get("path", "")).resolve() != Path(path).resolve()):
        raise RuntimeError("数据版本记录不完整或不匹配")
    return value
