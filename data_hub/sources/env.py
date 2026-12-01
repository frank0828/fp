# -*- coding: utf-8 -*-
"""
统一 .env 读取（全站唯一实现）。

严格按 KEY=VALUE 解析，并去引号、去行内注释。
读取优先级：.env 文件 > 系统环境变量。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Optional

from ..config import ENV_PATH, TUSHARE_TOKEN_KEY


def parse_env(env_path: Path = ENV_PATH) -> Dict[str, str]:
    """解析 .env 为 dict。

    规则：
      - 跳过空行与以 # 开头的整行注释
      - 按第一个 '=' 分割 KEY=VALUE
      - VALUE 去除首尾空白、成对引号；仅当出现 " #"（空格+井号）时截断行内注释
        （token 内不含空格，故该启发式不会误伤）
    """
    result: Dict[str, str] = {}
    env_path = Path(env_path)
    if not env_path.exists():
        return result

    with open(env_path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            # 去行内注释（仅在 " #" 处，避免误伤无空格 token）
            if " #" in value:
                value = value.split(" #", 1)[0].strip()
            # 去成对引号
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            if key:
                result[key] = value
    return result


def get_env(key: str, env_path: Path = ENV_PATH) -> Optional[str]:
    """读取任意配置项：优先 .env，回退系统环境变量；无则 None"""
    val = parse_env(env_path).get(key)
    if not val:
        val = os.getenv(key)
    val = val.strip() if isinstance(val, str) else val
    return val or None


def get_tushare_token(env_path: Path = ENV_PATH) -> Optional[str]:
    """读取 Tushare token（键名 TUSHARE_TOKEN）；无则 None"""
    return get_env(TUSHARE_TOKEN_KEY, env_path)
