"""R13 SDK-W4 行为缺口回归：手动订阅拒绝后重放、握手 403/探活优先级、历史兼容与 0.5.0 四格。"""

from __future__ import annotations

import asyncio

import pytest
import websockets.exceptions

from powerquant import (
    ClientConfig,
    CommandError,
    GateDenied,
    PQClient,
    ProtocolError,
    SubscriptionLimitError,
    UnsupportedFeature,
)
from mock_server import DEFAULT_TEST_TOKEN, MockPQServer
from test_client_mock import cmd_requests, mk_client, wait_until


# ------------------------------------------------------------ 手动订阅拒绝后重放


async def test_r13_manual_subscribe_rejected_keeps_confirmed_set_and_replays_only_x() -> None:
    """手动订阅 Y 被拒：保留原已确认 X 与一致态，断线重连只发 X，Y 累计发送 1 次。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"])
        assert client.consistent is True
        server.subscribe_error = {
            "code": "subscription_limit",
            "message": "[subscription_limit] 订阅品种数超上限",
            "details": {
                "scope": "market_data", "policy_version": 3, "limit_type": "subscription",
                "limit": 50, "used_symbols": 50, "requested_new_symbols": 1,
            },
        }
        with pytest.raises(SubscriptionLimitError) as e:
            await client.subscribe(["trade:*"])
        assert e.value.cmd == "subscribe"
        assert client.topics == ["order:*"]
        assert client.filter is None
        assert client._subscription_channel is None
        assert client.consistent is True

        # 被拒后断线重连：只重发已确认 X
        server.subscribe_error = None
        await server.drop_connection()
        await wait_until(lambda: len(server.subscribe_records) >= 3, timeout=4)
        sent = [r.topics for r in server.subscribe_records]
        assert sent == [["order:*"], ["trade:*"], ["order:*"]]
        assert sent.count(["trade:*"]) == 1
        await wait_until(lambda: client.connected, timeout=4)
        await client.close()


# ------------------------------------------------------------ 1008 / 握手优先级


async def test_r13_handshake_403_probe_timeout_stops_reconnect() -> None:
    """已知握手 403 优先于探活超时：不得落回网络重试循环。"""
    async with MockPQServer() as server:
        server.reject_next_ws = True
        server.reject_ws_status = 403
        server.hang_get_paths.add("/api/v1/status")
        client = mk_client(server, request_timeout=0.25)
        with pytest.raises(GateDenied) as e:
            await client.connect([], resync_on_start=False)
        assert e.value.code == "forbidden"
        assert e.value.reason is None
        assert "HTTP 403" in e.value.message
        assert client._running is False
        await asyncio.sleep(0.8)
        assert len(server.ws_handshakes) == 1
        await client.close()


async def test_r13_unreadable_handshake_probe_401_stops_reconnect() -> None:
    """不可读握手（InvalidHandshake）由 REST 探活补成 401 need_login，不重连。"""
    from unittest.mock import patch

    async with MockPQServer() as server:
        server.rest_status["/api/v1/status"] = 401
        server.rest_deny["/api/v1/status"] = {
            "message": "[need_login] 请先登录 PowerQuant",
            "details": {"reason": "need_login"},
            "suggestion": "请先扫码登录 PowerQuant 账号",
        }
        client = mk_client(server)
        with patch(
            "powerquant.client.websockets.connect",
            side_effect=websockets.exceptions.InvalidHandshake("bad handshake"),
        ):
            with pytest.raises(GateDenied) as e:
                await client.connect([], resync_on_start=False)
        assert e.value.code == "unauthorized"
        assert e.value.reason == "need_login"
        assert e.value.suggestion == "请先扫码登录 PowerQuant 账号"
        assert client._running is False
        await asyncio.sleep(0.8)
        assert len(server.ws_handshakes) == 0
        probe = [r for r in server.rest_requests if r["path"] == "/api/v1/status"]
        assert len(probe) == 1
        await client.close()


async def test_r13_plain_network_failure_backoff_reconnects() -> None:
    """普通断网/非闸握手失败仍按退避重试（与已知 401/403 区分）。"""
    async with MockPQServer() as server:
        server.reject_next_ws = True
        server.reject_ws_status = 503
        server.rest_status["/api/v1/status"] = 503
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        assert client.connected is True
        assert len(server.ws_handshakes) >= 2
        await client.close()


async def test_r13_connect_empty_topics_hello_only_parity() -> None:
    """空 topics 不建流：只 hello，不发送空 subscribe，会话可用且一致（与 TS 对齐）。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([])
        assert server.hello_seen == [{}]
        assert server.subscribe_records == []
        assert client.consistent is True
        assert [f for f in server.received_frames if f.get("cmd") == "subscribe"] == []
        await client.close()


# ------------------------------------------------------------ 历史与兼容


async def test_r13_get_bars_long_channel_object_remote_error_and_unknown_meta() -> None:
    """长 id 通道 + remote_error 对象含嵌套 details + 未知新增 meta 透传 + 同桶 final。"""
    final_bar = {
        "ts": 1765500000000, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5,
        "volume": 100, "amount": 150.0, "open_interest": None,
        "channel": "md:stock-local1:default",
    }
    remote_error = {
        "code": "timeout",
        "message": "上游超时",
        "details": {"nested": {"kind": "x", "ids": [1, 2]}},
    }
    meta = {
        "source": "server",
        "actual_begin_ts": 1765500000000,
        "actual_end_ts": 1765500000000,
        "gaps": [],
        "remote": None,
        "loading": False,
        "partial": True,
        "remote_error": remote_error,
        "note": "回源失败：缺口如实保留",
        "schema_v9_unknown": {"flag": True, "rows": [{"k": 1}]},
    }
    async with MockPQServer() as server:
        client = mk_client(server)
        server.rest_cmd_script["get_bars"] = [{
            "ok": True,
            "data": {
                "symbol": "600519.SH", "period": "D1",
                "actual_begin_ts": 1765500000000, "actual_end_ts": 1765500000000,
                "ts_convention": "end", "bars": [final_bar], "meta": meta,
            },
        }]
        data = await client.get_bars("600519.SH", "D1", channel="md:stock-local1:default")
        params = cmd_requests(server, "get_bars")[-1]["body"]["params"]
        assert params == {
            "symbol": "600519.SH", "period": "D1", "channel": "md:stock-local1:default",
        }
        assert "include_forming" not in params
        assert data["bars"] == [final_bar]
        assert "forming" not in data["meta"]
        assert all(b.get("ts") == 1765500000000 for b in data["bars"])
        assert data["meta"]["remote_error"] == remote_error
        assert data["meta"]["remote_error"]["details"]["nested"]["ids"] == [1, 2]
        assert data["meta"]["schema_v9_unknown"] == {"flag": True, "rows": [{"k": 1}]}
        assert data["meta"]["partial"] is True and data["meta"]["loading"] is False
        await client.close()


