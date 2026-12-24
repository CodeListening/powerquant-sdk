"""PQClient 端到端单测（MockPQServer REST + WS；断线纪律/幂等/一致性守卫/生命周期）。"""

from __future__ import annotations

import asyncio
import logging
import re

import pytest
import websockets
import websockets.exceptions

from powerquant import (
    ClientConfig,
    ClientOrderIdGenerator,
    CommandError,
    GateDenied,
    InconsistentStateError,
    PQClient,
    PlaceOrderError,
    PlaceReceipt,
    UnknownOutcome,
)

from mock_server import (
    DEFAULT_TEST_TOKEN,
    READONLY_TEST_TOKEN,
    MockPQServer,
    ws_token_protocol,
)

# websockets 旧版（<14）legacy 客户端拒绝升级抛 InvalidStatusCode(.status_code)；
# 新版 asyncio 实现抛 InvalidStatus(.response.status_code)（二者不同类，同时兼容）。
_WS_REJECT_EXC = tuple(
    cls
    for cls in (
        getattr(websockets.exceptions, "InvalidStatus", None),
        getattr(websockets.exceptions, "InvalidStatusCode", None),
    )
    if isinstance(cls, type)
)


def _ws_reject_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def mk_client(server: MockPQServer, **kw) -> PQClient:
    base = dict(
        ws_url=server.ws_url,
        rest_base=server.rest_url,
        token=DEFAULT_TEST_TOKEN,
        session="ma-cross/i-01",
        request_timeout=2.0,
    )
    base.update(kw)
    return PQClient(ClientConfig(**base))


async def wait_until(pred, timeout: float = 3.0, step: float = 0.02) -> None:
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if pred():
            return
        await asyncio.sleep(step)
    raise AssertionError("wait_until 超时")


def cmd_requests(server: MockPQServer, cmd: str | None = None) -> list[dict]:
    rows = [
        r
        for r in server.rest_requests
        if r["method"] == "POST" and r["path"] == "/api/v1/cmd"
    ]
    if cmd is None:
        return rows
    return [r for r in rows if (r["body"] or {}).get("cmd") == cmd]


async def test_connect_hello_subscribe_and_event_routing() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        got: list = []
        client.add_event_handler(lambda ev: got.append(ev) or asyncio.sleep(0))
        await client.start(["fut.tick:au2612.SHFE"], resync_on_start=True)
        assert client.consistent
        assert client.session == "ma-cross/i-01"
        # 0.3.0：hello 不再声明身份（仅 md_source）；identity 应答不回显身份字段
        assert server.hello_seen[-1] == {}
        assert "strategy_id" not in (client.identity or {})
        assert "instance_id" not in (client.identity or {})
        assert "strategy_id" not in server.hello_seen[-1]
        assert "instance_id" not in server.hello_seen[-1]
        # WS 子协议鉴权：pq.v1 + pq-token.<base64url(token)>；URL 无 ?token=
        hs = server.ws_handshakes[-1]
        assert hs["ok"] is True
        assert hs["protocols"] == ["pq.v1", ws_token_protocol(DEFAULT_TEST_TOKEN)]
        assert hs["token"] == DEFAULT_TEST_TOKEN
        assert "token=" not in (server.ws_paths[-1] or "")
        rec = server.subscribe_records[-1]
        assert rec.session == "ma-cross/i-01"
        assert rec.topics == ["fut.tick:au2612.SHFE"]
        assert rec.filter is None
        # REST 恒带 Authorization: Bearer
        assert all(
            r["headers"].get("authorization") == f"Bearer {DEFAULT_TEST_TOKEN}"
            for r in server.rest_requests
        )
        # 启动序：hello → subscribe → REST 快照校准（accounts/positions/orders）
        paths = [r["path"] for r in server.rest_requests if r["method"] == "GET"]
        assert paths[:3] == ["/api/v1/accounts", "/api/v1/positions", "/api/v1/orders"]

        await server.push_event(
            {
                "v": 1,
                "type": "event",
                "topic": "fut.tick:au2612.SHFE",
                "ts": 1,
                "seq": 5,
                "data": {"last": 1.0},
            }
        )
        await wait_until(lambda: bool(got))
        assert got[0].seq == 5 and client.last_seq == 5
        await client.close()


async def test_place_order_rest_ok_deduped_and_risk_reject() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
            order_type="gfd",
            price=3200.0,
            volume=1,
        )
        assert receipt.state == "accepted"
        assert receipt.client_order_id and receipt.client_order_id.startswith("ma-cross_i-01/")
        assert receipt.deduped is False
        # 幂等键形状 <strategy>/<yyyymmdd>/<rand6>/<seq:04d>
        parts = receipt.client_order_id.split("/")
        assert len(parts) == 4 and re.fullmatch(r"[a-z0-9]{6}", parts[2])
        assert parts[3] == "0001"
        # 回执携带原单参数
        assert (receipt.account, receipt.inst, receipt.direction, receipt.offset) == (
            "acct1",
            "rb2705.SHFE",
            "buy",
            "open",
        )
        assert (receipt.order_type, receipt.price, receipt.volume) == ("gfd", 3200.0, 1)
        # 0.2.0 REST-first：place_order 只走 REST，不发 WS 命令；WS 只有 hello/subscribe
        ws_cmds = [f["cmd"] for f in server.received_frames]
        assert ws_cmds == ["hello", "subscribe"]
        sent = cmd_requests(server, "place_order")[-1]["body"]
        assert sent["cmd"] == "place_order" and sent["req_id"]
        assert sent["params"]["client_order_id"] == receipt.client_order_id

        # 幂等命中（服务端 deduped）
        server.place_order_script.append(
            {
                "ok": True,
                "data": {
                    "accepted": True,
                    "order_ref": "acct1/20261214/000001",
                    "client_order_id": receipt.client_order_id,
                    "state": "accepted",
                    "deduped": True,
                },
            }
        )
        receipt2 = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
            order_type="gfd",
            price=3200.0,
            volume=1,
            client_order_id=receipt.client_order_id,
        )
        assert receipt2.deduped is True
        assert receipt2.order_ref == "acct1/20261214/000001"

        # 风控拒（[gate] 文案保留）
        server.place_order_script.append(
            {
                "ok": False,
                "error": {"code": "risk_rejected", "message": "[order_volume] 手数超限"},
            }
        )
        with pytest.raises(PlaceOrderError) as exc_info:
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                order_type="gfd",
                price=3200.0,
                volume=100,
            )
        assert exc_info.value.code == "risk_rejected"
        assert exc_info.value.message == "[order_volume] 手数超限"
        assert exc_info.value.cmd == "place_order"
        assert exc_info.value.client_order_id  # 失败也带幂等键供排查
        await client.close()


