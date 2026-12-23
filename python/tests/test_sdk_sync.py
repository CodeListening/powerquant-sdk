"""SDK 同步：md_source 透传、历史上游 source、on_bar 原样透传（走假服务端）。"""

from __future__ import annotations

import asyncio

import pytest

from powerquant import Strategy
from powerquant.client import ClientConfig, PQClient

from mock_server import DEFAULT_TEST_TOKEN, MockPQServer


async def wait_until(pred, timeout: float = 3.0, step: float = 0.02) -> None:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if pred():
            return
        await asyncio.sleep(step)
    raise AssertionError("wait_until 超时")


def no_rest(monkeypatch) -> None:
    """策略用例不走真实 REST（启动校准直接置一致态）。"""

    async def fast_resync(self, *, reason: str) -> None:
        self._set_consistent(True)

    monkeypatch.setattr(PQClient, "resync", fast_resync)


def mk_strategy(cls: type[Strategy]) -> Strategy:
    return cls()


async def test_default_hello_omits_md_source(monkeypatch) -> None:
    """基类缺省不带 md_source 键（落服务端设置默认 market_data.md_source_default）。"""

    class DefaultStrategy(Strategy):
        session = "sdk-sync-default"
        topics = ["fut.bar:rb2701.SHFE:M1"]

    no_rest(monkeypatch)
    async with MockPQServer() as server:
        s = mk_strategy(DefaultStrategy)
        s.start_in_task(
            server.ws_url, rest_base="http://127.0.0.1:1", token=DEFAULT_TEST_TOKEN
        )
        await wait_until(lambda: bool(server.hello_seen))
        hello = server.hello_seen[-1]
        assert hello == {}
        assert "md_source" not in hello
        assert "strategy_id" not in hello and "instance_id" not in hello
        assert server.subscribe_records[-1].session == "sdk-sync-default"
        await s.stop()


@pytest.mark.parametrize("value", ["auto", "local", "official"])
async def test_subclass_md_source_in_hello(monkeypatch, value: str) -> None:
    """子类显式 md_source 生效并随 hello 发出（auto 为显式锁定合并流）。"""

    class ExplicitStrategy(Strategy):
        session = "sdk-sync-explicit"
        md_source = value
        topics = ["fut.bar:rb2701.SHFE:M1"]

    no_rest(monkeypatch)
    async with MockPQServer() as server:
        s = mk_strategy(ExplicitStrategy)
        s.start_in_task(
            server.ws_url, rest_base="http://127.0.0.1:1", token=DEFAULT_TEST_TOKEN
        )
        await wait_until(lambda: bool(server.hello_seen))
        assert server.hello_seen[-1] == {"md_source": value}
        await s.stop()


async def test_invalid_md_source_rejected_before_hello(monkeypatch) -> None:
    """词表外 md_source 客户端即拒，不建连、不发 hello。"""

    class BadStrategy(Strategy):
        session = "sdk-sync-bad"
        md_source = "all"
        topics = ["fut.bar:rb2701.SHFE:M1"]

    no_rest(monkeypatch)
    async with MockPQServer() as server:
        s = mk_strategy(BadStrategy)
        with pytest.raises(ValueError, match="md_source"):
            await s.run(server.ws_url, rest_base="http://127.0.0.1:1")
        assert server.hello_seen == []
        assert server.received_frames == []
        assert s.client is None

    with pytest.raises(ValueError, match="md_source"):
        PQClient(ClientConfig(ws_url="ws://127.0.0.1:1/ws", md_source="server"))


async def test_kline_source_param_shape() -> None:
    """kline：缺省不带 source；显式值透传；词表外客户端拒。"""
    client = PQClient(ClientConfig(ws_url="ws://127.0.0.1:1/ws"))
    seen: list[tuple[str, dict]] = []

    async def fake_rest_get(path: str, params=None):
        seen.append((path, dict(params or {})))
        return {"bars": []}

    client.rest_get = fake_rest_get  # type: ignore[method-assign]
    await client.kline("au2612.SHFE")
    assert seen[-1] == (
        "/api/v1/kline",
        {"symbol": "au2612.SHFE", "period": "M1", "count": "100"},
    )
    assert "source" not in seen[-1][1]
    for src in ("auto", "local", "official"):
        await client.kline("au2612.SHFE", "M5", 50, source=src)
        assert seen[-1][1] == {
            "symbol": "au2612.SHFE",
            "period": "M5",
            "count": "50",
            "source": src,
        }
    with pytest.raises(ValueError, match="source"):
        await client.kline("au2612.SHFE", source="bogus")
    await client.close()


async def test_on_bar_passes_frames_through_untouched(monkeypatch) -> None:
    """final（无 forming 键）与 forming 帧都原样到 on_bar，extra.src 不被改写。"""

    class BarStrategy(Strategy):
        session = "sdk-sync-bar"
        topics = ["fut.bar:rb2701.SHFE:M1"]

        def __init__(self) -> None:
            super().__init__()
            self.bars: list[dict] = []

        async def on_bar(self, bar: dict) -> None:
            self.bars.append(bar)

    no_rest(monkeypatch)
    async with MockPQServer() as server:
        s = BarStrategy()
        s.start_in_task(
            server.ws_url, rest_base="http://127.0.0.1:1", token=DEFAULT_TEST_TOKEN
        )
        await wait_until(lambda: bool(server.subscribe_records))
        final = {
            "symbol": "rb2701.SHFE",
            "ts": 1765500060000,
            "open": 3200.0,
            "high": 3205.0,
            "low": 3198.0,
            "close": 3203.0,
            "volume": 12,
            "amount": 3843600.0,
            "open_interest": 100,
            "tick_cnt": 8,
            "extra": {"complete": True, "first_tick_ts": 1765500000000, "src": "server"},
        }
        forming = {
            "symbol": "rb2701.SHFE",
            "ts": 1765500120000,
            "open": 3203.0,
            "high": 3206.0,
            "low": 3201.0,
            "close": 3204.0,
            "volume": 3,
            "amount": 961200.0,
            "open_interest": 101,
            "tick_cnt": 2,
            "extra": {
                "forming": True,
                "complete": False,
                "as_of_ts": 1765500065000,
                "src": "local",
            },
        }
        for seq, data in enumerate((final, forming), start=1):
            await server.push_event(
                {
                    "v": 1,
                    "type": "event",
                    "topic": "fut.bar:rb2701.SHFE:M1",
                    "ts": 1765500000000 + seq,
                    "seq": seq,
                    "data": data,
                }
            )
        await wait_until(lambda: len(s.bars) == 2)
        assert s.bars[0] == final
        assert "forming" not in s.bars[0]["extra"]
        assert s.bars[0]["extra"]["src"] == "server"
        assert s.bars[1] == forming
        assert s.bars[1]["extra"]["forming"] is True
        assert s.bars[1]["extra"]["src"] == "local"
        await s.stop()
