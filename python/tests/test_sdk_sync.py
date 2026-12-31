"""SDK 同步：hello 无参、历史上游 source、on_bar 原样透传（走假服务端）。"""

from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path

import pytest

from powerquant import (
    ChannelRequiredError,
    CommandError,
    GateDenied,
    PlaceOrderError,
    PlaceOrderInconsistentError,
    PQError,
    Strategy,
    SyncInconsistentError,
    UnsupportedFeature,
)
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

    monkeypatch.setattr(PQClient, "_resync_session", fast_resync)


def mk_strategy(cls: type[Strategy]) -> Strategy:
    return cls()


async def test_hello_sends_no_params(monkeypatch) -> None:
    """hello 不带 md_source / 身份字段；行情订阅 channel 显式声明。"""

    class DefaultStrategy(Strategy):
        session = "sdk-sync-default"
        channel = "md:ctp:default"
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
        await wait_until(lambda: bool(server.subscribe_records))
        rec = server.subscribe_records[-1]
        assert rec.session == "sdk-sync-default"
        assert rec.channel == "md:ctp:default"
        await s.stop()


async def test_strategy_market_topic_requires_explicit_channel(monkeypatch) -> None:
    """缺 channel 的策略行情订阅本地拒（ChannelRequiredError），不发 subscribe。"""

    class NoChannel(Strategy):
        session = "sdk-sync-chan"
        topics = ["fut.bar:rb2701.SHFE:M1"]

    no_rest(monkeypatch)
    async with MockPQServer() as server:
        s = mk_strategy(NoChannel)
        with pytest.raises(ChannelRequiredError):
            await s.run(server.ws_url, rest_base="http://127.0.0.1:1", token=DEFAULT_TEST_TOKEN)
        assert server.subscribe_records == []


async def test_legacy_kline_quote_removed_get_bars_and_snapshots_explicit() -> None:
    """W-5：kline()/quote() 已删；历史/快照改走显式 channel 的 get_bars/get_snapshots。"""
    assert not hasattr(PQClient, "kline")
    assert not hasattr(PQClient, "quote")
    client = PQClient(ClientConfig(ws_url="ws://127.0.0.1:1/ws"))
    seen: list[tuple[str, dict]] = []

    async def fake_rest_cmd(cmd: str, params: dict):
        seen.append((cmd, dict(params)))
        return {"bars": []}

    client._rest_cmd = fake_rest_cmd  # type: ignore[method-assign]
    with pytest.raises(ChannelRequiredError):
        await client.get_bars("au2612.SHFE")
    with pytest.raises(ChannelRequiredError):
        await client.get_snapshots(["au2612.SHFE"])
    assert seen == []
    await client.get_bars(
        "au2612.SHFE", "M5", channel="md:pq:default", limit=50,
        begin_date=1000, end_date=2000,
    )
    assert seen[-1] == (
        "get_bars",
        {
            "symbol": "au2612.SHFE", "period": "M5", "channel": "md:pq:default",
            "limit": 50, "begin_date": 1000, "end_date": 2000,
        },
    )
    with pytest.raises(TypeError):
        await client.get_bars("au2612.SHFE", channel="md:pq:default", source="auto")
    with pytest.raises(ValueError, match="limit"):
        await client.get_bars("au2612.SHFE", channel="md:pq:default", limit=0)
    with pytest.raises(ValueError, match="begin_date"):
        await client.get_bars(
            "au2612.SHFE", channel="md:pq:default", begin_date=2000, end_date=1000
        )
    await client.get_snapshots(["au2612.SHFE"], channel="md:pq:default")
    assert seen[-1] == (
        "get_snapshots",
        {"symbols": ["au2612.SHFE"], "channel": "md:pq:default"},
    )
    with pytest.raises(TypeError):
        await client.get_snapshots(["au2612.SHFE"], channel="md:pq:default", source="auto")
    await client.close()