async def test_place_order_trading_session_offline_maps_to_place_order_error() -> None:
    """未登录下单码位透出：trading_session_offline → PlaceOrderError（不进入分歧对账）。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        server.place_order_script.append(
            {
                "ok": False,
                "error": {
                    "code": "trading_session_offline",
                    "message": "交易会话未连接：账户 acct1 网关当前状态为 disconnected",
                },
            }
        )
        with pytest.raises(PlaceOrderError) as exc_info:
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                order_type="gfd",
                price=3200.0,
                volume=1,
                client_order_id="offline/k1",
            )
        assert exc_info.value.code == "trading_session_offline"
        assert exc_info.value.cmd == "place_order"
        assert exc_info.value.client_order_id == "offline/k1"
        await client.close()


async def test_place_order_401_403_gate_denied() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        for status, code in ((403, "forbidden"), (401, "unauthorized")):
            server.rest_status["cmd:place_order"] = status
            with pytest.raises(GateDenied) as exc_info:
                await client.place_order(
                    account="acct1",
                    inst="rb2705.SHFE",
                    direction="buy",
                    price=3200.0,
                    volume=1,
                )
            assert exc_info.value.code == code
            assert exc_info.value.message == "mock denied"
            assert isinstance(exc_info.value, CommandError)
        assert len(cmd_requests(server, "place_order")) == 2
        await client.close()


async def test_market_order_price_none_and_invalid_limit() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        with pytest.raises(ValueError):
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                order_type="gfd",
                price=None,
                volume=1,
            )
        assert cmd_requests(server, "place_order") == []
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            order_type="market",
            price=None,
            volume=1,
        )
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert sent["order_type"] == "market" and sent["price"] == 0.0
        assert receipt.order_type == "market" and receipt.price == 0.0
        await client.close()


async def test_divergent_timeout_reconciles_by_key_with_real_account() -> None:
    """分歧窗口：timeout → 按键查询对账；account 必须是真实下单账户（#7）。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        server.place_order_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "网关受理回执超时（5s）"}}
        )
        server.key_query_script.append(
            {
                "ok": True,
                "data": {
                    "account": "acct1",
                    "client_order_id": "x",
                    "order_ref": "acct1/20261214/000001",
                    "state": "submitted",
                    "source": "strategy:mock@deadbeef",
                },
            }
        )
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
            order_type="gfd",
            price=3200.0,
            volume=1,
        )
        assert receipt.reconciled is True
        assert receipt.state == "submitted"
        assert receipt.account == "acct1" and receipt.inst == "rb2705.SHFE"
        q = cmd_requests(server, "get_order_by_client_id")[-1]["body"]["params"]
        assert q["account"] == "acct1", f"对账必须用真实 account: {q}"
        assert q["client_order_id"] == receipt.client_order_id
        assert len(cmd_requests(server, "place_order")) == 1
        await client.close()


async def test_proxy_502_503_504_enter_reconcile_not_success() -> None:
    """代理层 502/503/504 属分歧窗口 → 按键对账，不当作下单成功。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        for status in (502, 503, 504):
            server.rest_status["cmd:place_order"] = status
            server.key_query_script.append(
                {
                    "ok": True,
                    "data": {
                        "account": "acct1",
                        "client_order_id": "x",
                        "order_ref": "proxy-1",
                        "state": "accepted",
                        "source": "strategy:mock@deadbeef",
                    },
                }
            )
            receipt = await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                price=3200.0,
                volume=1,
            )
            assert receipt.reconciled is True
            assert receipt.order_ref == "proxy-1"
        assert len(cmd_requests(server, "place_order")) == 3
        assert len(cmd_requests(server, "get_order_by_client_id")) == 3
        await client.close()


async def test_divergent_unknown_raises_never_resends() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        server.place_order_script.append(
            {"ok": False, "error": {"code": "unreachable", "message": "回执通道关闭"}}
        )
        server.key_query_script.append(
            {
                "ok": True,
                "data": {
                    "account": "acct1",
                    "client_order_id": "x",
                    "order_ref": "r",
                    "state": "unknown",
                    "source": "s",
                },
            }
        )
        with pytest.raises(UnknownOutcome) as exc_info:
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                price=3200.0,
                volume=1,
            )
        assert exc_info.value.client_order_id
        assert len(cmd_requests(server, "place_order")) == 1, "只发一笔，不自动补发"
        await client.close()


async def test_reconcile_empty_raises_unknown_outcome() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        server.place_order_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "超时"}}
        )
        with pytest.raises(UnknownOutcome) as exc_info:
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                price=3200.0,
                volume=1,
            )
        assert "无记录" in exc_info.value.detail
        assert len(cmd_requests(server, "place_order")) == 1
        await client.close()


async def test_local_request_timeout_enters_divergence_window() -> None:
    """#13：本地 request_timeout 到期 → 分歧窗口按键对账（不抛裸 TimeoutError）。"""
    async with MockPQServer() as server:
        client = mk_client(server, request_timeout=0.2)
        await client.start(["order:*"], resync_on_start=True)
        server.hang_cmds.add("place_order")
        server.key_query_script.append(
            {
                "ok": True,
                "data": {
                    "account": "acct1",
                    "client_order_id": "x",
                    "order_ref": "acct1/20261214/000009",
                    "state": "accepted",
                    "source": "strategy:mock@deadbeef",
                },
            }
        )
        receipt = await asyncio.wait_for(
            client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                price=3200.0,
                volume=1,
            ),
            timeout=3,
        )
        assert receipt.reconciled is True and receipt.state == "accepted"
        assert len(cmd_requests(server, "place_order")) == 1
        assert len(cmd_requests(server, "get_order_by_client_id")) == 1
        await client.close()


