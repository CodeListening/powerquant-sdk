"""幂等键生成器：
``<prefix>/<yyyymmdd>/<rand6>/<seq:04d>``。

``rand6`` 为**生成器实例启动时**生成的随机因子（[a-z0-9]6 位）；同进程同实例
seq 单调递增，跨进程/跨实例重启靠随机因子防撞键（同实例重启不再复用当日首键）。
``prefix`` 由调用方给出（0.3.0 起 PQClient 传 session）；
``/`` 洗成 ``_`` 保证键四段可拆；含空白或超长前缀替换空白/截断并追加
8 位哈希，前缀按序号最大 20 位预留，保证完整键恒为 1~128 UTF-8 字节
（服务端按字节限）。
"""

from __future__ import annotations

import hashlib
import itertools
import re
import secrets
import string
from datetime import datetime, timezone, timedelta

#: 北京 UTC+8（交易日口径）。
_BJT = timezone(timedelta(hours=8))
_RAND_ALPHABET = string.ascii_lowercase + string.digits
#: 序号最大预留 20 位：后缀 ``/yyyymmdd/rand6/seq`` 最长 37 字节。
_SEQ_MAX_DIGITS = 20
_PREFIX_MAX = 128 - (1 + 8 + 1 + 6 + 1 + _SEQ_MAX_DIGITS)
_WS_RE = re.compile(r"[\s\u0085]")


def _prefix_of(session: str) -> str:
    cleaned = _WS_RE.sub("_", session.replace("/", "_"))
    raw = cleaned.encode("utf-8")
    if cleaned == session.replace("/", "_") and cleaned and len(raw) <= _PREFIX_MAX:
        return cleaned
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:8]
    body = raw[: _PREFIX_MAX - 9]
    while body:
        try:
            head = body.decode("utf-8")
            break
        except UnicodeDecodeError:
            body = body[:-1]
    else:
        head = "s"
    return f"{head}_{digest}"


def today_beijing() -> str:
    """北京时间日期串（yyyymmdd；交易日口径同服务端）。"""
    return datetime.now(_BJT).strftime("%Y%m%d")


class ClientOrderIdGenerator:
    """线程不安全（asyncio 单 loop 语义）；:meth:`next_id` 单调递增。"""

    def __init__(self, session: str) -> None:
        self._session = _prefix_of(session)
        self._day = today_beijing()
        self._rand6 = "".join(secrets.choice(_RAND_ALPHABET) for _ in range(6))
        self._seq = itertools.count(1)

    def next_id(self) -> str:
        day = today_beijing()
        if day != self._day:  # 跨日翻新（键里带日期，视觉可对账）
            self._day = day
        seq_s = f"{next(self._seq):04d}"
        prefix = self._session
        over = len(f"{prefix}/{day}/{self._rand6}/{seq_s}".encode("utf-8")) - 128
        if over > 0:
            # 序号超过 20 位预留时截断前缀、保留完整序号（唯一性仍由序号保证）
            prefix = prefix.encode("utf-8")[: len(prefix.encode("utf-8")) - over].decode(
                "utf-8", "ignore"
            )
        return f"{prefix}/{day}/{self._rand6}/{seq_s}"