async def test_on_bar_passes_frames_through_untouched(monkeypatch) -> None:
    """final（无 forming 键）与 forming 帧都原样到 on_bar，extra.src 不被改写。"""

    class BarStrategy(Strategy):
        session = "sdk-sync-bar"
        channel = "md:ctp:default"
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


def test_s4_new_methods_python_ts_sync() -> None:
    """双包同步：S4 七方法 Python 签名 ↔ TS 驼峰名（漂移即红）。"""
    ts = (Path(__file__).resolve().parents[2] / "ts" / "src" / "client.ts").read_text(
        encoding="utf-8"
    )
    expected = {
        ("ensure_md_subscribed", "ensureMdSubscribed"):
            ("symbols", "channel", "source"),
        ("get_bars", "getBars"):
            ("symbol", "period", "channel", "limit", "begin_date", "end_date"),
        ("get_snapshots", "getSnapshots"):
            ("symbols", "channel"),
        ("get_instruments", "getInstruments"):
            ("channel", "market", "kind", "q", "limit", "offset"),
        ("get_f10", "getF10"): ("symbol", "channel", "section"),
        ("get_finance", "getFinance"): ("symbol", "channel"),
        ("get_xdxr", "getXdxr"): ("symbol", "channel"),
        ("get_channel_caps", "getChannelCaps"): ("channel",),
    }
    for (py_name, ts_name), fields in expected.items():
        params = tuple(
            p for p in inspect.signature(getattr(PQClient, py_name)).parameters
            if p != "self"
        )
        assert params == fields, f"{py_name} 签名漂移: {params}"
        assert re.search(rf"\basync {ts_name}\(", ts), f"TS 缺方法 {ts_name}"


def test_channel_required_python_ts_sync() -> None:
    """双包同步：ChannelRequiredError 与显式 channel 口径，默认 channel 已删（漂移即红）。"""
    root = Path(__file__).resolve().parents[2]
    py_client = (root / "python" / "src" / "powerquant" / "client.py").read_text(encoding="utf-8")
    ts_client = (root / "ts" / "src" / "client.ts").read_text(encoding="utf-8")
    ts_errors = (root / "ts" / "src" / "errors.ts").read_text(encoding="utf-8")
    ts_index = (root / "ts" / "src" / "index.ts").read_text(encoding="utf-8")
    assert issubclass(ChannelRequiredError, PQError)
    assert not issubclass(ChannelRequiredError, ValueError)
    assert not issubclass(ChannelRequiredError, CommandError)
    assert "default_channel" not in ClientConfig.__dataclass_fields__
    assert "def _require_channel(" in py_client
    assert "def _resolve_channel(" not in py_client
    assert "ChannelRequiredError extends PQError" in ts_errors
    assert "ChannelRequiredError" in ts_index
    assert "defaultChannel" not in ts_client
    assert "private _requireChannel(" in ts_client
    assert "private _resolveChannel(" not in ts_client
    m = re.search(r"CHANNEL_REQUIRED_MSG = '([^']+)'", ts_client)
    assert m and str(ChannelRequiredError()) == m.group(1)