async def test_local_request_timeout_reconcile_empty_unknown() -> None:
    async with MockPQServer() as server:
        client = mk_client(server, request_timeout=0.2)
        await client.start(["order:*"], resync_on_start=True)
        server.hang_cmds.add("place_order")
        with pytest.raises(UnknownOutcome):
            await asyncio.wait_for(
                client.place_order(
                    account="acct1",
                    inst="rb2705.SHFE",
                    direction="buy",
                    price=3200.0,
                    volume=1,
                ),
                timeout=3,
            )
        await client.close()


async def test_close_fails_inflight_place_order_without_hanging() -> None:
    async with MockPQServer() as server:
        client = mk_client(server, request_timeout=5.0)
        await client.start(["order:*"], resync_on_start=True)
        server.hang_cmds.add("place_order")
        task = asyncio.create_task(
            client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                price=3200.0,
                volume=1,
            )
        )
        await asyncio.sleep(0.1)
        t0 = asyncio.get_event_loop().time()
        await client.close()
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(task, timeout=1.0)
        assert asyncio.get_event_loop().time() - t0 < 1.0


async def test_retry_restores_original_order_params() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
            order_type="gfd",
            price=3200.0,
            volume=2,
        )
        before = len(cmd_requests(server, "place_order"))
        retried = await client.retry_place_order(receipt)
        assert len(cmd_requests(server, "place_order")) == before + 1
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert sent == {
            "account": "acct1",
            "inst": "rb2705.SHFE",
            "direction": "buy",
            "offset": "open",
            "order_type": "gfd",
            "price": 3200.0,
            "volume": 2,
            "client_order_id": receipt.client_order_id,
        }
        assert retried.client_order_id == receipt.client_order_id
        assert retried.account == "acct1" and retried.volume == 2
        # overrides 覆盖原单
        await client.retry_place_order(receipt, price=3201.0, volume=3)
        sent2 = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert sent2["price"] == 3201.0 and sent2["volume"] == 3
        assert sent2["client_order_id"] == receipt.client_order_id
        # 纯 cid 缺参数 → 本地 ValueError，不产生非法空默认单
        n = len(cmd_requests(server, "place_order"))
        with pytest.raises(ValueError):
            await client.retry_place_order("some-cid")
        assert len(cmd_requests(server, "place_order")) == n
        await client.close()


async def test_place_receipt_additive_defaults_and_retry_market() -> None:
    r = PlaceReceipt(
        order_ref="r", client_order_id="cid", state="accepted", source="s"
    )
    assert r.account is None and r.price is None
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        market = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="sell",
            order_type="market",
            price=None,
            volume=1,
        )
        await client.retry_place_order(market)
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert sent["order_type"] == "market" and sent["price"] == 0.0
        await client.close()


async def test_cancel_order_and_rest_cmd_req_id_unique() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        res = await client.cancel_order("ord-1")
        assert res["cancelled"] == "ord-1"
        sent = cmd_requests(server, "cancel_order")[-1]["body"]
        assert sent["params"] == {"order_id": "ord-1"}

        await client.rest_cmd("get_strategies", {})
        await client.rest_cmd("get_strategies", {})
        reqs = cmd_requests(server, "get_strategies")
        ids = [r["body"]["req_id"] for r in reqs]
        assert len(ids) == 2 and ids[0] != ids[1], f"req_id 必须唯一: {ids}"
        assert all(i for i in ids)
        await client.close()


async def test_request_default_rest_and_ws_allowlist() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start([], resync_on_start=True)
        # 默认 REST
        data = await client.request("get_strategies")
        assert isinstance(data, dict)
        assert len(cmd_requests(server, "get_strategies")) == 1
        # WS 只允许 hello/subscribe/unsubscribe/ping；其余本地 CommandError 未发网络
        n_rest = len(server.rest_requests)
        n_ws = len(server.received_frames)
        for cmd in ("place_order", "cancel_order", "get_orders", "get_strategies"):
            with pytest.raises(CommandError) as exc_info:
                await client.request(cmd, {}, transport="ws")
            assert exc_info.value.code == "malformed" and exc_info.value.cmd == cmd
        assert len(server.rest_requests) == n_rest
        assert len(server.received_frames) == n_ws
        # ws ping 合法
        pong = await client.request("ping", {}, transport="ws")
        assert pong["pong"] is True
        assert server.received_frames[-1]["cmd"] == "ping"
        with pytest.raises(ValueError):
            await client.request("ping", {}, transport="bogus")
        await client.close()


