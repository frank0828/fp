"""周期校验 Interface：结束时刻标签与交易时段，不凭目录名认定实际周期。"""
from __future__ import annotations

import pandas as pd

from .storage.atomic import validate_frame


def validate_minute(frame, period):
    """检查标准分钟帧；缺 bar 不当作停牌，完整交易日另由日历审计。"""
    n = int(period)
    if n not in (1, 5, 15, 30, 60):
        raise ValueError(f"供应商分钟周期不支持: {period}")
    validate_frame(frame, ("timestamps",), "timestamps")
    if frame.empty:
        raise ValueError("分钟返回为空")
    ts = pd.to_datetime(frame["timestamps"], errors="raise")
    minute = ts.dt.hour * 60 + ts.dt.minute
    am = minute.between(571, 690)
    pm = minute.between(781, 900)
    origin = minute.where(~am, 570).where(~pm, 780)
    if (~(am | pm) | (ts.dt.second != 0) | (ts.dt.microsecond != 0)).any():
        raise ValueError("分钟标签不属于连续竞价结束时刻")
    if ((minute - origin) % n != 0).any():
        raise ValueError(f"实际时间标签与 {n}min 周期不符")
    return frame
