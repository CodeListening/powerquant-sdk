"""幂等键生成器：
``<prefix>/<yyyymmdd>/<rand6>/<seq:04d>``。

``rand6`` 为**生成器实例启动时**生成的随机因子（[a-z0-9]6 位）；同进程同实例
seq 单调递增，跨进程/跨实例重启靠随机因子防撞键（同实例重启不再复用当日首键）。
``prefix`` 由调用方给出（0.3.0 起 PQClient 传 session）；
``/`` 洗成 ``_`` 保证键四段可拆。
"""

from __future__ import annotations

import itertools
import secrets
import string
from datetime import datetime, timezone, timedelta

#: 北京 UTC+8（交易日口径）。
_BJT = timezone(timedelta(hours=8))
_RAND_ALPHABET = string.ascii_lowercase + string.digits


def today_beijing() -> str:
    """北京时间日期串（yyyymmdd；交易日口径同服务端）。"""
    return datetime.now(_BJT).strftime("%Y%m%d")


class ClientOrderIdGenerator:
    """线程不安全（asyncio 单 loop 语义）；:meth:`next_id` 单调递增。"""

    def __init__(self, session: str) -> None:
        self._session = session.replace("/", "_")
        self._day = today_beijing()
        self._rand6 = "".join(secrets.choice(_RAND_ALPHABET) for _ in range(6))
        self._seq = itertools.count(1)

    def next_id(self) -> str:
        day = today_beijing()
        if day != self._day:  # 跨日翻新（键里带日期，视觉可对账）
            self._day = day
        return f"{self._session}/{day}/{self._rand6}/{next(self._seq):04d}"