async def test_subscribe_unsubscribe_internal_ws() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        n_rest = len(server.rest_requests)
        rsp = await client.subscribe(["fut.tick:rb2705.SHFE", "order:*"])
        assert rsp["topics"] == ["fut.tick:rb2705.SHFE", "order:*"]
        assert server.subscribe_records[-1].topics == [
            "fut.tick:rb2705.SHFE",
            "order:*",
        ]
        out = await client.unsubscribe()
        assert out["removed"] == ["fut.tick:rb2705.SHFE", "order:*"]
        assert server.unsubscribe_records[-1]["topics"] == [
            "fut.tick:rb2705.SHFE",
            "order:*",
        ]
        assert client.topics == []
        # subscribe/unsubscribe 不产生 REST 请求
        assert len(server.rest_requests) == n_rest
        await client.subscribe(["fut.tick:rb2705.SHFE"])
        await client.unsubscribe(["fut.tick:rb2705.SHFE"])
        assert server.unsubscribe_records[-1]["topics"] == ["fut.tick:rb2705.SHFE"]
        await client.close()


async def test_rest_get_401_403_non2xx_and_envelope_error() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        # 401/403 GateDenied（未 start 也可调 REST；close 后清理）
        server.rest_status["/api/v1/accounts"] = 401
        with pytest.raises(GateDenied) as e401:
            await client.rest_get("/api/v1/accounts")
        assert e401.value.code == "unauthorized" and e401.value.message
        server.rest_status["/api/v1/accounts"] = 403
        with pytest.raises(GateDenied) as e403:
            await client.rest_get("/api/v1/accounts")
        assert e403.value.code == "forbidden" and e403.value.message
        server.rest_status["/api/v1/accounts"] = 500
        with pytest.raises(CommandError) as e500:
            await client.rest_get("/api/v1/accounts")
        assert e500.value.code == "http_500" and e500.value.cmd == "/api/v1/accounts"
        server.rest_status.pop("/api/v1/accounts")
        server.rest_get_script["/api/v1/accounts"] = [
            {"ok": False, "error": {"code": "meta_missing", "message": "缺元数据"}}
        ]
        with pytest.raises(CommandError) as ebody:
            await client.rest_get("/api/v1/accounts")
        assert ebody.value.code == "meta_missing" and ebody.value.message == "缺元数据"
        # params 透传
        await client.rest_get("/api/v1/orders", {"account": "acct1", "status": "submitted"})
        assert server.rest_requests[-1]["params"] == {
            "account": "acct1",
            "status": "submitted",
        }
        await client.close()


async def test_get_orders_source_filter_additive() -> None:
    async with MockPQServer() as server:
        server.orders = [
            {"order_id": "o1", "account": "acct1", "status": "submitted", "source": "strategy:strat-b"},
            {"order_id": "o2", "account": "acct1", "status": "submitted", "source": "strategy:strat-c"},
            {"order_id": "o3", "account": "acct2", "status": "submitted", "source": "strategy:strat-b"},
        ]
        client = mk_client(server)
        rows = await client.get_orders("acct1", "submitted", "strategy:strat-b")
        assert [r["order_id"] for r in rows] == ["o1"]
        assert server.rest_requests[-1]["params"] == {
            "account": "acct1",
            "status": "submitted",
            "source": "strategy:strat-b",
        }
        # 缺省不传 source：既有行为不变（同账户全部状态命中行照返）
        rows_default = await client.get_orders("acct1", "submitted")
        assert [r["order_id"] for r in rows_default] == ["o1", "o2"]
        assert "source" not in server.rest_requests[-1]["params"]
        assert await client.get_orders("acct1", None, "strategy:nope") == []
        await client.close()


async def test_rest_cmd_error_classes() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        server.rest_status["cmd:get_strategies"] = 403
        with pytest.raises(GateDenied) as e403:
            await client.rest_cmd("get_strategies", {})
        assert e403.value.code == "forbidden"
        server.rest_status.pop("cmd:get_strategies")
        server.rest_cmd_script["get_strategies"] = [
            {"ok": False, "error": {"code": "rate_limited", "message": "慢点"}}
        ]
        with pytest.raises(CommandError) as ec:
            await client.rest_cmd("get_strategies", {})
        assert type(ec.value) is CommandError
        assert ec.value.code == "rate_limited" and ec.value.cmd == "get_strategies"
        server.rest_cmd_script["place_order"] = [
            {"ok": False, "error": {"code": "risk_rejected", "message": "[gate] 拒"}}
        ]
        with pytest.raises(PlaceOrderError) as ep:
            await client.rest_cmd("place_order", {"account": "acct1"})
        assert ep.value.code == "risk_rejected"
        assert isinstance(ep.value, CommandError)
        await client.close()