async def test_r13_get_bars_no_data_loading_upstream_error_branches() -> None:
    """no_data / loading / upstream_error 三支按原对象透出（长 id 通道）。"""
    ch = "md:stock-local1:default"
    async with MockPQServer() as server:
        client = mk_client(server)
        server.rest_cmd_script["get_bars"] = [{
            "ok": False,
            "error": {
                "code": "empty",
                "message": "区间内无 bar（上游无行情数据，合法零行列表）",
                "details": {
                    "symbol": "600519.SH", "period": "D1", "begin_date": None,
                    "end_date": None, "limit": None, "channel": ch, "op": "get_bars",
                    "reason": "no_data",
                },
            },
        }]
        with pytest.raises(CommandError) as nodata:
            await client.get_bars("600519.SH", "D1", channel=ch)
        assert nodata.value.code == "empty"
        assert nodata.value.details["reason"] == "no_data"
        assert nodata.value.details["channel"] == ch

        loading_details = {
            "symbol": "600519.SH", "period": "D1", "begin_date": None, "end_date": None,
            "limit": None, "channel": ch, "op": "get_bars", "reason": "loading",
            "loading": True, "partial": True, "note": "后台拉取中",
        }
        server.rest_cmd_script["get_bars"] = [{
            "ok": False,
            "error": {
                "code": "timeout",
                "message": f"历史数据加载中（通道 {ch} 后台拉取在途），请稍后重试",
                "details": loading_details,
            },
        }]
        with pytest.raises(CommandError) as loading:
            await client.get_bars("600519.SH", "D1", channel=ch)
        assert loading.value.code == "timeout"
        assert loading.value.details == loading_details
        assert loading.value.details["reason"] == "loading"

        upstream_details = {
            "symbol": "600519.SH", "period": "D1", "begin_date": None, "end_date": None,
            "limit": None, "channel": ch, "op": "get_bars", "reason": "upstream_error",
            "upstream_code": "unreachable", "upstream_error": "连接断开，对端重置",
            "note": "回源失败：缺口如实保留",
            "upstream_details": {"nested": {"detail_code": "eof", "level": 2}},
        }
        server.rest_cmd_script["get_bars"] = [{
            "ok": False,
            "error": {
                "code": "unreachable",
                "message": f"历史回源失败（通道 {ch}）：连接断开，对端重置",
                "details": upstream_details,
            },
        }]
        with pytest.raises(CommandError) as upstream:
            await client.get_bars("600519.SH", "D1", channel=ch)
        assert upstream.value.code == "unreachable"
        assert upstream.value.details == upstream_details
        assert upstream.value.details["upstream_details"]["nested"]["detail_code"] == "eof"
        await client.close()


async def test_r13_old_desktop_compat_matrix() -> None:
    """新 SDK → 旧桌面（模拟）：缺新 meta / 缺策略命令 / 未知码兜底 / 信封 v 拒绝 / 空授权。

    已发布 0.5.0 旧 SDK → 新桌面一格本机无法实跑旧包，**未确认**。
    """
    async with MockPQServer() as server:
        client = mk_client(server)
        old_meta = {
            "source": "memory", "actual_begin_ts": 1765500000000,
            "actual_end_ts": 1765500000000, "gaps": [], "remote": None,
        }
        server.rest_cmd_script["get_bars"] = [{
            "ok": True,
            "data": {
                "symbol": "600519.SH", "period": "D1",
                "actual_begin_ts": 1765500000000, "actual_end_ts": 1765500000000,
                "ts_convention": "end",
                "bars": [{"ts": 1765500000000, "close": 1.5}], "meta": old_meta,
            },
        }]
        old = await client.get_bars("600519.SH", "D1", channel="md:stock1:default")
        assert old["meta"] == old_meta
        assert set(old["meta"]) == {"source", "actual_begin_ts", "actual_end_ts", "gaps", "remote"}
        for absent in ("loading", "partial", "remote_error", "note", "forming"):
            assert absent not in old["meta"]

        server.old_server = True
        before = len(cmd_requests(server, "get_md_permission_policy"))
        with pytest.raises(CommandError) as missing:
            await client.get_md_permission_policy()
        assert missing.value.code == "malformed"
        assert "未知命令" in missing.value.message
        assert not isinstance(missing.value, UnsupportedFeature)
        await asyncio.sleep(0.15)
        assert len(cmd_requests(server, "get_md_permission_policy")) == before + 1
        server.old_server = False

        server.rest_cmd_script["get_bars"] = [{
            "ok": False,
            "error": {"code": "future_gate_v9", "message": "未来错误码", "details": {"x": 1}},
        }]
        with pytest.raises(CommandError) as unknown_code:
            await client.get_bars("600519.SH", "D1", channel="md:stock1:default")
        assert type(unknown_code.value) is CommandError
        assert unknown_code.value.code == "future_gate_v9"
        assert unknown_code.value.details == {"x": 1}

        server.rsp_mutator = lambda rsp, method, path, body: {**rsp, "v": 2}
        before_v = len(cmd_requests(server, "get_md_permission_policy"))
        with pytest.raises(CommandError) as badv:
            await client.get_md_permission_policy()
        assert badv.value.code == "malformed"
        assert "v 非 1" in badv.value.message
        await asyncio.sleep(0.15)
        assert len(cmd_requests(server, "get_md_permission_policy")) == before_v + 1
        server.rsp_mutator = None

        empty_auth = {
            "count": 0, "channels": [], "accounts": [],
            "permissions": {
                "permission": "readonly", "local_session": True,
                "visible_scopes": [], "accounts_visible": True,
            },
        }
        server.rest_get_script["/api/v1/discover"] = [{"ok": True, "data": empty_auth}]
        disc = await client.discover()
        assert disc["accounts"] == []
        assert disc["channels"] == []
        assert disc.permissions == empty_auth["permissions"]
        await client.close()


