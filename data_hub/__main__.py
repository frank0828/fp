# -*- coding: utf-8 -*-
"""
`python -m data_hub` 入口 → 转交统一 CLI。
"""
from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
