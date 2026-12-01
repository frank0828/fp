"""证券标识 Module：代码规范化、资产类型和沪深京市场解析。

股票/ETF 的数字标识才补六位；指数必须携带市场，行业等自有标识不经过本模块。
证券名称和上市状态不从代码猜测，保留现有目录名称。
"""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Security:
    code: str
    market: str
    asset_type: str = "stock"

    @property
    def ts_code(self):
        return f"{self.code}.{self.market}"


def _split(value):
    text = str(value).strip().split("_", 1)[0].upper()
    suffix = re.fullmatch(r"(\d{1,6})\.(SH|SZ|BJ|SS)", text)
    prefix = re.fullmatch(r"(SH|SZ|BJ)\.?([0-9]{1,6})", text)
    if suffix:
        return suffix[1], "SH" if suffix[2] == "SS" else suffix[2]
    if prefix:
        return prefix[2], prefix[1]
    if re.fullmatch(r"[0-9]{1,6}", text):
        return text, None
    raise ValueError(f"无效证券标识: {value!r}")


def normalize_code(value):
    code, _market = _split(value)
    return code.zfill(6)


def resolve(value, asset_type="stock") -> Security:
    code, explicit = _split(value)
    if asset_type == "index":
        if explicit is None:
            raise ValueError("指数必须显式携带市场标识，不能按股票规则推断")
        return Security(code, explicit, asset_type)
    code = code.zfill(6)
    if asset_type == "stock":
        if code.startswith(("60", "68", "90")):
            market = "SH"
        elif code.startswith(("00", "30", "20")):
            market = "SZ"
        elif code.startswith(("4", "8", "92")):
            market = "BJ"
        else:
            raise ValueError(f"未知股票市场: {code}")
    elif asset_type == "etf":
        if code.startswith("5"):
            market = "SH"
        elif code.startswith(("15", "16", "18")):
            market = "SZ"
        else:
            raise ValueError(f"未知 ETF 市场: {code}")
    else:
        raise ValueError(f"不支持的资产类型: {asset_type}")
    if explicit and explicit != market:
        raise ValueError(f"证券市场冲突: {value!r} 与 {market}")
    return Security(code, market, asset_type)


def market_prefix(value, asset_type="stock"):
    return resolve(value, asset_type).market.lower()
