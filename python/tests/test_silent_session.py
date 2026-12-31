"""交易会话静默（ChannelStopped / ChannelResumed）生命周期测试。

信号源：desktop 既有控制面 `hq.channel:<id>` push_direct 帧（seq=0/replay=true）。
"""

from __future__ import annotations

import asyncio

import pytest

from powerquant import CommandError, PlaceOrderError, Strategy

from mock_server import DEFAULT_TEST_TOKEN, MockPQServer


def _channel_frame(code: str, channel: str = "ctp") -> dict:
    status = "disconnected" if code == "channel_stopped" else "connected"
    return {
        "v": 1,
        "type": "event",
        "topic": f"hq.channel:{channel}",
        "ts": 1,
        "seq": 0,
        "replay": True,
        "data": {"code": code, "channel": channel, "status": status, "error": None},
    }


async def wait_until(pred, timeout: float = 3.0, step: float = 0.02) -> None:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if pred():
            return
        await asyncio.sleep(step)
    raise AssertionError("wait_until 超时")


class SilentStrategy(Strategy):
    session = "silent-session"
    topics = ["order:*", "fut.tick:*"]
    channel = "md:ctp:default"


async def test_stopped_is_silent_heartbeat_only_and_resumed_recovers() -> None:
    started: list[bool] = []
    stopped: list[bool] = []
    resyncs: list[dict] = []

    class S(SilentStrategy):
        async def on_start(self) -> None:
            started.append(True)

        async def on_stop(self) -> None:
            stopped.append(True)

        async def on_resync(self, snapshot: dict) -> None:
            resyncs.append(snapshot)

    async with MockPQServer() as server:
        s = S()
        task = s.start_in_task(
            server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
        )
        await wait_until(lambda: s.client is not None and s.consistent)
        await wait_until(lambda: started == [True])

        await server.push_event(_channel_frame("channel_stopped"))
        await wait_until(lambda: s.client is not None and s.client.silent)
        assert not s.consistent
        assert not task.done() and stopped == []

        # WS 保活与 ping/pong 照常
        pong = await s.client._ws_request("ping", {})  # type: ignore[union-attr]
        assert pong.get("pong") is True
        assert s.client.connected  # type: ignore[union-attr]
        assert len(server.ws_handshakes) == 1

        before = len(server.rest_requests)
        with pytest.raises(PlaceOrderError) as ei:
            await s.client.place_order(
                account="acct1", inst="rb2705.SHFE", direction="buy", offset="open",
                price=3200.0, volume=1,
            )
        assert ei.value.code == "trading_session_offline"
        with pytest.raises(CommandError) as eq:
            await s.client.get_orders("acct1")  # type: ignore[union-attr]
        assert eq.value.code == "trading_session_offline"
        assert len(server.rest_requests) == before, "静默期间不发下单/交易查询"

        await server.push_event(_channel_frame("channel_resumed"))
        await wait_until(lambda: not s.client.silent and s.consistent)  # type: ignore[union-attr]
        assert any(r.get("reason") == "channel_resumed" for r in resyncs)
        assert all(k in resyncs[-1] for k in ("accounts", "positions", "orders"))

        receipt = await s.client.place_order(
            account="acct1", inst="rb2705.SHFE", direction="buy", offset="open",
            price=3200.0, volume=1,
        )
        assert receipt.state == "accepted"
        assert len(server.ws_handshakes) == 1
        await s.stop()
        await task
        assert stopped == [True] and s.client is None


async def test_login_logout_cycle_keeps_ws_and_strategy_alive() -> None:
    async with MockPQServer() as server:
        s = SilentStrategy()
        task = s.start_in_task(
            server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
        )
        await wait_until(lambda: s.consistent)
        for _ in range(3):
            await server.push_event(_channel_frame("channel_stopped"))
            await wait_until(lambda: s.client.silent)  # type: ignore[union-attr]
            await server.push_event(_channel_frame("channel_resumed"))
            await wait_until(lambda: not s.client.silent and s.consistent)  # type: ignore[union-attr]
            assert not task.done()
        assert len(server.ws_handshakes) == 1, "登录登出循环不重连 WS"
        await s.stop()
        await task


async def test_resumed_calibration_failure_keeps_trading_blocked() -> None:
    snapshots: list[dict] = []

    class S(SilentStrategy):
        async def on_resync(self, snapshot: dict) -> None:
            snapshots.append(snapshot)

    async with MockPQServer() as server:
        s = S()
        task = s.start_in_task(
            server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
        )
        await wait_until(lambda: s.consistent)
        await server.push_event(_channel_frame("channel_stopped"))
        await wait_until(lambda: s.client.silent)  # type: ignore[union-attr]

        server.rest_get_script["/api/v1/orders"] = [
            {"ok": False, "error": {"code": "unreachable", "message": "mock"}}
        ]
        await server.push_event(_channel_frame("channel_resumed"))
        await wait_until(lambda: any(r.get("failed") == ["orders"] for r in snapshots))
        assert s.client.silent and not s.consistent  # type: ignore[union-attr]
        with pytest.raises(PlaceOrderError) as ei:
            await s.client.place_order(
                account="acct1", inst="rb2705.SHFE", direction="buy", offset="open",
                price=3200.0, volume=1,
            )
        assert ei.value.code == "trading_session_offline"
        await server.push_event(_channel_frame("channel_resumed"))
        await wait_until(lambda: not s.client.silent and s.consistent)  # type: ignore[union-attr]
        assert (
            await s.client.place_order(
                account="acct1", inst="rb2705.SHFE", direction="buy", offset="open",
                price=3200.0, volume=1,
            )
        ).state == "accepted"
        await s.stop()
        await task