def test_retry_context_and_order_surface_python_ts_sync() -> None:
    """W-6 双包同步：单一 place/retry 上下文、无糖衣/手传票/close/flatten/Strategy 转发。"""
    from powerquant import RetryContext
    root = Path(__file__).resolve().parents[2]
    py_client = (root / "python" / "src" / "powerquant" / "client.py").read_text(encoding="utf-8")
    py_strategy = (root / "python" / "src" / "powerquant" / "strategy.py").read_text(encoding="utf-8")
    ts_client = (root / "ts" / "src" / "client.ts").read_text(encoding="utf-8")
    ts_strategy = (root / "ts" / "src" / "strategy.ts").read_text(encoding="utf-8")
    ts_errors = (root / "ts" / "src" / "errors.ts").read_text(encoding="utf-8")
    for name in ("futures_order", "stock_order", "close_position", "flatten_all"):
        assert not hasattr(PQClient, name)
        assert f"def {name}(" not in py_client
    for name in ("futuresOrder", "stockOrder", "closePosition", "flattenAll"):
        assert f"async {name}(" not in ts_client
    assert "async place_order(" not in py_strategy
    assert "async retry(" not in py_strategy
    assert "placeOrder(" not in ts_strategy and "retryPlaceOrder(" not in ts_strategy
    # 单一 place：无手传票；无默认 open 本地补齐
    assert "sync_ticket: str | dict" not in py_client
    assert '"sync_ticket": ticket' in py_client
    assert 'offset="open"' not in py_client
    assert 'p.offset ?? "open"' not in ts_client
    assert "syncTicket?" not in ts_client
    # 单一 retry：仅 RetryContext；UnknownOutcome 携带同一上下文
    assert set(RetryContext.__dataclass_fields__) == {
        "account", "client_order_id", "inst", "direction", "offset",
        "order_type", "price", "volume",
    }
    assert "export interface RetryContext" in ts_client
    assert "readonly context: import(\"./client.js\").RetryContext | null;" in ts_errors
    assert "readonly queryCmd = \"get_order_by_client_id\";" in ts_errors
    assert "self.context = context" in (root / "python" / "src" / "powerquant" / "errors.py").read_text(encoding="utf-8")
    assert "self.query_cmd = \"get_order_by_client_id\"" in (root / "python" / "src" / "powerquant" / "errors.py").read_text(encoding="utf-8")


def test_error_hierarchy_and_root_exports_python_ts_sync() -> None:
    """双包同步：捕获基类/错误 payload 字段口径与根导出收敛（漂移即红）。"""
    root = Path(__file__).resolve().parents[2]
    ts_errors = (root / "ts" / "src" / "errors.ts").read_text(encoding="utf-8")
    ts_index = (root / "ts" / "src" / "index.ts").read_text(encoding="utf-8")
    assert issubclass(GateDenied, CommandError)
    assert issubclass(PlaceOrderInconsistentError, PlaceOrderError)
    assert not issubclass(PlaceOrderInconsistentError, SyncInconsistentError)
    assert issubclass(UnsupportedFeature, CommandError)
    assert "export class GateDeniedError extends CommandError" in ts_errors
    assert "export class PlaceOrderInconsistentError extends PlaceOrderError" in ts_errors
    assert "export class UnsupportedFeatureError extends CommandError" in ts_errors
    assert "UnsupportedFeature as" not in ts_index
    assert "UnsupportedFeatureError" in ts_index
    for snippet in (
        "BarGenerator", "TickLike", "createClientOrderIdGenerator", "buildHelloParams",
        "buildSubscribeParams", "validateFilter", "validateTopic", "validatePattern",
        "wsSubprotocols", "parseFrame", "newReqId", "b64urlNoPad", "rspErrorPayload",
        "ENVELOPE_VERSION", "ERROR_CODES", "PERIODS", "TOPIC_ASSETS", "TOPIC_KINDS",
        "FILTER_KEYS", "WS_PROTOCOL", "WS_TOKEN_PREFIX",
    ):
        assert snippet not in ts_index, f"ts index 仍导出低层面: {snippet}"
    # Python 侧低层面只在内部模块；根面保留公开事件/回执/配置/错误判别
    import powerquant
    for snippet in (
        "BarGenerator", "ClientOrderIdGenerator", "build_hello_params",
        "build_subscribe_params", "validate_filter", "validate_topic",
        "validate_pattern", "ws_subprotocols", "parse_frame",
    ):
        assert snippet not in powerquant.__all__ and not hasattr(powerquant, snippet)
    assert {"Req", "Rsp", "Event", "PlaceReceipt", "ClientConfig", "PQClient", "Strategy"} <= set(
        powerquant.__all__
    )