async def test_query_wrappers_cover_server_surface() -> None:
    async with MockPQServer() as server:
        server.accounts = [{"account": "acct1", "available": 1.0}]
        server.positions = [{"account": "acct1", "inst": "rb2705.SHFE", "volume": 1}]
        server.position_details = [{"account": "acct1", "inst": "rb2705.SHFE", "volume": 1}]
        server.orders = [
            {"order_id": "ord-1", "account": "acct1", "inst": "rb2705.SHFE", "status": "submitted"}
        ]
        server.trades = [{"trade_id": "t-1", "account": "acct1", "inst": "rb2705.SHFE"}]
        server.instruments = [{"symbol": "rb2705.SHFE", "name": "螺纹"}]
        server.strategies = [
            {
                "token_id": "ma-cross",
                "name": "均线",
                "session": "ma-cross/i-01",
                "connected_ms": 1765500000000,
            }
        ]
        server.quotes = [{"symbol": "rb2705.SHFE", "last": 3200.0}]
        server.bars = [{"ts": 1, "close": 3200.0}]
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        assert await client.get_accounts() == server.accounts
        assert await client.get_positions("acct1") == server.positions
        assert await client.get_position_details("acct1") == server.position_details
        assert await client.get_orders("acct1", "submitted") == server.orders
        assert await client.get_trades("acct1") == server.trades
        assert await client.get_account_instruments("ctp", "acct1") == server.instruments
        assert (await client.get_order("ord-1"))["inst"] == "rb2705.SHFE"
        assert len(cmd_requests(server, "get_order")) == 1
        assert cmd_requests(server, "get_order")[-1]["body"]["params"] == {"order_id": "ord-1"}
        with pytest.raises(CommandError) as em:
            await client.get_order("missing")
        assert em.value.code == "empty" and em.value.cmd == "get_order"
        assert len(cmd_requests(server, "get_order")) == 2
        assert await client.get_strategies() == server.strategies
        assert (await client.quote("rb2705.SHFE"))["quotes"][0]["last"] == 3200.0
        kl = await client.kline("rb2705.SHFE", "M5", 50, source="official")
        assert kl["bars"]
        assert kl["actual_end_ts"] == 1
        assert kl["meta"]["gaps"] == [] and kl["meta"]["actual_end_ts"] == 1
        # 查询均走 REST GET / cmd
        last_kline = [
            r for r in server.rest_requests if r["method"] == "GET" and r["path"] == "/api/v1/kline"
        ][-1]
        assert last_kline["params"] == {
            "symbol": "rb2705.SHFE",
            "period": "M5",
            "limit": "50",
            "source": "official",
        }
        # get_order_by_client_id 用真实 account
        server.key_query_script.append(
            {"ok": True, "data": {"state": "accepted", "account": "acct1"}}
        )
        row = await client.get_order_by_client_id("acct1", "cid-1")
        assert row["state"] == "accepted"
        assert cmd_requests(server, "get_order_by_client_id")[-1]["body"]["params"] == {
            "account": "acct1",
            "client_order_id": "cid-1",
        }
        await client.close()


async def test_consistency_guard_blocks_place_order_and_no_network() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        assert client.consistent is True
        n = len(cmd_requests(server, "place_order"))
        client._set_consistent(False)
        with pytest.raises(InconsistentStateError):
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                price=3200.0,
                volume=1,
            )
        assert len(cmd_requests(server, "place_order")) == n
        client._set_consistent(True)
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            price=3200.0,
            volume=1,
        )
        assert receipt.state == "accepted"
        await client.close()


async def test_resync_partial_failure_keeps_inconsistent_and_blocks_order() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        snaps: list[dict] = []
        client.add_resync_handler(lambda s: snaps.append(s) or asyncio.sleep(0))
        server.rest_status["/api/v1/positions"] = 500
        await client.start(["order:*"], resync_on_start=True)
        assert client.consistent is False
        assert snaps and snaps[-1]["partial"] is True
        assert snaps[-1]["failed"] == ["positions"]
        assert "positions" in snaps[-1]["errors"]
        with pytest.raises(InconsistentStateError):
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                price=3200.0,
                volume=1,
            )
        assert cmd_requests(server, "place_order") == []
        # REST 恢复后重新校准成功 → 放行
        server.rest_status.pop("/api/v1/positions")
        snap = await client.resync(reason="manual")
        assert snap["partial"] is False and snap["failed"] == []
        assert client.consistent is True
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            price=3200.0,
            volume=1,
        )
        assert receipt.state == "accepted"
        await client.close()


async def test_resync_all_three_paths_fail_keeps_inconsistent() -> None:
    async with MockPQServer() as server:
        for path in ("/api/v1/accounts", "/api/v1/positions", "/api/v1/orders"):
            server.rest_status[path] = 503
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        assert client.consistent is False
        snap = await client.resync(reason="manual")
        assert snap["partial"] is True
        assert set(snap["failed"]) == {"accounts", "positions", "orders"}
        assert client.consistent is False
        await client.close()