def test_r13_init_logdoc_keeps_inheritance() -> None:
    """GateDenied / SubscriptionLimitError 仍为 CommandError 子类（except 顺序前提）。"""
    assert issubclass(GateDenied, CommandError)
    assert issubclass(SubscriptionLimitError, CommandError)
    assert issubclass(UnsupportedFeature, CommandError)
    assert issubclass(ProtocolError, CommandError)
    # 防止未用 ClientConfig / DEFAULT_TEST_TOKEN 导入被 lint 误报
    assert ClientConfig(ws_url="ws://x").ws_url == "ws://x"
    assert DEFAULT_TEST_TOKEN


# ------------------------------------------------------------ R13 PY1: B6 顺序 / 控制 / 握手冲突 / 拒绝补证

import contextlib
import json
from collections import deque
from unittest.mock import AsyncMock, MagicMock

import httpx


def _ctrl_frame(code: str, channel: str = "ctp", *, seq: int = 0, replay: bool = True,
                data_channel: str | None = None) -> dict:
    return {
        "v": 1,
        "type": "event",
        "topic": f"hq.channel:{channel}",
        "ts": 1,
        "seq": seq,
        "replay": replay,
        "data": {
            "code": code,
            "channel": channel if data_channel is None else data_channel,
            "status": "disconnected" if code == "channel_stopped" else "connected",
            "error": None,
        },
    }


class _BurstWS:
    """纯内存 WS：预排帧就绪时 ``__anext__`` 同步返回（不在帧间让出事件循环）。"""

    def __init__(self) -> None:
        self.inbox: deque[str] = deque()
        self._wakeup: asyncio.Future[None] | None = None
        self.sent: list[dict] = []
        self.script = None

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if not self.inbox:
            fut = asyncio.get_running_loop().create_future()
            self._wakeup = fut
            try:
                await fut
            finally:
                self._wakeup = None
        return self.inbox.popleft()

    async def send(self, raw: str) -> None:
        req = json.loads(raw)
        self.sent.append(req)
        frames = self.script(req) if self.script else []
        if frames:
            self.inbox.extend(json.dumps(f) for f in frames)
            if self._wakeup is not None and not self._wakeup.done():
                self._wakeup.set_result(None)

    async def close(self) -> None:
        return None


async def test_ack_before_replay_and_live(monkeypatch) -> None:
    """ack future 完成（set_result）之时补发状态已同步建好；随后 replay/live 保序且不误判 replay-short。"""
    client = PQClient(ClientConfig(
        ws_url="ws://127.0.0.1:9/ws", token="synthetic", session="b6-ack", request_timeout=1.0,
    ))
    await client._http.aclose()
    rest_paths: list[str] = []

    def _rest(request: httpx.Request) -> httpx.Response:
        rest_paths.append(request.url.path)
        return httpx.Response(200, json={"ok": True, "data": {}})

    client._http = httpx.AsyncClient(
        transport=httpx.MockTransport(_rest), base_url="http://mock.invalid",
    )
    ws = _BurstWS()

    def _script(req: dict) -> list[dict]:
        if req.get("cmd") != "subscribe":
            return []
        return [
            {
                "v": 1, "type": "rsp", "req_id": req["req_id"], "cmd": "subscribe", "ok": True,
                "data": {"topics": req["params"]["topics"],
                         "gap": {"advice": "replay", "replayed": 2, "expected": 13, "missing": 2}},
            },
            # ack 与补发之间夹心跳控制帧：不计入补发数、不进回调
            {"v": 1, "type": "rsp", "req_id": "-", "cmd": "ping", "data": {"hb": True}},
            {"v": 1, "type": "event", "topic": "order:x", "ts": 2, "seq": 11, "replay": True, "data": {}},
            {"v": 1, "type": "event", "topic": "order:x", "ts": 3, "seq": 12, "replay": True, "data": {}},
            {"v": 1, "type": "event", "topic": "order:x", "ts": 4, "seq": 13, "data": {}},
        ]

    ws.script = _script
    client._ws = ws  # type: ignore[assignment]
    client._needs_resync = False
    client._last_rx = asyncio.get_running_loop().time()

    loop = asyncio.get_running_loop()
    real_create_future = loop.create_future
    watch = False
    ack_snapshots: list[tuple[int, bool]] = []

    class _ObservedFuture(asyncio.Future):
        def set_result(self, value):
            if getattr(value, "cmd", None) == "subscribe" and value.req_id != "-":
                ack_snapshots.append((client._replay_remaining, client.consistent))
            return super().set_result(value)

    monkeypatch.setattr(
        loop, "create_future",
        lambda: _ObservedFuture(loop=loop) if watch else real_create_future(),
    )

    seen: list[tuple[int, bool, int]] = []
    resyncs: list = []
    done = asyncio.Event()

    async def on_ev(ev) -> None:
        seen.append((ev.seq, ev.replay, client._replay_remaining))
        if len(seen) == 3:
            done.set()

    client.add_event_handler(on_ev)
    client.add_resync_handler(lambda s: resyncs.append(s) or asyncio.sleep(0))
    pump = asyncio.create_task(client._pump(ws))  # type: ignore[arg-type]
    try:
        watch = True
        await client.subscribe(["order:*"])
        await asyncio.wait_for(done.wait(), timeout=1.0)
        watch = False
        assert ack_snapshots and ack_snapshots[0] == (2, False), ack_snapshots
        assert [(s, r) for s, r, _ in seen] == [(11, True), (12, True), (13, False)], seen
        assert resyncs == [] and rest_paths == []
        assert client.consistent is True and client._replay_remaining == 0
    finally:
        watch = False
        pump.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await pump
        await client.close()


