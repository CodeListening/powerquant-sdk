"""Strategy —— 策略基类（回调范式 + 一致性守卫 + 幂等下单 + 生命周期）。

范式::

    class MaCross(Strategy):
        session = "ma-cross/i-01"          # 会话/续传基线（缺省自动生成）
        filter = {"account": ["你的账户名"]}  # 可选：pre-seq 订阅过滤

        async def on_start(self) -> None: ...            # 一致态就绪后调用一次
        async def on_tick(self, tick: Tick) -> None: ... # fut.tick:<合约>
        async def on_bar(self, bar: Bar) -> None: ...   # fut.bar:<合约>:<周期>
        async def on_order(self, order: Order) -> None: ...  # order:*（含自己的单）
        async def on_trade(self, trade: Trade) -> None: ...
        async def on_position(self, data: PositionSnapshot) -> None: ...
        async def on_account(self, data: AccountView | Account) -> None: ...
        async def on_resync(self, snapshot: ResyncResult) -> None: ...  # full_resync 校准
        async def on_consistency(self, consistent: bool) -> None: ...

        await strategy.run(ws_url=..., rest_base=..., token=...)

    类内下单恒走 ``self.client.place_order``（自动幂等键 + 一致性守卫）；策略代码
    **不直接触碰 WS 帧**——连接、续传、补发、重同步都是 SDK 的事。
    Strategy 不转发下单/重试/管理命令，只用 ``self.client``。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .client import ClientConfig, PQClient
from .errors import InconsistentStateError, PlaceOrderError, UnknownOutcome
from .models import (
    Account,
    AccountView,
    Bar,
    Order,
    PositionSnapshot,
    ResyncResult,
    Tick,
    Trade,
)
from .models import (
    Account,
    AccountView,
    Bar,
    Order,
    PositionSnapshot,
    ResyncResult,
    Tick,
    Trade,
)
from .protocol import Event

log = logging.getLogger("powerquant")


class Strategy:
    """策略基类：子类覆写 ``on_*`` 回调；:meth:`run` 托管连接生命周期。

    0.3.0 起身份由 token id 承载（订单 ``source = strategy:<token-id>``）；
    策略类不再声明 ``strategy_id``，``session`` 仅作断线续传基线。
    """

    #: 会话/续传基线（subscribe.session；None = 自动生成，连接实例内稳定）。
    session: str | None = None
    #: 订阅 topics（整组；重连自动续传）。
    topics: list[str] = ["order:*", "trade:*", "position:*", "account:*"]
    #: subscribe.filter（pre-seq 会话级过滤：account/asset/kind，字段内 OR、字段间 AND）。
    filter: dict[str, list[str]] | None = None
    #: 行情订阅通道（三段 gateway id，如 "md:ctp:default"）；topics 含行情 topic 时必填。
    channel: str | None = None

    def __init__(self) -> None:
        self.client: PQClient | None = None
        self._run_task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()

    # ------------------------------------------------------------ 生命周期

    async def run(
        self,
        ws_url: str,
        rest_base: str | None = None,
        token: str | None = None,
        topics: list[str] | None = None,
        request_timeout: float = 15.0,
    ) -> None:
        """托管运行：连接 → hello → subscribe → REST 校准 → 事件回调；
        直到 :meth:`stop`（异常/Ctrl-C 也保证 on_stop + close）。"""
        cfg = ClientConfig(
            ws_url=ws_url,
            rest_base=rest_base,
            token=token,
            session=self.session,
            request_timeout=request_timeout,
        )
        client = PQClient(cfg)
        self.client = client
        client.add_event_handler(self._dispatch)
        client.add_resync_handler(self._on_resync_safe)
        client.add_state_handler(self._on_state_safe)
        try:
            await client.connect(
                topics if topics is not None else self.topics,
                self.filter,
                channel=self.channel,
            )
            # 启动校准失败保持不一致态：等恢复一致后再调 on_start（不抢跑）
            while not self._stopped.is_set() and not client.consistent:
                await asyncio.sleep(0.05)
            if not self._stopped.is_set():
                await self._safe(self.on_start)
            await self._stopped.wait()
        finally:
            try:
                await self._safe(self.on_stop)
            finally:
                await client.close()
                self.client = None

    def start_in_task(self, ws_url: str, **kw: Any) -> asyncio.Task[None]:
        """便捷：后台任务运行（测试/脚本形态）。"""
        self._run_task = asyncio.create_task(self.run(ws_url, **kw))
        return self._run_task

    async def stop(self) -> None:
        """置停止事件；外部调用时等待 run 收尾（回调内调用不自等）。"""
        self._stopped.set()
        task = self._run_task
        if task is None or task.done() or task is asyncio.current_task():
            return
        if self.client is not None and self.client.in_callback:
            # 回调在连接泵里跑：等 run 会绕回 close 取消当前任务造成自锁
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), 5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()

    # ------------------------------------------------------------ 一致性面

    @property
    def consistent(self) -> bool:
        """事件流一致性（False = 缺口补发中/重同步中；下单会被拒）。"""
        return self.client.consistent if self.client else False

    # ------------------------------------------------------------ 事件路由

    async def _dispatch(self, ev: Event) -> None:
        kind = ev.kind
        table = {
            "tick": self.on_tick,
            "bar": self.on_bar,
            "order": self.on_order,
            "trade": self.on_trade,
            "position": self.on_position,
            "account": self.on_account,
        }
        fn = table.get(kind)
        if fn is not None:
            payload = ev.data if kind in ("position", "account") else _row_of(ev)
            await self._safe(lambda: fn(payload))

    async def _on_resync_safe(self, snapshot: ResyncResult) -> None:
        if snapshot.get("reason") == "sync_init":
            # 签票前的应用失败必须回传给客户端，不能继续确认。
            await self.on_resync(snapshot)
            return
        await self._safe(lambda: self.on_resync(snapshot))

    async def _on_state_safe(self, consistent: bool) -> None:
        await self._safe(lambda: self.on_consistency(consistent))

    @staticmethod
    async def _safe(fn, *args: Any) -> None:
        try:
            import inspect

            result = fn(*args)
            if inspect.isawaitable(result):
                await result
        except (InconsistentStateError, PlaceOrderError, UnknownOutcome):
            raise
        except Exception:  # noqa: BLE001 —— 回调异常不拖垮事件泵
            log.exception("回调异常（%s）", getattr(fn, "__name__", fn))

    # ------------------------------------------------------------ 回调钩子（缺省 no-op）

    async def on_start(self) -> None:
        """一致态就绪（首连校准完成后）调用一次。"""

    async def on_stop(self) -> None:
        """停止前调用。"""

    async def on_tick(self, tick: Tick) -> None:
        """行情 tick（data = Tick 行）。"""

    async def on_bar(self, bar: Bar) -> None:
        """final bar（data = Bar 行）。"""

    async def on_order(self, order: Order) -> None:
        """订单回报（data = Order 行；source = strategy:<token-id> 归因）。"""

    async def on_trade(self, trade: Trade) -> None:
        """成交回报。"""

    async def on_position(self, data: PositionSnapshot) -> None:
        """持仓更新（data = {account, positions:[...]}，净额模型）。"""

    async def on_account(self, data: AccountView | Account) -> None:
        """账户资金更新。"""

    async def on_resync(self, snapshot: ResyncResult) -> None:
        """full_resync / 启动校准：用 REST 快照对齐内部状态后再交易。"""

    async def on_consistency(self, consistent: bool) -> None:
        """一致性态变化（False 期间下单会被拒）。"""


def _row_of(ev: Event) -> dict[str, Any]:
    """tick/bar/order/trade 事件 data 即行；position/account 为包裹形状原样。"""
    return ev.data
