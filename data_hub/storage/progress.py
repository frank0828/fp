"""逐标的日期进度：请求前登记，确认发布后解除；中断不会丢失待补日期。"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .atomic import transaction, write_json
from ..securities import normalize_code
from ..config import INDEX_CONFIG


class DateProgress:
    def __init__(self, data_root, dataset, code):
        if dataset in ("stock_daily", "stock_weekly", "stock_monthly"):
            self.code = normalize_code(code)
        elif dataset == "index_daily" and code in INDEX_CONFIG:
            self.code = code
        else:
            raise ValueError("尚未登记此数据集或指数进度契约")
        self.dataset = dataset
        self.path = Path(data_root) / "_meta" / "progress" / dataset / f"{self.code}.json"

    def pending(self):
        if not self.path.exists():
            return []
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if value.get("dataset") != self.dataset or value.get("code") != self.code:
            raise ValueError("进度文件归属不一致")
        dates = value.get("pending_dates")
        if not isinstance(dates, list) or any(not isinstance(d, str) for d in dates):
            raise ValueError("进度日期格式错误")
        if dates != sorted(set(dates)):
            raise ValueError("进度日期重复或乱序")
        for date in dates:
            parsed = pd.to_datetime(date, format="%Y%m%d", errors="raise")
            if parsed.strftime("%Y%m%d") != date:
                raise ValueError("进度日期格式错误")
        return dates

    def begin(self, dates):
        self._update(add=dates)

    def complete(self, dates):
        self._update(remove=dates)

    def _update(self, add=(), remove=()):
        with transaction(self.path):
            pending = sorted((set(self.pending()) | set(add)) - set(remove))
            write_json({"schema_version": 1, "dataset": self.dataset, "code": self.code,
                        "pending_dates": pending, "state": "pending" if pending else "complete",
                        "updated_at": pd.Timestamp.now(tz="UTC").isoformat()}, self.path)