async def test_control_before_market_filter() -> None:
    """合法直投控制帧须匹配本 socket 已确认源；裸/短/长/旧别名正控，异label/无源/拒换源/坏形状负控。"""
    from powerquant.protocol import channel_source_key

    # 桌面 source_key 口径纯函数自检（裸/短/长/旧别名同源，label 保留）
    assert channel_source_key("ctp") == channel_source_key("md:ctp:default") == "md:ctp:default"
    assert channel_source_key("stock4") == channel_source_key("md:stock4:default") == "md:qmt:default"
    assert channel_source_key("stock1:x") == "md:stock-local1:x"
    assert channel_source_key("pq-official") == channel_source_key("md:pq:default") == "md:pq:default"
    assert channel_source_key("ctp:other") != channel_source_key("md:ctp:default")
    # 专名原样（无别名归一）；桌面归一顺序对齐 instance_key_str/canonical_channel_ref
    assert channel_source_key("constructor") == "constructor"
    assert channel_source_key("md:md:ctp:default") == "md:ctp:default"
    assert channel_source_key("md: ctp:default") == "md:ctp:default"

    async with MockPQServer() as server:
        no_src = mk_client(server)
        no_src_events: list[int] = []
        no_src.add_event_handler(lambda ev: no_src_events.append(ev.seq) or asyncio.sleep(0))
        await no_src.connect(["order:*"], resync_on_start=False)
        no_src_srv = server._conn

        client = mk_client(server)
        main_events: list[int] = []
        client.add_event_handler(lambda ev: main_events.append(ev.seq) or asyncio.sleep(0))
        stock_events: list[int] = []

        async def on_stock(ev) -> None:
            stock_events.append(ev.seq)

        def tick(topic: str, seq: int) -> str:
            return json.dumps({"v": 1, "type": "event", "topic": topic, "ts": 1, "seq": seq, "data": {}})

        try:
            # 主连接真实订阅行情确认源 md:ctp:default
            await client.connect(["fut.tick:*"], channel="md:ctp:default", resync_on_start=False)
            main_srv = server._conn
            stock = await client.watch_market(["stock.tick:*"], on_stock, channel="md:qmt:default")
            stock_srv = server._conn
            assert stock_srv is not main_srv and stock_srv is not None and main_srv is not None
            wclient = stock._client  # noqa: SLF001

            # 行情子连接：裸 stock4 / 短 md:stock4:default / 长 md:qmt:default 别名正控
            await stock_srv.send(json.dumps(_ctrl_frame("channel_stopped", "stock4")))
            await stock_srv.send(tick("stock.tick:600519", 11))
            await wait_until(lambda: stock_events == [11])
            assert wclient.silent is True and stock.last_seq == 11 and stock.gap_count == 0

            await stock_srv.send(json.dumps(_ctrl_frame("channel_resumed", "md:stock4:default", data_channel="qmt")))
            await stock_srv.send(tick("stock.tick:600519", 12))
            await wait_until(lambda: stock_events == [11, 12] and not wclient.silent)
            assert stock.last_seq == 12 and stock.gap_count == 0

            # 异 label（同源 type 非确认 label）零效果，随后业务帧证明已消费
            await stock_srv.send(json.dumps(_ctrl_frame("channel_stopped", "stock4:other", data_channel="qmt:other")))
            await stock_srv.send(tick("stock.tick:600519", 13))
            await wait_until(lambda: stock_events == [11, 12, 13])
            assert wclient.silent is False and stock.last_seq == 13

            # 主连接：裸 ctp、长 md:ctp:default、旧别名 ctp-default 正控
            await main_srv.send(json.dumps(_ctrl_frame("channel_stopped", "ctp")))
            await wait_until(lambda: client.silent)
            assert client.last_seq == 0
            await main_srv.send(json.dumps(_ctrl_frame("channel_resumed", "md:ctp:default", data_channel="ctp-default")))
            await wait_until(lambda: not client.silent and client.consistent)

            # 负控：漏 seq、字符串/bool seq、数字/字符串 replay、异 data.channel、错源、未知码
            no_seq = _ctrl_frame("channel_stopped", "ctp")
            del no_seq["seq"]
            str_seq = _ctrl_frame("channel_stopped", "ctp")
            str_seq["seq"] = "0"
            num_replay = _ctrl_frame("channel_stopped", "ctp")
            num_replay["replay"] = 1
            str_replay = _ctrl_frame("channel_stopped", "ctp")
            str_replay["replay"] = "true"
            for bad in (
                no_seq, str_seq, num_replay, str_replay,
                _ctrl_frame("channel_stopped", "ctp", seq=True),
                _ctrl_frame("channel_stopped", "ctp", seq=999, replay=True),
                _ctrl_frame("channel_stopped", "ctp", seq=0, replay=False),
                _ctrl_frame("channel_stopped", "ctp", data_channel="other"),
                _ctrl_frame("channel_stopped", "ctp", data_channel="md:qmt:default"),
                _ctrl_frame("channel_stopped", "qmt"),
                _ctrl_frame("bogus_code", "ctp"),
                # 重复 md: 前缀按桌面拒（即使与确认源在 instance_key_str 下等价也不触发切换）
                _ctrl_frame("channel_stopped", "md:md:ctp:default"),
                _ctrl_frame("channel_stopped", "ctp", data_channel="md:md:ctp:default"),
                _ctrl_frame("channel_stopped", "md:md:ctp:default", data_channel="ctp"),
                # 专名 constructor 不当别名/默认源
                _ctrl_frame("channel_stopped", "constructor", data_channel="md:constructor:default"),
            ):
                await main_srv.send(json.dumps(bad))
            await main_srv.send(tick("fut.tick:rb2705.SHFE", 50))
            await wait_until(lambda: main_events == [50])
            assert client.silent is False and client.consistent is True and client.last_seq == 50

            # 拒换源：订阅 qmt 被拒后保留 ctp 确认源；qmt 控制无效、ctp 控制仍有效
            server.subscribe_error = {"code": "forbidden", "message": "switch denied"}
            with pytest.raises(CommandError):
                await client.subscribe(["stock.tick:*"], channel="md:qmt:default")
            server.subscribe_error = None
            await main_srv.send(json.dumps(_ctrl_frame("channel_stopped", "qmt")))
            await main_srv.send(tick("fut.tick:rb2705.SHFE", 51))
            await wait_until(lambda: main_events == [50, 51])
            assert client.silent is False and client.last_seq == 51

            await main_srv.send(json.dumps(_ctrl_frame("channel_stopped", "md:ctp:default")))
            await wait_until(lambda: client.silent)
            assert client.last_seq == 51 and main_events == [50, 51]
            await main_srv.send(json.dumps(_ctrl_frame("channel_resumed", "ctp")))
            await wait_until(lambda: not client.silent and client.consistent)

            # 退空清确认：独立连接退订全部后无确认源，ctp 停流不再生效（避开 mock 多连接共享 _ws_topics）
            unsub_c = mk_client(server)
            unsub_c_events: list[int] = []
            unsub_c.add_event_handler(lambda ev: unsub_c_events.append(ev.seq) or asyncio.sleep(0))
            try:
                await unsub_c.connect(["fut.tick:*"], channel="md:ctp:default", resync_on_start=False)
                unsub_srv = server._conn
                await unsub_c.unsubscribe()
                assert unsub_c._subscription_channel is None  # noqa: SLF001
                await unsub_srv.send(json.dumps(_ctrl_frame("channel_stopped", "ctp")))
                await unsub_srv.send(tick("fut.tick:rb2705.SHFE", 61))
                await wait_until(lambda: unsub_c_events == [61])
                assert unsub_c.silent is False
            finally:
                await unsub_c.close()

            # 无已确认源（仅订单主题）：ctp 停流零效果，业务帧照常
            await no_src_srv.send(json.dumps(_ctrl_frame("channel_stopped", "ctp")))
            await no_src_srv.send(json.dumps({
                "v": 1, "type": "event", "topic": "order:boot", "ts": 1, "seq": 7, "data": {},
            }))
            await wait_until(lambda: no_src_events == [7])
            assert no_src.silent is False and no_src.consistent is True

            # 无源订单订阅收到异常塞入 channel 的 ack：不生成确认源，后续同源控制仍忽略
            no_src._confirm_source({"channel": "md:ctp:default"}, None)  # noqa: SLF001
            assert no_src._confirmed_channel_key is None  # noqa: SLF001
            await no_src_srv.send(json.dumps(_ctrl_frame("channel_stopped", "ctp")))
            await no_src_srv.send(json.dumps({
                "v": 1, "type": "event", "topic": "order:ack-ch", "ts": 1, "seq": 8, "data": {},
            }))
            await wait_until(lambda: no_src_events == [7, 8])
            assert no_src.silent is False and no_src.last_seq == 8
            await stock.close()
        finally:
            await no_src.close()
            await client.close()


