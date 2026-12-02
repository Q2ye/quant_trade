# -*- coding: utf-8 -*-
"""运行环境判定（单一判据，跨模块共用）。

为什么在 ``shared``：``modules/strategy`` 与 ``modules/monitor`` 都要用同一口径判断
「当前进程是不是生产」，而模块之间**禁止直接 import**（依赖方向 modules → shared →
core）。把口径下沉到 shared，两边都从这里取，避免又出现第二份 ``os.getenv`` 解析。

环境来源：``os.getenv("ENVIRONMENT", "development")`` —— 与
``shared.database.session.session_manager._assert_environment_safety`` 同源
（``main.py --mode`` 会把 mode 写进该变量，``config_manager`` 加载 ``.env`` 时也会写入）。

判据只做纯字符串归一，不读 DB、不依赖任何模块，便于单测与多入口复用。
"""

from __future__ import annotations

import os
from typing import Optional


def normalize_environment(env: Optional[str] = None) -> str:
    """环境名归一：取 ``ENVIRONMENT``，去空白、小写；空值回落 development。

    兼容 ``Environment`` 枚举（str Enum 的 ``str()`` 不是 value，必须取 ``.value``）。
    """
    raw = env if env is not None else os.getenv("ENVIRONMENT", "development")
    raw = getattr(raw, "value", raw)
    return (str(raw or "").strip().lower()) or "development"


def is_production_env(env: Optional[str] = None) -> bool:
    """是否生产环境（**唯一**判据；未知/空值一律按非生产处理）。"""
    return normalize_environment(env) == "production"


__all__ = ["normalize_environment", "is_production_env"]