async def test_gap_advice_none_matches_no_gap_semantics() -> None:
    """advice=none 视同无缺口：首次启动仍做 startup 校准，已校准则直接一致态。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        snaps: list[dict] = []
        client.add_resync_handler(lambda s: snaps.append(s) or asyncio.sleep(0))
        server.next_gap = {"advice": "none"}
        await client.start(["fut.tick:*"], resync_on_start=True)
        assert client.consistent is True
        assert len(snaps) == 1 and snaps[-1]["reason"] == "startup"
        assert [r["path"] for r in server.rest_requests if r["method"] == "GET"] == [
            "/api/v1/accounts", "/api/v1/positions", "/api/v1/orders"
        ]
        await client.close()
    async with MockPQServer() as server:
        client = mk_client(server)
        snaps = []
        client.add_resync_handler(lambda s: snaps.append(s) or asyncio.sleep(0))
        server.next_gap = {"advice": "none"}
        await client.start(["fut.tick:*"], resync_on_start=False)
        assert client.consistent is True
        assert snaps == []
        assert server.rest_requests == []
        await client.close()


async def test_full_resync_and_unknown_gap_advice(monkeypatch) -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        snaps: list[dict] = []
        client.add_resync_handler(lambda s: snaps.append(s) or asyncio.sleep(0))
        await client.start(["fut.tick:*"], resync_on_start=True)
        base = len(snaps)
        server.next_gap = {"advice": "full_resync", "replay_available": False}
        await server.drop_connection()
        await wait_until(lambda: len(snaps) > base, timeout=8)
        assert snaps[-1]["reason"] == "full_resync"
        assert client.consistent is True
        base2 = len(snaps)
        # 未知 advice 保守转 full_resync 校准
        server.next_gap = {"advice": "mystery"}
        await server.drop_connection()
        await wait_until(lambda: len(snaps) > base2, timeout=8)
        assert snaps[-1]["reason"] == "full_resync"
        assert client.consistent is True
        assert len(server.subscribe_records) >= 3
        await client.close()


async def test_reconnect_resumes_session_and_replay_gap() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        events: list = []
        states: list = []
        client.add_event_handler(lambda ev: events.append(ev.seq) or asyncio.sleep(0))
        client.add_state_handler(lambda v: states.append(v) or asyncio.sleep(0))
        await client.start(["fut.tick:*"], resync_on_start=True)
        await server.push_event(
            {"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 1, "seq": 10, "data": {}}
        )
        await wait_until(lambda: client.last_seq == 10)

        server.next_gap = {"advice": "replay", "replayed": 2, "expected": 13, "missing": 2}
        server.replay_frames = [
            {
                "v": 1,
                "type": "event",
                "topic": "fut.tick:x",
                "ts": 2,
                "seq": 11,
                "data": {"r": 1},
                "replay": True,
            },
            {
                "v": 1,
                "type": "event",
                "topic": "fut.tick:x",
                "ts": 3,
                "seq": 12,
                "data": {"r": 2},
                "replay": True,
            },
        ]
        await server.drop_connection()
        await wait_until(lambda: len(server.subscribe_records) == 2, timeout=8)
        rec = server.subscribe_records[-1]
        # 重连只用 subscribe.session + last_seq 续传（hello 不再携带身份）
        assert rec.session == "ma-cross/i-01" and rec.last_seq == 10, rec
        assert server.hello_seen[-1] == {}
        assert "strategy_id" not in server.hello_seen[-1]
        await wait_until(lambda: client.consistent is True, timeout=8)
        assert False in states, f"重连窗口应出现不一致态: {states}"
        assert client.last_seq == 12
        assert 11 in events and 12 in events
        await client.close()


async def test_ping_timeout_wired_and_zero_disables(caplog) -> None:
    """#1：入站帧静默 > ping_timeout 判死重连；0 = 关闭。"""
    async with MockPQServer() as server:
        caplog.set_level(logging.WARNING, logger="powerquant")
        client = mk_client(server, ping_timeout=0.25)
        await client.start(["fut.tick:*"], resync_on_start=True)
        await wait_until(lambda: len(server.subscribe_records) >= 2, timeout=8)
        assert any("静默" in r.getMessage() for r in caplog.records)
        await client.close()
    async with MockPQServer() as server:
        client = mk_client(server, ping_timeout=0)
        await client.start(["fut.tick:*"], resync_on_start=True)
        await asyncio.sleep(0.5)
        assert len(server.subscribe_records) == 1
        await client.close()