async def test_ack_calibration_timeout_or_1008_keeps_frame_pump() -> None:
    """ack 校准慢 REST 阻塞时帧泵不堵；超时与 1008 各先赢一次，pending 清零且迟到零状态回写。"""
    async with MockPQServer() as server:
        # A. 超时先赢：同 socket 帧泵、心跳/业务帧、新请求全部继续，迟到校准不写回
        c1 = mk_client(server, request_timeout=0.3)
        await c1.connect(["order:*"], resync_on_start=False)
        ws1 = c1._ws
        srv1 = server._conn
        entered1, release1 = asyncio.Event(), asyncio.Event()
        orig_get = c1._rest_get
        block1 = True

        async def slow_get1(path, params=None):
            if block1 and path == "/api/v1/funds":
                entered1.set()
                await release1.wait()
            return await orig_get(path, params)

        c1._rest_get = slow_get1  # type: ignore[method-assign]
        seen1: list[int] = []
        resyncs1: list = []
        c1.add_event_handler(lambda ev: seen1.append(ev.seq) or asyncio.sleep(0))
        c1.add_resync_handler(lambda s: resyncs1.append(s) or asyncio.sleep(0))
        server.next_gap = {"advice": "full_resync"}
        sub1 = asyncio.create_task(c1.subscribe(["order:*"]))
        try:
            await asyncio.wait_for(entered1.wait(), timeout=2.0)
            assert len(c1._pending) == 1  # noqa: SLF001 校准未完 pending 保留
            await srv1.send(json.dumps({
                "v": 1, "type": "event", "topic": "order:x", "ts": 1, "seq": 501, "data": {},
            }))
            await wait_until(lambda: seen1 == [501])
            pong1 = await asyncio.wait_for(c1._ws_request("ping", {}), timeout=1.0)  # noqa: SLF001
            assert pong1.get("pong") is True

            with pytest.raises(TimeoutError):
                await asyncio.wait_for(sub1, timeout=2.0)
            assert len(c1._pending) == 0 and not c1._ack_calibrations  # noqa: SLF001
            consistent_at_timeout = c1.consistent
            assert consistent_at_timeout is False
            release1.set()
            await asyncio.sleep(0.25)
            assert c1.consistent is False and resyncs1 == []  # 迟到校准零回写、零回调

            block1 = False
            assert c1._ws is ws1 and c1.connected is True  # noqa: SLF001 同一 socket
            await srv1.send(json.dumps({
                "v": 1, "type": "event", "topic": "order:x", "ts": 2, "seq": 502, "data": {},
            }))
            await wait_until(lambda: seen1 == [501, 502])
            pong1b = await asyncio.wait_for(c1._ws_request("ping", {}), timeout=1.0)  # noqa: SLF001
            assert pong1b.get("pong") is True
            await asyncio.wait_for(c1.subscribe(["order:*"]), timeout=2.0)
            assert c1._ws is ws1  # noqa: SLF001
        finally:
            release1.set()
            await c1.close()

        # B. 1008 先赢（长 request_timeout）：立即以 GateDenied 结清、停重连、迟到零回写、旧帧不进回调
        c2 = mk_client(server, request_timeout=5.0)
        await c2.connect(["order:*"], resync_on_start=False)
        srv2 = server._conn
        entered2, release2 = asyncio.Event(), asyncio.Event()
        orig_get2 = c2._rest_get
        block2 = True

        async def slow_get2(path, params=None):
            if block2 and path == "/api/v1/funds":
                entered2.set()
                await release2.wait()
            return await orig_get2(path, params)

        c2._rest_get = slow_get2  # type: ignore[method-assign]
        seen2: list[int] = []
        c2.add_event_handler(lambda ev: seen2.append(ev.seq) or asyncio.sleep(0))
        server.next_gap = {"advice": "full_resync"}
        n_hs = len(server.ws_handshakes)
        sub2 = asyncio.create_task(c2.subscribe(["order:*"]))
        try:
            await asyncio.wait_for(entered2.wait(), timeout=2.0)
            assert len(c2._pending) == 1  # noqa: SLF001
            await srv2.close(1008, "need_login")
            with pytest.raises(GateDenied) as g:
                await asyncio.wait_for(sub2, timeout=1.0)
            assert g.value.code == "unauthorized" and g.value.reason == "need_login"
            assert c2._reader is not None
            await asyncio.wait_for(c2._reader, timeout=2.0)
            assert len(c2._pending) == 0 and not c2._ack_calibrations  # noqa: SLF001
            assert c2._running is False and c2.consistent is False
            release2.set()
            await asyncio.sleep(0.2)
            await asyncio.sleep(0.6)
            assert len(server.ws_handshakes) == n_hs  # 1008 停重连
            assert seen2 == [] and c2.consistent is False
        finally:
            release2.set()
            await c2.close()


