"""Strategy 生命周期与转发测试（try/finally、回调内 stop 不自锁、注解）。"""

from __future__ import annotations

import asyncio

import pytest

from powerquant import PlaceOrderError, PlaceReceipt, Strategy

from mock_server import DEFAULT_TEST_TOKEN, MockPQServer


async def wait_until(pred, timeout: float = 3.0, step: float = 0.02) -> None:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if pred():
            return
        await asyncio.sleep(step)
    raise AssertionError("wait_until 超时")


async def test_run_finally_on_stop_and_close_on_exception() -> None:
    stopped: list[str] = []

    class CrashStart(Strategy):
        session = "crash-start"

        channel = "md:ctp:default"
        topics = ["fut.tick:*"]

        async def on_start(self) -> None:
            raise PlaceOrderError("risk_rejected", "boom-start")

        async def on_stop(self) -> None:
            stopped.append("stopped")

    async with MockPQServer() as server:
        s = CrashStart()
        with pytest.raises(PlaceOrderError):
            await s.run(server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN)
        assert stopped == ["stopped"]
        assert s.client is None


async def test_run_cancelled_still_calls_on_stop_and_close() -> None:
    stopped: list[str] = []
    started = asyncio.Event()

    class CancelMe(Strategy):
        session = "cancel-me"
        channel = "md:ctp:default"
        topics = ["fut.tick:*"]

        async def on_start(self) -> None:
            started.set()

        async def on_stop(self) -> None:
            stopped.append("stopped")

    async with MockPQServer() as server:
        s = CancelMe()
        task = s.start_in_task(
            server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped == ["stopped"]
        assert s.client is None


async def test_stop_inside_on_tick_does_not_self_lock() -> None:
    stopped: list[str] = []
    tick_seen = asyncio.Event()

    class StopOnTick(Strategy):
        session = "stop-on-tick"
        channel = "md:ctp:default"
        topics = ["fut.tick:*"]

        async def on_tick(self, tick: dict) -> None:
            tick_seen.set()
            await self.stop()

        async def on_stop(self) -> None:
            stopped.append("stopped")

    async with MockPQServer() as server:
        s = StopOnTick()
        task = s.start_in_task(
            server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
        )
        await wait_until(lambda: s.client is not None and s.client.connected)
        await wait_until(lambda: s.consistent)
        await server.push_event(
            {"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 1, "seq": 1, "data": {}}
        )
        await asyncio.wait_for(tick_seen.wait(), timeout=3)
        t0 = asyncio.get_event_loop().time()
        await asyncio.wait_for(task, timeout=2.0)
        assert asyncio.get_event_loop().time() - t0 < 2.0, "回调内 stop 不应自等 5s"
        assert stopped == ["stopped"]
        assert s.client is None


async def test_stop_inside_on_start_does_not_self_lock() -> None:
    stopped: list[str] = []

    class StopOnStart(Strategy):
        session = "stop-on-start"
        channel = "md:ctp:default"
        topics = ["fut.tick:*"]

        async def on_start(self) -> None:
            await self.stop()

        async def on_stop(self) -> None:
            stopped.append("stopped")

    async with MockPQServer() as server:
        s = StopOnStart()
        t0 = asyncio.get_event_loop().time()
        await asyncio.wait_for(
            s.run(server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN),
            timeout=3.0,
        )
        assert asyncio.get_event_loop().time() - t0 < 3.0
        assert stopped == ["stopped"]
        assert s.client is None


async def test_strategy_place_order_forward_and_receipt() -> None:
    class Trader(Strategy):
        session = "trader/i-01"
        topics = ["order:*"]

    async with MockPQServer() as server:
        s = Trader()
        started = asyncio.Event()

        async def on_start() -> None:
            started.set()

        s.on_start = on_start  # type: ignore[method-assign]
        task = s.start_in_task(
            server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        receipt = await s.client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
            price=3200.0,
            volume=1,
        )
        assert isinstance(receipt, PlaceReceipt)
        assert receipt.account == "acct1" and receipt.volume == 1
        assert (receipt.client_order_id or "").startswith("trader_i-01/")
        retried = await s.client.retry_place_order(receipt.context)
        assert retried.client_order_id == receipt.client_order_id
        assert retried.deduped is True
        await s.stop()
        await task
        assert s.client is None


def test_strategy_does_not_forward_order_or_retry() -> None:
    """W-6：Strategy 只调用其 client，不转发下单/重试/管理命令。"""
    for name in ("place_order", "futures_order", "stock_order", "retry"):
        assert not hasattr(Strategy, name), f"Strategy 仍转发 {name}"
