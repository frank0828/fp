"""完整快照发布与只读 Interface；逐文件原子替换，不是跨文件事务。

旧读方不检查完成标记，仍可能看到中途状态；新读方校验批次和内容哈希。
"""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

import pandas as pd

from .atomic import check_write_path, fingerprint, transaction, validate_frame, write_frame, write_json


def publish_snapshot(frames, marker, *, expected_paths, keys=(), encoding="utf-8-sig"):
    """先验证并暂存全部分组，再发布；不完整输入不会改变旧批次。"""
    targets = {check_write_path(p): df.copy() for p, df in frames.items()}
    expected = [check_write_path(p) for p in expected_paths]
    marker = check_write_path(marker)
    if (not expected or len(set(expected)) != len(expected)
            or len(targets) != len(frames) or set(targets) != set(expected)
            or marker in targets):
        raise ValueError("快照目标必须与全部预期文件一一对应")
    for frame in targets.values():
        validate_frame(frame, keys)
        if frame.empty:
            raise ValueError("快照分组为空，拒绝发布")
    batch = uuid4().hex
    staged = {}
    with ExitStack() as stack:
        # 固定顺序避免两个批次以相反顺序取锁。
        for path in sorted([marker, *targets], key=lambda p: os.path.normcase(str(p))):
            stack.enter_context(transaction(path))
        for path, frame in targets.items():
            if path.exists():
                previous = pd.read_csv(path, dtype=str, encoding=encoding)
                validate_frame(previous, keys)
                if list(previous.columns) != list(frame.columns):
                    raise ValueError(f"快照字段契约变化: {path}")
        try:
            for path, frame in targets.items():
                stage = path.with_name(f".{path.name}.{batch}.stage")
                staged[path] = stage
                write_frame(frame, stage, keys=keys, encoding=encoding, expected_hash=None)
            manifest = {
                "batch": batch, "state": "publishing", "encoding": encoding,
                "keys": list(keys), "created_at": datetime.now(timezone.utc).isoformat(),
                "files": [{"path": str(path), "sha256": fingerprint(staged[path]),
                           "rows": len(frame), "columns": list(frame.columns)}
                          for path, frame in targets.items()],
            }
            write_json(manifest, marker)
            for path, stage in staged.items():
                os.replace(stage, path)
            manifest["state"] = "complete"
            write_json(manifest, marker)
            return manifest
        finally:
            for stage in staged.values():
                if stage.exists():
                    stage.unlink()


def read_snapshot(marker):
    """只读且不创建锁文件；并发发布或内容不匹配时明确拒绝。"""
    marker = Path(marker).resolve()
    version = fingerprint(marker)
    manifest = json.loads(marker.read_text(encoding="utf-8"))
    if manifest.get("state") != "complete" or not manifest.get("files"):
        raise RuntimeError("快照批次未完整发布")
    loaded = {}
    for entry in manifest["files"]:
        path = Path(entry["path"])
        if path in loaded or fingerprint(path) != entry["sha256"]:
            raise RuntimeError(f"快照文件版本不一致: {path}")
        frame = pd.read_csv(path, dtype=str, encoding=manifest["encoding"])
        validate_frame(frame, manifest.get("keys", ()))
        if (len(frame) != entry["rows"] or list(frame.columns) != entry["columns"]
                or fingerprint(path) != entry["sha256"]):
            raise RuntimeError(f"快照读取期间变化或契约不符: {path}")
        loaded[path] = frame
    if fingerprint(marker) != version:
        raise RuntimeError("快照读取期间批次变化")
    return loaded