async def test_ack_loser_skips_remaining_resync_handlers() -> None:
    """第一 resync 回调阻塞期间较新校准接管或 1008：释放后后续回调零次、无旧状态写、promise 只结清一次；当前赢家两回调都到。"""
    async with MockPQServer() as server:
        # A. 新校准接管：赢家两回调都到且置 consistent=True；旧 loser 释放后不再进第二回调、不改回旧状态
        c1 = mk_client(server, request_timeout=5.0)
        await c1.connect(["order:*"], resync_on_start=False)
        block_h1 = True
        entered1, release1 = asyncio.Event(), asyncio.Event()
        h1_calls, h2_calls = 0, 0

        async def h1_a(_snap) -> None:
            nonlocal h1_calls
            h1_calls += 1
            if block_h1:
                entered1.set()
                await release1.wait()

        async def h2_a(_snap) -> None:
            nonlocal h2_calls
            h2_calls += 1

        c1.add_resync_handler(h1_a)
        c1.add_resync_handler(h2_a)
        server.next_gap = {"advice": "full_resync"}
        sub1 = asyncio.create_task(c1.subscribe(["order:*"]))
        settled1: list[object] = []
        sub1.add_done_callback(lambda t: settled1.append(t))
        try:
            await asyncio.wait_for(entered1.wait(), timeout=2.0)
            assert (h1_calls, h2_calls) == (1, 0)
            block_h1 = False
            await asyncio.wait_for(c1._resync_session(reason="takeover"), timeout=2.0)  # noqa: SLF001
            assert (h1_calls, h2_calls) == (2, 1), "当前赢家两回调都应到达"
            assert c1.consistent is True
            release1.set()
            await asyncio.wait_for(sub1, timeout=2.0)
            await asyncio.sleep(0.1)
            assert (h1_calls, h2_calls) == (2, 1), f"旧 loser 释放后不得继续后续回调: {(h1_calls, h2_calls)}"
            assert c1.consistent is True
            assert len(settled1) == 1

            # 正控：随后新的 ack 校准未被打断，两回调都到并恢复一致
            server.next_gap = {"advice": "full_resync"}
            await asyncio.wait_for(c1.subscribe(["order:*"]), timeout=2.0)
            assert (h1_calls, h2_calls) == (3, 2) and c1.consistent is True
        finally:
            block_h1 = False
            release1.set()
            await c1.close()

        # B. 1008：即使第一回调吞掉 CancelledError 并延迟返回，第二回调仍不得进入、状态不写、promise 只结清一次
        c2 = mk_client(server, request_timeout=5.0)
        await c2.connect(["order:*"], resync_on_start=False)
        entered2, release2 = asyncio.Event(), asyncio.Event()
        h1_b, h2_b = 0, 0

        async def h1_b_fn(_snap) -> None:
            nonlocal h1_b
            h1_b += 1
            entered2.set()
            try:
                await asyncio.shield(release2.wait())
            except asyncio.CancelledError:
                pass

        async def h2_b_fn(_snap) -> None:
            nonlocal h2_b
            h2_b += 1

        c2.add_resync_handler(h1_b_fn)
        c2.add_resync_handler(h2_b_fn)
        server.next_gap = {"advice": "full_resync"}
        sub2 = asyncio.create_task(c2.subscribe(["order:*"]))
        settled2: list[object] = []
        sub2.add_done_callback(lambda t: settled2.append(t))
        try:
            await asyncio.wait_for(entered2.wait(), timeout=2.0)
            await server._conn.close(1008, "need_login")
            with pytest.raises(GateDenied) as g:
                await asyncio.wait_for(sub2, timeout=2.0)
            assert g.value.code == "unauthorized"
            await asyncio.wait_for(c2._reader, timeout=2.0)
            release2.set()
            await asyncio.sleep(0.2)
            assert (h1_b, h2_b) == (1, 0), f"1008 loser 不得继续后续回调: {(h1_b, h2_b)}"
            assert c2.consistent is False and len(c2._pending) == 0  # noqa: SLF001
            assert len(settled2) == 1 and settled2[0].exception() is g.value
        finally:
            release2.set()
            await c2.close()


