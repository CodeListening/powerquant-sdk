"""Strategy —— 策略基类（回调范式 + 一致性守卫 + 幂等下单 + 生命周期）。

范式::

    class MaCross(Strategy):
        session = "ma-cross/i-01"          # 会话/续传基线（缺省自动生成）
        filter = {"account": ["你的账户名"]}  # 可选：pre-seq 订阅过滤

        async def on_start(self) -> None: ...            # 一致态就绪后调用一次
        async def on_tick(self, tick: dict) -> None: ... # fut.tick:<合约>
        async def on_bar(self, bar: dict) -> None: ...   # fut.bar:<合约>:<周期>
        async def on_order(self, order: dict) -> None: ...  # order:*（含自己的单）
        async def on_trade(self, trade: dict) -> None: ...
        async def on_position(self, data: dict) -> None: ...
        async def on_account(self, data: dict) -> None: ...
        async def on_resync(self, snapshot: dict) -> None: ...  # full_resync 校准
        async def on_consistency(self, consistent: bool) -> None: ...

        await strategy.run(ws_url=..., rest_base=..., token=...)

    类内下单恒走 :meth:`place_order`（自动幂等键 + 一致性守卫）；策略代码
    **不直接触碰 WS 帧**——连接、续传、补发、重同步都是 SDK 的事。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .client import ClientConfig, PlaceReceipt, PQClient
from .errors import InconsistentStateError, PlaceOrderError, UnknownOutcome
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
    #: 行情来源偏好（hello.md_source）：None = 不带该键（落服务端设置默认）；
    #: 显式 "auto" / "local" / "official" 锁定（"auto" 压过服务端设置默认）。
    md_source: str | None = None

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
            md_source=self.md_source,
        )
        client = PQClient(cfg)
        self.client = client
        client.add_event_handler(self._dispatch)
        client.add_resync_handler(self._on_resync_safe)
        client.add_state_handler(self._on_state_safe)
        try:
            await client.start(
                topics if topics is not None else self.topics,
                self.filter,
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

    # ------------------------------------------------------------ 下单面（范式入口）

    async def place_order(
        self,
        *,
        account: str,
        inst: str,
        direction: str,
        offset: str = "open",
        order_type: str = "gfd",
        price: float | None = None,
        volume: int,
        client_order_id: str | None = None,
    ) -> PlaceReceipt:
        """幂等下单（一致性守卫在 SDK；详见 :meth:`PQClient.place_order`）。"""
        if self.client is None:
            raise RuntimeError("策略未运行（run/start_in_task 之后再下单）")
        return await self.client.place_order(
            account=account,
            inst=inst,
            direction=direction,
            offset=offset,
            order_type=order_type,
            price=price,
            volume=volume,
            client_order_id=client_order_id,
        )

    async def retry(
        self, receipt_or_cid: PlaceReceipt | str, **overrides: Any
    ) -> PlaceReceipt:
        """断线后持同键重试（同键不产生第二笔柜台单）。"""
        if self.client is None:
            raise RuntimeError("策略未运行")
        return await self.client.retry_place_order(receipt_or_cid, **overrides)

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

    async def _on_resync_safe(self, snapshot: dict[str, Any]) -> None:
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

    async def on_tick(self, tick: dict[str, Any]) -> None:
        """行情 tick（data = Tick 行）。"""

    async def on_bar(self, bar: dict[str, Any]) -> None:
        """final bar（data = Bar 行）。"""

    async def on_order(self, order: dict[str, Any]) -> None:
        """订单回报（data = Order 行；source = strategy:<token-id> 归因）。"""

    async def on_trade(self, trade: dict[str, Any]) -> None:
        """成交回报。"""

    async def on_position(self, data: dict[str, Any]) -> None:
        """持仓更新（data = {account, positions:[...]}，净额模型）。"""

    async def on_account(self, data: dict[str, Any]) -> None:
        """账户资金更新。"""

    async def on_resync(self, snapshot: dict[str, Any]) -> None:
        """full_resync / 启动校准：用 REST 快照对齐内部状态后再交易。"""

    async def on_consistency(self, consistent: bool) -> None:
        """一致性态变化（False 期间下单会被拒）。"""


def _row_of(ev: Event) -> dict[str, Any]:
    """tick/bar/order/trade 事件 data 即行；position/account 为包裹形状原样。"""
    return ev.data