def test_r10_permission_policy_and_login_gate_python_ts_sync() -> None:
    """R10 双包同步：get_md_permission_policy、subscription_limit、GateDenied.reason、1008 停重连。"""
    import powerquant
    from powerquant.errors import SubscriptionLimitError
    root = Path(__file__).resolve().parents[2]
    py_client = (root / "python" / "src" / "powerquant" / "client.py").read_text(encoding="utf-8")
    py_errors = (root / "python" / "src" / "powerquant" / "errors.py").read_text(encoding="utf-8")
    py_proto = (root / "python" / "src" / "powerquant" / "protocol.py").read_text(encoding="utf-8")
    py_models = (root / "python" / "src" / "powerquant" / "models.py").read_text(encoding="utf-8")
    ts_client = (root / "ts" / "src" / "client.ts").read_text(encoding="utf-8")
    ts_errors = (root / "ts" / "src" / "errors.ts").read_text(encoding="utf-8")
    ts_proto = (root / "ts" / "src" / "protocol.ts").read_text(encoding="utf-8")
    ts_models = (root / "ts" / "src" / "models.ts").read_text(encoding="utf-8")
    ts_index = (root / "ts" / "src" / "index.ts").read_text(encoding="utf-8")

    # 方法名与参数面：Python 空参 ↔ TS 空参
    assert list(inspect.signature(PQClient.get_md_permission_policy).parameters) == ["self"]
    assert re.search(r"async getMdPermissionPolicy\(\): Promise<MdPermissionPolicyView>", ts_client)
    assert '"get_md_permission_policy"' in py_client and '"get_md_permission_policy"' in ts_client
    assert callable(getattr(powerquant, "SubscriptionLimitError", None))
    assert issubclass(SubscriptionLimitError, CommandError)

    # 新增错误码与错误映射双端一致
    assert "subscription_limit" in ERROR_CODES_PY()
    assert '"subscription_limit"' in ts_proto
    assert "class SubscriptionLimitError(CommandError)" in py_errors
    assert "export class SubscriptionLimitError extends CommandError" in ts_errors
    assert 'code == "subscription_limit"' in py_client
    assert 'code === "subscription_limit"' in ts_client
    assert "SubscriptionLimitError" in ts_index

    # GateDenied.reason / GateDeniedError.reason 双端保留 details.reason
    assert "self.reason" in py_errors and "readonly reason: string | null" in ts_errors
    assert "self.reason: str | None" in py_errors and 'details.get("reason")' in py_errors
    assert "this.reason = details && typeof details.reason" in ts_errors

    # WS 1008 停自动重连 + 握手 REST 探活 + 被拒 subscribe 不自动重放
    assert "code == 1008" in py_client and "code === 1008" in ts_client
    assert "/api/v1/status" in py_client and "/api/v1/status" in ts_client
    assert "def _rest_probe_gate" in py_client and "private async _probeGate" in ts_client
    assert "subscription_limit" in py_client and "subscription_limit" in ts_client

    # 13 键校验双端一致（缺键/错型抛 ProtocolError）
    for key in (
        "policy", "pending", "policy_version", "qps_per_sec", "day",
        "day_used", "day_limit", "subscription_symbol_limit", "used_symbols",
        "last_fetch_ms", "last_fetch_ok", "last_reject_reason",
    ):
        assert f'"{key}"' in py_models and key not in ("",)
    assert "validate_md_permission_policy" in py_models
    assert "parseMdPermissionPolicyView" in ts_models and "parseMdPermissionPolicyView" in ts_client
    assert "MD_PERMISSION_POLICY_KEYS" in ts_models and "MD_PERMISSION_SUMMARY_KEYS" in ts_models


def ERROR_CODES_PY() -> tuple[str, ...]:
    from powerquant.protocol import ERROR_CODES
    return ERROR_CODES