@pytest.mark.parametrize(
    "ws_status,probe_status,expected_code",
    [
        (401, 403, "unauthorized"),
        (403, 401, "forbidden"),
        (401, None, "unauthorized"),
        (403, None, "forbidden"),
    ],
)
async def test_handshake_status_beats_conflicting_probe(
    monkeypatch, ws_status: int, probe_status: int | None, expected_code: str,
) -> None:
    """已知握手 401/403 遇相反探活或探活异常：保留握手分类、停重连且仅握手 1 次（无 sleep 猜序）。"""
    err = websockets.exceptions.InvalidHandshake(f"HTTP {ws_status}")
    err.status_code = ws_status  # type: ignore[attr-defined]
    ws_connect = MagicMock(side_effect=err)
    monkeypatch.setattr("powerquant.client.websockets.connect", ws_connect)
    if probe_status is None:
        probe_get = AsyncMock(side_effect=httpx.ReadTimeout("probe timeout"))
    else:
        probe_get = AsyncMock(return_value=httpx.Response(
            probe_status,
            json={"error": {
                "code": "unauthorized" if probe_status == 401 else "forbidden",
                "message": "相反探活分类",
                "details": {"reason": "need_login" if probe_status == 401 else "scope_denied"},
            }},
        ))
    client = PQClient(ClientConfig(ws_url="ws://127.0.0.1:9/ws", token="synthetic"))
    monkeypatch.setattr(client._http, "get", probe_get)
    try:
        with pytest.raises(GateDenied) as e:
            await client.connect([], resync_on_start=False)
        assert e.value.code == expected_code
        assert e.value.reason is None
        assert client._running is False
        assert client._reader is not None
        await asyncio.wait_for(client._reader, timeout=1.0)
        assert ws_connect.call_count == 1
        assert probe_get.await_count == 1
    finally:
        await client.close()


async def test_r13_1008_vs_plain_disconnect_counts() -> None:
    """1008 停重连并在 reader 退出前完成；普通 1000 断线按退避重连并只重发已确认 X。"""
    async with MockPQServer() as server:
        gated = mk_client(server)
        await gated.connect(["order:*"], resync_on_start=False)
        n_hs = len(server.ws_handshakes)
        await server._conn.close(1008, "need_login")
        assert gated._reader is not None
        await asyncio.wait_for(gated._reader, timeout=3.0)
        assert gated._running is False and len(server.ws_handshakes) == n_hs
        assert isinstance(gated._subscribe_error, GateDenied)
        assert gated._subscribe_error.code == "unauthorized"
        await gated.close()

        plain = mk_client(server)
        await plain.connect(["order:*"], resync_on_start=False)
        n_hs = len(server.ws_handshakes)
        n_sub = len(server.subscribe_records)
        await server._conn.close(1000, "normal")
        await wait_until(
            lambda: len(server.subscribe_records) >= n_sub + 1 and plain.connected, timeout=4.0,
        )
        assert plain._running is True and plain._subscribe_error is None
        assert [r.topics for r in server.subscribe_records[n_sub:]] == [["order:*"]]
        await plain.close()