async def test_raw_event_handler_exception_logged_and_pump_continues(caplog) -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        good: list[int] = []

        async def bad_handler(ev) -> None:
            raise RuntimeError("boom-handler")

        async def good_handler(ev) -> None:
            good.append(ev.seq)

        client.add_event_handler(bad_handler)
        client.add_event_handler(good_handler)
        await client.start(["fut.tick:*"], resync_on_start=True)
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="powerquant"):
            await server.push_event(
                {"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 1, "seq": 1, "data": {}}
            )
            await wait_until(lambda: good == [1])
            await server.push_event(
                {"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 2, "seq": 2, "data": {}}
            )
            await wait_until(lambda: good == [1, 2])
        text = "\n".join(r.getMessage() for r in caplog.records)
        exc_text = "\n".join(str(r.exc_info[1]) for r in caplog.records if r.exc_info)
        assert "bad_handler" in text and "boom-handler" in exc_text
        assert client.connected is True
        assert len(server.subscribe_records) == 1
        await client.close()


async def test_malformed_bad_frames_do_not_crash_pump(caplog) -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        seqs: list[int] = []
        client.add_event_handler(lambda ev: seqs.append(ev.seq) or asyncio.sleep(0))
        await client.start(["fut.tick:*"], resync_on_start=True)
        with caplog.at_level(logging.WARNING, logger="powerquant"):
            await server.push_raw("not-json")
            await server.push_raw(
                '{"v":1,"type":"event","topic":"fut.tick:x","ts":"oops","seq":1,"data":{}}'
            )
            await server.push_raw(
                '{"v":1,"type":"event","topic":"fut.tick:x","ts":1,"seq":2,"data":[1,2]}'
            )
            await server.push_raw('{"v":1,"type":"weird","x":1}')
            await server.push_event(
                {"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 3, "seq": 3, "data": {}}
            )
            await wait_until(lambda: seqs == [3])
        assert any("丢弃畸形帧" in r.getMessage() for r in caplog.records)
        assert client.connected is True and len(server.subscribe_records) == 1
        await client.close()


async def test_close_position_derives_direction_offset_volume() -> None:
    async with MockPQServer() as server:
        server.positions = [
            {
                "account": "acct1",
                "inst": "rb2705.SHFE",
                "direction": "buy",
                "volume": 5,
                "today_position": 3,
                "yd_position": 2,
                "frozen": 0,
            }
        ]
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        r = await client.close_position("acct1", "rb2705.SHFE")
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert (sent["direction"], sent["offset"], sent["volume"]) == ("sell", "close", 5)
        assert sent["order_type"] == "market" and sent["price"] == 0.0
        assert r.volume == 5
        await client.close_position("acct1", "rb2705.SHFE", volume=2)
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert (sent["direction"], sent["offset"], sent["volume"]) == (
            "sell",
            "close_today",
            2,
        )
        # 给 price → 缺省限价 gfd
        await client.close_position("acct1", "rb2705.SHFE", volume=2, price=3199.0)
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert sent["order_type"] == "gfd" and sent["price"] == 3199.0
        # 只有昨仓 → close_yesterday
        server.positions = [
            {
                "account": "acct1",
                "inst": "rb2705.SHFE",
                "direction": "sell",
                "volume": 2,
                "today_position": 0,
                "yd_position": 2,
                "frozen": 0,
            }
        ]
        await client.close_position("acct1", "rb2705.SHFE")
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert (sent["direction"], sent["offset"]) == ("buy", "close_yesterday")
        await client.close()


async def test_close_position_errors_no_order_sent() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        n = len(cmd_requests(server, "place_order"))
        with pytest.raises(CommandError) as e:
            await client.close_position("acct1", "rb2705.SHFE")
        assert e.value.code == "empty"
        server.positions = [
            {
                "account": "acct1",
                "inst": "rb2705.SHFE",
                "direction": "buy",
                "volume": 2,
                "today_position": 2,
                "yd_position": 0,
                "frozen": 2,
            }
        ]
        with pytest.raises(CommandError) as e2:
            await client.close_position("acct1", "rb2705.SHFE")
        assert e2.value.code == "empty"
        server.positions[0]["frozen"] = 0
        with pytest.raises(CommandError) as e3:
            await client.close_position("acct1", "rb2705.SHFE", volume=3)
        assert e3.value.code == "malformed"
        with pytest.raises(ValueError):
            await client.close_position("acct1", "rb2705.SHFE", volume=0)
        server.positions[0]["direction"] = None
        with pytest.raises(CommandError) as e4:
            await client.close_position("acct1", "rb2705.SHFE")
        assert e4.value.code == "malformed"
        assert len(cmd_requests(server, "place_order")) == n
        await client.close()


async def test_flatten_all_beta_closes_all_positions() -> None:
    async with MockPQServer() as server:
        server.positions = [
            {
                "account": "acct1",
                "inst": "rb2705.SHFE",
                "direction": "buy",
                "volume": 2,
                "today_position": 2,
                "yd_position": 0,
                "frozen": 0,
            },
            {
                "account": "acct1",
                "inst": "au2612.SHFE",
                "direction": "sell",
                "volume": 1,
                "today_position": 0,
                "yd_position": 1,
                "frozen": 0,
            },
            {
                "account": "set2",
                "inst": "cu2701.SHFE",
                "direction": "buy",
                "volume": 3,
                "today_position": 3,
                "yd_position": 0,
                "frozen": 3,
            },
        ]
        client = mk_client(server)
        await client.start(["order:*"], resync_on_start=True)
        receipts = await client.flatten_all()
        assert len(receipts) == 2
        sent = [r["body"]["params"] for r in cmd_requests(server, "place_order")]
        assert [(p["inst"], p["direction"], p["volume"]) for p in sent] == [
            ("rb2705.SHFE", "sell", 2),
            ("au2612.SHFE", "buy", 1),
        ]
        server.positions = []
        assert await client.flatten_all() == []
        await client.close()


async def test_get_strategies_uses_rest_cmd() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start([], resync_on_start=True)
        server.strategies = [{"token_id": "s1", "name": "策略 1"}]
        rows = await client.get_strategies()
        assert rows == [{"token_id": "s1", "name": "策略 1"}]
        assert cmd_requests(server, "get_strategies")[-1]["body"]["cmd"] == "get_strategies"
        await client.close()


def test_idempotency_generator_shape_and_restart_uniqueness() -> None:
    gen = ClientOrderIdGenerator("ma-cross/i-01")
    a, b = gen.next_id(), gen.next_id()
    assert a != b
    assert a.startswith("ma-cross_i-01/")  # / 换 _（键内无路径歧义）
    parts = a.split("/")
    assert len(parts) == 4
    assert re.fullmatch(r"\d{8}", parts[1])
    assert re.fullmatch(r"[a-z0-9]{6}", parts[2])
    assert parts[3] == "0001" and b.split("/")[3] == "0002"
    # 模拟跨进程/重启：两生成器实例首键不撞
    g1, g2 = ClientOrderIdGenerator("ma-cross/i-01"), ClientOrderIdGenerator("ma-cross/i-01")
    k1, k2 = g1.next_id(), g2.next_id()
    assert k1 != k2
    assert k1.split("/")[2] != k2.split("/")[2]


# ------------------------------------------------------------ 0.3.0 新契约

def test_default_session_auto_generated_and_distinct() -> None:
    c1 = PQClient(ClientConfig(ws_url="ws://127.0.0.1:1/ws"))
    c2 = PQClient(ClientConfig(ws_url="ws://127.0.0.1:1/ws"))
    assert re.fullmatch(r"pq-[0-9a-f]{8}", c1.session)
    assert c1.session != c2.session
    assert not hasattr(ClientConfig, "strategy_id")
    assert "strategy_id" not in ClientConfig.__dataclass_fields__
    assert "instance_id" not in ClientConfig.__dataclass_fields__
    assert "session" in ClientConfig.__dataclass_fields__


async def test_ws_subprotocol_auth_handshake_and_reject() -> None:
    async with MockPQServer() as server:
        # 正确报价：pq.v1 + pq-token.<base64url(token)> → 选定 pq.v1
        async with websockets.connect(
            server.ws_url,
            subprotocols=["pq.v1", ws_token_protocol(DEFAULT_TEST_TOKEN)],
        ) as ws:
            assert ws.subprotocol == "pq.v1"
        # 非法 token → 升级前 401
        with pytest.raises(_WS_REJECT_EXC) as e1:
            await websockets.connect(
                server.ws_url, subprotocols=["pq.v1", ws_token_protocol("bad-token")]
            )
        assert _ws_reject_status(e1.value) == 401
        # 缺少 pq.v1 报价 → 拒绝升级（即使 token 合法）
        with pytest.raises(_WS_REJECT_EXC) as e2:
            await websockets.connect(
                server.ws_url, subprotocols=[ws_token_protocol(DEFAULT_TEST_TOKEN)]
            )
        assert _ws_reject_status(e2.value) == 401
        # 缺 token 子协议 → 401
        with pytest.raises(_WS_REJECT_EXC) as e3:
            await websockets.connect(server.ws_url, subprotocols=["pq.v1"])
        assert _ws_reject_status(e3.value) == 401
        assert server.hello_seen == []


async def test_hello_only_md_source_and_filter_passthrough_reconnect() -> None:
    async with MockPQServer() as server:
        client = mk_client(server, md_source="official")
        await client.start(
            ["order:*"],
            {"account": ["acct1"], "asset": ["fut"], "kind": ["order", "trade"]},
        )
        assert server.hello_seen[-1] == {"md_source": "official"}
        rec = server.subscribe_records[-1]
        assert rec.filter == {
            "account": ["acct1"],
            "asset": ["fut"],
            "kind": ["order", "trade"],
        }
        # 换 filter 必须重订阅（整体替换）；省略 filter = 不约束
        await client.subscribe(["fut.tick:*"], {"account": ["set2"]})
        assert server.subscribe_records[-1].filter == {"account": ["set2"]}
        await client.subscribe(["fut.tick:*"])
        assert server.subscribe_records[-1].filter is None
        # 重连时订阅参数仍带 session + 当前 filter（last_seq 只在 >0 时带）
        await client.subscribe(["order:*"], {"kind": ["order"]})
        n = len(server.subscribe_records)
        server.next_gap = {"advice": "full_resync", "replay_available": False}
        await server.drop_connection()
        await wait_until(lambda: len(server.subscribe_records) > n, timeout=8)
        rec2 = server.subscribe_records[-1]
        assert rec2.session == "ma-cross/i-01"
        assert rec2.filter == {"kind": ["order"]}
        assert server.hello_seen[-1] == {"md_source": "official"}
        # 词表/形状执法：空数组、未知键、asset/kind 词表外、非数组
        for bad in (
            {"account": []},
            {"bogus": ["x"]},
            {"asset": ["dog"]},
            {"kind": ["depth"]},
            {"account": "acct1"},
        ):
            with pytest.raises(ValueError):
                await client.subscribe(["order:*"], bad)
        await client.close()


async def test_token_management_methods_admin_and_forbidden() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        created = await client.create_token("ma-cross", name="均线策略", permission="trade")
        assert created["id"] == "ma-cross"
        assert created["name"] == "均线策略" and created["permission"] == "trade"
        assert created["created_ms"]
        assert cmd_requests(server, "token_create")[-1]["body"]["params"] == {
            "id": "ma-cross",
            "name": "均线策略",
            "permission": "trade",
        }
        rows = await client.get_tokens()
        ids = {r["id"] for r in rows}
        assert {"admin", "default", "ma-cross"} <= ids
        assert all("token" not in r for r in rows)
        assert cmd_requests(server, "get_tokens")[-1]["body"]["params"] == {}

        updated = await client.update_token(
            "ma-cross", name="改名", permission="readonly"
        )
        assert updated["id"] == "ma-cross" and updated["name"] == "改名"
        assert updated["permission"] == "readonly" and updated["updated_ms"]
        assert cmd_requests(server, "token_update")[-1]["body"]["params"] == {
            "id": "ma-cross",
            "name": "改名",
            "permission": "readonly",
        }

        secret = await client.get_token_secret("ma-cross")
        assert secret["id"] == "ma-cross" and secret["token"]
        assert cmd_requests(server, "token_secret_get")[-1]["body"]["params"] == {
            "id": "ma-cross"
        }

        revoked = await client.revoke_token("ma-cross")
        assert revoked["revoked"] == "ma-cross"
        assert cmd_requests(server, "token_revoke")[-1]["body"]["params"] == {
            "id": "ma-cross"
        }
        rows2 = await client.get_tokens()
        assert "ma-cross" not in {r["id"] for r in rows2}

        deleted = await client.delete_token("ma-cross")
        assert deleted["deleted"] == "ma-cross"
        assert cmd_requests(server, "token_delete")[-1]["body"]["params"] == {
            "id": "ma-cross"
        }
        recreated = await client.create_token("ma-cross", permission="readonly")
        assert recreated["id"] == "ma-cross"

        # admin 级：readonly token 管理调用 → 403 GateDenied(forbidden)
        ro = mk_client(server, token=READONLY_TEST_TOKEN)
        with pytest.raises(GateDenied) as e:
            await ro.create_token("probe")
        assert e.value.code == "forbidden"
        # REST GET /api/v1/tokens 亦仅 admin
        with pytest.raises(GateDenied) as e2:
            await ro.rest_get("/api/v1/tokens")
        assert e2.value.code == "forbidden"
        assert (await client.rest_get("/api/v1/tokens"))["count"] >= 1
        await ro.close()
        await client.close()


async def test_rest_requests_carry_bearer_and_missing_token_gets_401() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.start([], resync_on_start=False)
        await client.get_accounts()
        await client.rest_cmd("get_strategies", {})
        for r in server.rest_requests:
            assert r["headers"].get("authorization") == f"Bearer {DEFAULT_TEST_TOKEN}"
            assert "token" not in r["params"]
        assert all("token=" not in (p or "") for p in server.ws_paths)
        await client.close()

        bare = PQClient(
            ClientConfig(
                ws_url=server.ws_url,
                rest_base=server.rest_url,
                session="bare/i-1",
                request_timeout=2.0,
            )
        )
        with pytest.raises(GateDenied) as e:
            await bare.get_accounts()
        assert e.value.code == "unauthorized"
        await bare.close()