async def test_reject_details_and_no_replay() -> None:
    """非空 filter 切行情源 X→拒 Y→重连只发 X；WS 完整错误对象/details 变体透传；手动拒不断线不重发。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        x_filter = {"kind": ["tick"]}
        y_filter = {"kind": ["bar"]}
        try:
            await client.connect(
                ["fut.tick:rb2705.SHFE"], filter=x_filter, channel="md:ctp:default",
                resync_on_start=False,
            )
            assert client.consistent is True
            full_details = {
                "reason": "scope_denied", "scope": "md:api",
                "channel": "md:stock-local1:default", "op": "subscribe",
            }
            full_error = {
                "code": "forbidden",
                "message": "[scope_denied] 当前账号未开通行情服务（md:api）",
                "details": full_details,
                "suggestion": "当前账号未开通行情服务，请到 pq-accounts 开通后重试",
            }
            server.subscribe_error = full_error
            with pytest.raises(CommandError) as e:
                await client.subscribe(["stock.tick:*"], filter=y_filter, channel="md:stock-local1:default")
            assert type(e.value) is CommandError
            assert e.value.code == "forbidden" and e.value.cmd == "subscribe"
            assert e.value.message == full_error["message"]
            assert e.value.details == full_details and e.value.suggestion == full_error["suggestion"]
            assert client.topics == ["fut.tick:rb2705.SHFE"]
            assert client.filter == x_filter and client._subscription_channel == "md:ctp:default"
            assert client.consistent is True and client._running is True
            assert len(server.ws_handshakes) == 1

            # 手动拒绝不触发断线重连；重连只重放已确认 X（源、非空 filter、topics 全为 X）
            server.subscribe_error = None
            await server.drop_connection()
            await wait_until(lambda: len(server.subscribe_records) >= 3 and client.connected, timeout=4.0)
            assert [r.topics for r in server.subscribe_records] == [
                ["fut.tick:rb2705.SHFE"], ["stock.tick:*"], ["fut.tick:rb2705.SHFE"],
            ]
            assert [r.channel for r in server.subscribe_records] == [
                "md:ctp:default", "md:stock-local1:default", "md:ctp:default",
            ]
            assert [r.filter for r in server.subscribe_records] == [x_filter, y_filter, x_filter]
            assert sum(r.channel == "md:stock-local1:default" for r in server.subscribe_records) == 1

            # WS 拒绝缺 details：details=None、suggestion 保留
            server.subscribe_error = {
                "code": "forbidden", "message": "forbidden without details",
                "suggestion": "check scope",
            }
            with pytest.raises(CommandError) as bare:
                await client.subscribe(["order:*"])
            assert bare.value.details is None and bare.value.suggestion == "check scope"
            assert client.topics == ["fut.tick:rb2705.SHFE"] and client.consistent is True

            # WS 拒绝 details 存在但无 reason：details 原样保留
            no_reason = {"scope": "market_data", "limit_type": "subscription"}
            server.subscribe_error = {
                "code": "subscription_limit", "message": "limit without reason", "details": no_reason,
            }
            with pytest.raises(SubscriptionLimitError) as nr:
                await client.subscribe(["order:*"])
            assert nr.value.details == no_reason and nr.value.details.get("reason") is None
            assert client.topics == ["fut.tick:rb2705.SHFE"]
            assert len(server.ws_handshakes) == 2 and client._running is True
        finally:
            await client.close()


async def test_pq_gate_reject_details_variants() -> None:
    """桌面 pq 403 拒绝精确对象（fixture 同形）与 details 无 reason：先捕 GateDenied、字段原样、不重发。"""
    exact_details = {
        "reason": "scope_denied", "scope": "md:api",
        "channel": "md:pq:default", "op": "md_subscribe",
    }
    async with MockPQServer() as server:
        client = mk_client(server)
        try:
            server.rest_status["cmd:md_subscribe"] = 403
            server.rest_deny["cmd:md_subscribe"] = {
                "message": "[scope_denied] 当前账号未开通行情服务（md:api）",
                "suggestion": "当前账号未开通行情服务，请到 pq-accounts 开通后重试",
                "details": exact_details,
            }
            before = len(cmd_requests(server, "md_subscribe"))
            try:
                await client.ensure_md_subscribed(["600519.SH"], channel="md:pq:default")
            except GateDenied as e:
                assert e.code == "forbidden" and e.reason == "scope_denied"
                assert e.details == exact_details
                assert e.suggestion == "当前账号未开通行情服务，请到 pq-accounts 开通后重试"
            except CommandError as e:  # pragma: no cover
                pytest.fail(f"GateDenied 必须先于 CommandError 捕获: {e!r}")
            else:
                pytest.fail("预期 GateDenied，但 md_subscribe 成功返回")
            assert len(cmd_requests(server, "md_subscribe")) == before + 1

            server.rest_deny["cmd:md_subscribe"] = {
                "message": "403 details no reason", "details": {"scope": "md:api"},
            }
            with pytest.raises(GateDenied) as e2:
                await client.ensure_md_subscribed(["600519.SH"], channel="md:pq:default")
            assert e2.value.reason is None and e2.value.details == {"scope": "md:api"}
            assert len(cmd_requests(server, "md_subscribe")) == before + 2
        finally:
            await client.close()


async def test_r13_get_bars_legacy_string_and_final_replaces_forming() -> None:
    """同 ts forming→final 按序到达且按 ts 归并后 final 替换 forming；历史 final-only + 旧字符串 meta 透传。"""
    ch = "md:ctp:default"
    ts = 1765500060000
    forming = {
        "symbol": "rb2701.SHFE", "ts": ts, "open": 3203.0, "high": 3206.0, "low": 3201.0,
        "close": 3204.0, "volume": 3, "amount": 961200.0, "open_interest": 101, "tick_cnt": 2,
        "extra": {"forming": True, "complete": False, "src": "local"},
    }
    final = {
        **forming, "high": 3207.0, "close": 3205.5, "volume": 15, "tick_cnt": 9,
        "extra": {"complete": True, "src": "server"},
    }
    async with MockPQServer() as server:
        client = mk_client(server)
        got_bars: list[dict] = []

        async def on_bar(ev) -> None:
            got_bars.append(ev.data)

        client.add_event_handler(on_bar)
        try:
            await client.connect(["fut.bar:rb2701.SHFE:M1"], channel=ch, resync_on_start=False)
            for seq, bar in enumerate((forming, final), start=1):
                await server.push_event({
                    "v": 1, "type": "event", "topic": "fut.bar:rb2701.SHFE:M1",
                    "ts": ts, "seq": seq, "data": bar,
                })
            await wait_until(lambda: len(got_bars) == 2)
            assert got_bars == [forming, final]
            by_ts = {b["ts"]: b for b in got_bars}
            assert by_ts[ts] == final and "forming" not in by_ts[ts]["extra"]

            server.rest_cmd_script["get_bars"] = [{
                "ok": True,
                "data": {
                    "symbol": "rb2701.SHFE", "period": "M1",
                    "actual_begin_ts": ts, "actual_end_ts": ts, "ts_convention": "end",
                    "bars": [final],
                    "meta": {
                        "source": "server", "actual_begin_ts": ts, "actual_end_ts": ts,
                        "gaps": [], "remote": None, "remote_error": "legacy upstream timeout text",
                        "forming_omitted": True,
                    },
                },
            }]
            data = await client.get_bars("rb2701.SHFE", "M1", channel=ch)
            params = cmd_requests(server, "get_bars")[-1]["body"]["params"]
            assert "include_forming" not in params
            assert data["bars"] == [final] and "forming" not in data["bars"][0]["extra"]
            assert data["meta"]["remote_error"] == "legacy upstream timeout text"
        finally:
            await client.close()
