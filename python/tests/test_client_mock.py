"""PQClient 端到端单测（MockPQServer REST + WS；断线纪律/幂等/一致性守卫/生命周期）。"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import logging
import re

import pytest
import websockets
import websockets.exceptions

from powerquant import (
    ChannelRequiredError,
    ClientConfig,
    CommandError,
    GateDenied,
    InconsistentStateError,
    PQClient,
    PlaceOrderError,
    PlaceOrderInconsistentError,
    PlaceReceipt,
    ProtocolError,
    RetryContext,
    SubscriptionLimitError,
    SyncInconsistentError,
    UnknownOutcome,
    UnsupportedFeature,
)
from powerquant.idempotency import ClientOrderIdGenerator
from powerquant.models import (
    MdPermissionPolicy,
    MdPermissionPolicyView,
    MdPermissionSummary,
    Order,
    PositionRow,
    Tick,
)
from powerquant.strategy import Strategy

from mock_server import (
    DEFAULT_TEST_TOKEN,
    READONLY_TEST_TOKEN,
    MockPQServer,
    make_account_instrument,
    make_account_view,
    make_discover_channel,
    make_order,
    make_position_detail,
    make_position_row,
    make_trade,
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
        await client.connect(["fut.tick:au2612.SHFE"], resync_on_start=True, channel="md:ctp:default")
        assert client.consistent
        assert client.session == "ma-cross/i-01"
        # hello 不声明身份也不带选源偏好；identity 应答不回显身份字段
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
        assert paths[:3] == ["/api/v1/funds", "/api/v1/positions", "/api/v1/orders"]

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


_ORDER = dict(
    account="acct1", inst="rb2705.SHFE", direction="buy", offset="open",
    price=3200.0, volume=1,
)


async def test_ticket_application_ws_reuse_and_reconnect() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"])
        server.sync_seq, server.sync_epoch = 7, 2
        applied = []

        async def apply(snapshot):
            if snapshot["reason"] == "sync_init":
                await asyncio.sleep(0)
                assert snapshot["accounts"] == server.accounts
                assert len(cmd_requests(server, "sync_confirm")) == len(applied)
                applied.append(snapshot["watermark_seq"])

        client.add_resync_handler(apply)
        await client.place_order(**_ORDER)
        await client.place_order(**_ORDER)
        assert applied == [7]
        assert cmd_requests(server, "sync_init")[0]["body"]["params"] == {
            "session": client.session, "transport": "ws",
        }
        assert cmd_requests(server, "sync_confirm")[0]["body"]["params"] == {
            "session": client.session, "applied_seq": 7,
        }
        assert client.order_snapshot["epoch"] == 2
        await server.drop_connection()
        await wait_until(lambda: not client.consistent)
        assert client.order_snapshot is None
        await wait_until(lambda: client.consistent)
        await client.place_order(**_ORDER)
        assert [r["body"]["params"]["sync_ticket"] for r in cmd_requests(server, "place_order")] == [
            "ticket-1", "ticket-1", "ticket-2",
        ]
        await client.close()


async def test_rest_snapshot_only_ticket_rejection_does_not_retry_or_block_cancel() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.resync("acct1", reason="manual")
        server.place_order_script.append({"ok": False, "error": {
            "code": "inconsistent", "message": "ticket_expired",
            "details": {"reason": "ticket_expired", "query_cmd": "get_order_by_client_id",
                        "resync_hint": "服务端提示重同步"},
            "suggestion": "请重新同步后再试",
        }})
        with pytest.raises(PlaceOrderInconsistentError) as err:
            await client.place_order(**_ORDER, client_order_id="fixed")
        assert err.value.code == "inconsistent" and err.value.client_order_id == "fixed"
        assert err.value.details == {
            "reason": "ticket_expired", "query_cmd": "get_order_by_client_id",
            "resync_hint": "服务端提示重同步",
        }
        assert err.value.resync_hint == "请重新同步后再试"
        assert isinstance(err.value, PlaceOrderError)
        assert not client.consistent and client.order_snapshot is None
        with pytest.raises(InconsistentStateError):
            await client.place_order(**_ORDER)
        await client.cancel_order("acct1", "id")
        assert [r["body"]["cmd"] for r in cmd_requests(server)] == [
            "sync_init", "sync_confirm", "place_order", "cancel_order",
        ]
        assert cmd_requests(server, "sync_init")[0]["body"]["params"]["transport"] == "rest"
        assert cmd_requests(server, "sync_confirm")[0]["body"]["params"]["mode"] == "snapshot_only"
        assert cmd_requests(server, "cancel_order")[0]["body"]["params"] == {"account": "acct1", "order_id": "id"}
        await client.close()


@pytest.mark.parametrize("failure", ["snapshot", "apply", "expired", "epoch", "disconnect", "timeout"])
async def test_signing_failure_never_submits_or_reconciles(failure) -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"])
        if failure == "snapshot":
            server.rest_cmd_script["sync_init"] = [{"ok": True, "data": {}}]
        elif failure == "apply":
            async def broken(snapshot):
                raise RuntimeError("状态应用失败")
            client.add_resync_handler(broken)
        elif failure == "disconnect":
            async def drop(snapshot):
                await server.drop_connection()
                await wait_until(lambda: not client.connected)
            client.add_resync_handler(drop)
        elif failure == "timeout":
            server.rest_status["cmd:sync_confirm"] = 504
        else:
            server.rest_cmd_script["sync_confirm"] = [{"ok": True, "data": {
                "consistent": True, "sync_ticket": {
                    "session": client.session, "ticket_id": "bad", "watermark_seq": 0,
                    "epoch": 1 if failure == "epoch" else 0,
                    "expires_at": 1 if failure == "expired" else 9999999999999,
                },
            }}]
        expected = RuntimeError if failure == "apply" else (
            CommandError if failure == "timeout" else InconsistentStateError
        )
        with pytest.raises(expected):
            await client.place_order(**_ORDER)
        assert not client.consistent and not cmd_requests(server, "place_order")
        assert not cmd_requests(server, "get_order_by_client_id")
        if failure in ("apply", "snapshot", "disconnect"):
            assert not cmd_requests(server, "sync_confirm")
        await client.close()


async def test_mock_ticket_missing_expired_and_details_passthrough() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.resync("acct1", reason="manual")
        # 绕过客户端签票直发：服务端严格拒无票，details 全量透出。
        with pytest.raises(PlaceOrderInconsistentError) as missing:
            await client._rest_cmd("place_order", {
                "account": "acct1", "inst": "rb2705.SHFE", "direction": "buy",
                "offset": "open", "order_type": "gfd", "price": 3200.0,
                "volume": 1, "client_order_id": "no-ticket",
            })
        assert missing.value.details["reason"] == "ticket_missing"
        assert missing.value.details["query_cmd"] == "get_order_by_client_id"
        assert missing.value.resync_hint == "请重新同步后再试"

        # WS 持票；服务端判过期 → 客户端收到 inconsistent 并清状态
        await client.connect(["order:*"])
        await wait_until(lambda: client.consistent)
        await client.place_order(**_ORDER)
        server.expire_tickets()
        with pytest.raises(PlaceOrderInconsistentError) as expired:
            await client.place_order(**_ORDER)
        assert expired.value.details["reason"] == "ticket_expired"
        assert not client.consistent and client.order_snapshot is None
        with pytest.raises(InconsistentStateError):
            await client.place_order(**_ORDER)
        await client.resync("acct1", reason="manual")
        await client.place_order(**_ORDER)
        assert cmd_requests(server, "sync_confirm")[-1]["body"]["cmd"] == "sync_confirm"
        assert [
            r["body"]["params"].get("sync_ticket")
            for r in cmd_requests(server, "place_order")
        ] == [None, "ticket-1", "ticket-1", "ticket-2"]
        await client.close()


async def test_mock_ticket_expiry_error_and_sync_inconsistent_mapping() -> None:
    err = PlaceOrderInconsistentError(
        "inconsistent", "ticket_expired", client_order_id="cid",
        details={"resync_hint": "details 提示"}, suggestion=None,
    )
    assert err.details["resync_hint"] == "details 提示"
    assert err.resync_hint == "details 提示"
    generic = SyncInconsistentError("inconsistent", "seq_gap", cmd="get_accounts")
    assert generic.resync_required and generic.resync_hint.startswith("请重新同步")



async def test_private_sync_steps_and_public_ticket_param_removed() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        assert not hasattr(client, "sync_init") and not hasattr(client, "sync_confirm")
        await client.resync("acct1", reason="manual")
        init = await client._sync_init()
        assert init["watermark_seq"] == server.sync_seq
        assert cmd_requests(server, "sync_init")[-1]["body"]["params"] == {
            "session": client.session, "transport": "rest",
        }
        confirm = await client._sync_confirm(init["watermark_seq"], mode="snapshot_only")
        tid = confirm["sync_ticket"]["ticket_id"]
        assert cmd_requests(server, "sync_confirm")[-1]["body"]["params"] == {
            "session": client.session, "applied_seq": init["watermark_seq"],
            "mode": "snapshot_only",
        }
        sig = inspect.signature(PQClient.place_order)
        assert "sync_ticket" not in sig.parameters
        before = len(server.rest_requests)
        for extra in (
            {"sync_ticket": tid}, {"source": None},
            {"source": "strategy:other"}, {"syncTicket": "x"},
        ):
            with pytest.raises(TypeError):
                await client.place_order(**_ORDER, **extra)
        assert len(server.rest_requests) == before
        await client.place_order(**_ORDER, client_order_id="auto-1")
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert isinstance(sent["sync_ticket"], str) and sent["sync_ticket"]
        await client.place_order(**_ORDER, client_order_id="auto-2")
        sent2 = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert isinstance(sent2["sync_ticket"], str) and sent2["sync_ticket"]
        # W-8：mock 只收字符串票；对象（含有效 ticket_id）/数字/null/空白一律按缺票拒且零落单
        orders_before = len(server.orders)
        idem_before = len(server.idem_orders)
        for idx, bad_ticket in enumerate((
            {"ticket_id": sent2["sync_ticket"]}, 123, None, "   ",
        )):
            with pytest.raises(PlaceOrderInconsistentError) as bad_exc:
                await client._rest_cmd("place_order", {
                    **_ORDER, "client_order_id": f"raw-bad-ticket-{idx}",
                    "sync_ticket": bad_ticket,
                })
            assert bad_exc.value.code == "inconsistent"
            assert bad_exc.value.details["reason"] == "ticket_missing"
        assert len(server.orders) == orders_before
        assert len(server.idem_orders) == idem_before

        # 内部票据源异常返回非字符串：本地拒绝且不发 place_order
        async def bad_internal_ticket(generation, *, force_new=False):
            return {"ticket_id": sent2["sync_ticket"]}
        client._order_ticket = bad_internal_ticket  # type: ignore[method-assign]
        place_before = len(cmd_requests(server, "place_order"))
        with pytest.raises(InconsistentStateError):
            await client.place_order(**_ORDER, client_order_id="internal-dict-ticket")
        assert len(cmd_requests(server, "place_order")) == place_before
        # Python strip 已按 Rust White_Space 集判空（含 U+0085）
        for blank in ("\u0085", "  "):
            async def blank_ticket(generation, *, force_new=False, b=blank):
                return b
            client._order_ticket = blank_ticket  # type: ignore[method-assign]
            with pytest.raises(InconsistentStateError):
                await client.place_order(**_ORDER, client_order_id=f"internal-blank-{ord(blank[0])}")
            assert len(cmd_requests(server, "place_order")) == place_before
        await client.close()


async def test_market_channel_required_and_carried_across_reconnect() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        with pytest.raises(ChannelRequiredError):
            await client.connect(["fut.tick:*"])
        with pytest.raises(ChannelRequiredError):
            await client.get_snapshots(["rb2705.SHFE"])
        with pytest.raises(ChannelRequiredError):
            await client.md_unsubscribe(["rb2705.SHFE"])
        assert not server.hello_seen and not server.rest_requests
        server.quotes = [{"symbol": "rb2705.SHFE", "last": 3200.0}]
        await client.connect(["order:*", "fut.tick:*"], channel="md:pq:other")
        await server.drop_connection()
        await wait_until(lambda: len(server.subscribe_records) == 2)
        subs = [f for f in server.received_frames if f["cmd"] == "subscribe"]
        assert [s["params"]["channel"] for s in subs] == ["md:pq:other", "md:pq:other"]
        await client.get_snapshots(["rb2705.SHFE"], channel="md:ctp:default")
        assert cmd_requests(server, "get_snapshots")[-1]["body"]["params"]["channel"] == "md:ctp:default"
        await client.md_unsubscribe(["rb2705.SHFE"], channel="md:pq:other")
        assert cmd_requests(server, "md_unsubscribe")[-1]["body"]["params"]["channel"] == "md:pq:other"
        await client.close()


async def test_place_order_requires_explicit_offset_and_direction_locally() -> None:
    sig = inspect.signature(PQClient.place_order)
    assert sig.parameters["offset"].default is inspect.Parameter.empty
    assert "sync_ticket" not in sig.parameters
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"])
        before = len(server.rest_requests)
        with pytest.raises(TypeError):
            await client.place_order(
                account="acct1", inst="rb2705.SHFE", direction="buy", price=3200.0, volume=1
            )
        with pytest.raises(ValueError, match="offset"):
            await client.place_order(
                account="acct1", inst="rb2705.SHFE", direction="buy", offset="  ",
                price=3200.0, volume=1,
            )
        with pytest.raises(ValueError, match="direction"):
            await client.place_order(
                account="acct1", inst="rb2705.SHFE", direction=" ", offset="open",
                price=3200.0, volume=1,
            )
        assert len(server.rest_requests) == before
        await client.close()


async def test_place_order_wire_offset_and_reuse_signing_flow() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"])
        # 股票：offset=None 显式省略 wire 键（服务端按 direction 派生），volume=股数
        receipt = await client.place_order(
            account="set1", inst="600519.SH", direction="buy", offset=None,
            price=1500.0, volume=100,
        )
        orders = cmd_requests(server, "place_order")
        assert len(orders) == 1
        params = orders[0]["body"]["params"]
        assert "offset" not in params
        assert params["volume"] == 100 and params["order_type"] == "gfd"
        assert params["sync_ticket"] == "ticket-1"
        assert receipt.volume == 100 and receipt.offset is None
        confirms = len(cmd_requests(server, "sync_confirm"))
        # 股票显式 offset 原样透传由服务端过滤
        await client.place_order(
            account="set1", inst="600519.SH", direction="sell", offset="close",
            price=1510.0, volume=100,
        )
        orders = cmd_requests(server, "place_order")
        assert orders[1]["body"]["params"]["offset"] == "close"
        assert orders[1]["body"]["params"]["sync_ticket"] == "ticket-1"
        assert len(cmd_requests(server, "sync_confirm")) == confirms
        receipt_f = await client.place_order(
            account="acct1", inst="rb2705.SHFE", direction="buy", offset="open",
            price=3200.0, volume=1,
        )
        fp = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert fp["offset"] == "open" and fp["order_type"] == "gfd"
        assert fp["sync_ticket"] == "ticket-1"
        assert receipt_f.offset == "open"
        # 无默认 open 本地补齐：offset=None 不会自行补 open
        await client.place_order(
            account="acct1", inst="rb2705.SHFE", direction="buy", offset=None,
            price=3200.0, volume=1,
        )
        no_off = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert "offset" not in no_off
        await client.close()


async def test_place_order_rest_ok_deduped_and_risk_reject() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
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
                    "source": "strategy:test-admin",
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
        await client.connect(["order:*"], resync_on_start=True)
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
        await client.connect(["order:*"], resync_on_start=True)
        for status, code in ((403, "forbidden"), (401, "unauthorized")):
            server.rest_status["cmd:place_order"] = status
            with pytest.raises(GateDenied) as exc_info:
                await client.place_order(
                    account="acct1",
                    inst="rb2705.SHFE",
                    direction="buy",
                    offset="open",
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
        await client.connect(["order:*"], resync_on_start=True)
        with pytest.raises(ValueError):
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                order_type="gfd",
                price=None,
                volume=1,
            )
        assert cmd_requests(server, "place_order") == []
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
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
        await client.connect(["order:*"], resync_on_start=True)
        server.place_order_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "网关受理回执超时（5s）"}}
        )
        server.key_query_script.append(
            {
                "ok": True,
                "data": {
                    "account": "acct1",
                    "client_order_id": "timeout-k1",
                    "order_ref": "acct1/20261214/000001",
                    "state": "submitted",
                    "source": "strategy:mock",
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
            client_order_id="timeout-k1",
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
        await client.connect(["order:*"], resync_on_start=True)
        for status in (502, 503, 504):
            server.rest_status["cmd:place_order"] = status
            cid = f"proxy-{status}"
            server.key_query_script.append(
                {
                    "ok": True,
                    "data": {
                        "account": "acct1",
                        "client_order_id": cid,
                        "order_ref": "proxy-1",
                        "state": "accepted",
                        "source": "strategy:mock",
                    },
                }
            )
            receipt = await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                price=3200.0,
                volume=1,
                client_order_id=cid,
            )
            assert receipt.reconciled is True
            assert receipt.order_ref == "proxy-1"
        assert len(cmd_requests(server, "place_order")) == 3
        assert len(cmd_requests(server, "get_order_by_client_id")) == 3
        await client.close()


async def test_divergent_unknown_raises_never_resends() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        server.place_order_script.append(
            {"ok": False, "error": {"code": "unreachable", "message": "回执通道关闭"}}
        )
        server.key_query_script.append(
            {
                "ok": True,
                "data": {
                    "account": "acct1",
                    "client_order_id": "unknown-k1",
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
                offset="open",
                price=3200.0,
                volume=1,
                client_order_id="unknown-k1",
            )
        exc = exc_info.value
        assert exc.client_order_id
        assert exc.query_cmd == "get_order_by_client_id"
        # 未知结果异常携带原上下文与订单键
        assert exc.context is not None
        assert exc.context.client_order_id == exc.client_order_id
        assert (
            exc.context.account, exc.context.inst, exc.context.direction,
            exc.context.offset, exc.context.order_type, exc.context.price,
            exc.context.volume,
        ) == ("acct1", "rb2705.SHFE", "buy", "open", "gfd", 3200.0, 1)
        assert len(cmd_requests(server, "place_order")) == 1, "只发一笔，不自动补发"
        # 按原账户+原键复核后，用同一上下文同键重试（参数与键不变）
        server.key_query_script.append(
            {
                "ok": True,
                "data": {
                    "account": "acct1",
                    "client_order_id": "unknown-k1",
                    "order_ref": "r",
                    "state": "unknown",
                    "source": "s",
                },
            }
        )
        row = await client.get_order_by_client_id(exc.context.account, exc.client_order_id)
        assert row["state"] == "unknown"
        assert cmd_requests(server, "get_order_by_client_id")[-1]["body"]["params"] == {
            "account": "acct1",
            "client_order_id": exc.client_order_id,
        }
        retried = await client.retry_place_order(exc.context)
        assert retried.client_order_id == exc.client_order_id
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        first = {
            "account": "acct1", "inst": "rb2705.SHFE", "direction": "buy",
            "offset": "open", "order_type": "gfd", "price": 3200.0,
            "volume": 1, "client_order_id": exc.client_order_id,
        }
        assert {k: sent[k] for k in first} == first
        await client.close()


async def test_unknown_outcome_context_and_same_key_retry_no_duplicate() -> None:
    """受理后丢回执 → 首次对账不可用 → 复核后同上下文重试：强制重签、去重不重单。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        server.lose_place_reply_once = True
        server.key_query_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "首次对账不可用"}}
        )
        with pytest.raises(UnknownOutcome) as exc_info:
            await client.place_order(**_ORDER, client_order_id="lost-reply-k1")
        exc = exc_info.value
        assert exc.client_order_id == "lost-reply-k1"
        assert exc.context is not None and exc.context.client_order_id == "lost-reply-k1"
        # 首单已按账户+键登记，唯一受理
        assert server._order_seq == 1 and len(server.idem_orders) == 1
        first_places = cmd_requests(server, "place_order")
        assert len(first_places) == 1
        first_ticket = first_places[0]["body"]["params"]["sync_ticket"]
        assert first_ticket == "ticket-1"
        confirms_after_first = len(cmd_requests(server, "sync_confirm"))
        # 调用方按原账户+原键复核（mock 返回受理行）
        row = await client.get_order_by_client_id(exc.context.account, exc.client_order_id)
        assert row["state"] == "accepted"
        assert row["account"] == "acct1" and row["client_order_id"] == "lost-reply-k1"
        # 用异常携带的原上下文显式重试：完整重签新票 + 同键同参去重
        retried = await client.retry_place_order(exc.context)
        assert retried.deduped is True
        assert retried.order_ref == row["order_ref"]
        assert retried.client_order_id == "lost-reply-k1"
        assert retried.context is exc.context
        assert len(cmd_requests(server, "sync_confirm")) == confirms_after_first + 1
        places = cmd_requests(server, "place_order")
        assert len(places) == 2
        p0, p1 = (r["body"]["params"] for r in places)
        assert p0["sync_ticket"] == "ticket-1" and p1["sync_ticket"] == "ticket-2"
        strip = lambda p: {k: v for k, v in p.items() if k != "sync_ticket"}  # noqa: E731
        assert strip(p0) == strip(p1)
        assert set(strip(p0)) == {
            "account", "inst", "direction", "offset", "order_type", "price",
            "volume", "client_order_id",
        }
        assert server._order_seq == 1 and len(server.idem_orders) == 1
        # 重试强制重签失败：零新增下单、零新增对账
        places_before = len(cmd_requests(server, "place_order"))
        queries_before = len(cmd_requests(server, "get_order_by_client_id"))
        server.rest_status["cmd:sync_confirm"] = 504
        with pytest.raises(CommandError):
            await client.retry_place_order(exc.context)
        assert len(cmd_requests(server, "place_order")) == places_before
        assert len(cmd_requests(server, "get_order_by_client_id")) == queries_before
        server.rest_status.pop("cmd:sync_confirm")
        await client.close()


async def test_reconcile_empty_raises_unknown_outcome() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        server.place_order_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "超时"}}
        )
        with pytest.raises(UnknownOutcome) as exc_info:
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                price=3200.0,
                volume=1,
            )
        assert "无记录" in exc_info.value.detail
        assert exc_info.value.context is not None
        assert exc_info.value.context.account == "acct1"
        assert len(cmd_requests(server, "place_order")) == 1
        await client.close()


async def test_local_request_timeout_enters_divergence_window() -> None:
    """#13：本地 request_timeout 到期 → 分歧窗口按键对账（不抛裸 TimeoutError）。"""
    async with MockPQServer() as server:
        client = mk_client(server, request_timeout=0.2)
        await client.connect(["order:*"], resync_on_start=True)
        server.hang_cmds.add("place_order")
        server.key_query_script.append(
            {
                "ok": True,
                "data": {
                    "account": "acct1",
                    "client_order_id": "local-k1",
                    "order_ref": "acct1/20261214/000009",
                    "state": "accepted",
                    "source": "strategy:mock",
                },
            }
        )
        receipt = await asyncio.wait_for(
            client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                price=3200.0,
                volume=1,
                client_order_id="local-k1",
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
        await client.connect(["order:*"], resync_on_start=True)
        server.hang_cmds.add("place_order")
        with pytest.raises(UnknownOutcome):
            await asyncio.wait_for(
                client.place_order(
                    account="acct1",
                    inst="rb2705.SHFE",
                    direction="buy",
                    offset="open",
                    price=3200.0,
                    volume=1,
                ),
                timeout=3,
            )
        await client.close()


async def test_close_fails_inflight_place_order_without_hanging() -> None:
    async with MockPQServer() as server:
        client = mk_client(server, request_timeout=5.0)
        await client.connect(["order:*"], resync_on_start=True)
        server.hang_cmds.add("place_order")
        task = asyncio.create_task(
            client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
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
        await client.connect(["order:*"], resync_on_start=True)
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
            order_type="gfd",
            price=3200.0,
            volume=2,
        )
        original_cid = receipt.client_order_id
        assert original_cid
        before = len(cmd_requests(server, "place_order"))
        confirms_before = len(cmd_requests(server, "sync_confirm"))
        retried = await client.retry_place_order(receipt.context)
        assert len(cmd_requests(server, "place_order")) == before + 1
        # 显式重试强制完整签票（即使 WS 有效连接也不复用旧票）
        assert len(cmd_requests(server, "sync_confirm")) == confirms_before + 1
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert sent["sync_ticket"] == "ticket-2"
        assert {k: v for k, v in sent.items() if k != "sync_ticket"} == {
            "account": "acct1",
            "inst": "rb2705.SHFE",
            "direction": "buy",
            "offset": "open",
            "order_type": "gfd",
            "price": 3200.0,
            "volume": 2,
            "client_order_id": original_cid,
        }
        assert retried.client_order_id == original_cid
        assert retried.account == "acct1" and retried.volume == 2
        assert retried.deduped is True
        assert retried.order_ref == receipt.order_ref
        assert retried.context is receipt.context
        # 普通 WS 新单保留有效票复用
        confirms_before = len(cmd_requests(server, "sync_confirm"))
        await client.place_order(**_ORDER)
        assert len(cmd_requests(server, "sync_confirm")) == confirms_before
        assert cmd_requests(server, "place_order")[-1]["body"]["params"]["sync_ticket"] == "ticket-2"
        # 改可写回执字段不影响已捕获上下文
        receipt.client_order_id = "mutated-receipt"
        assert receipt.context.client_order_id == original_cid
        # 覆盖参数重试被拒（无覆盖入口）；仅键调用被拒；直接传回执被拒
        n = len(cmd_requests(server, "place_order"))
        with pytest.raises(TypeError):
            await client.retry_place_order(receipt.context, price=3201.0, volume=3)
        with pytest.raises(TypeError):
            await client.retry_place_order("some-cid")
        with pytest.raises(TypeError):
            await client.retry_place_order(receipt)
        # 新造/复制/改键/换账户/改价上下文均被拒且零请求
        from dataclasses import replace

        valid = receipt.context
        bad_contexts = [
            RetryContext(
                account=valid.account, client_order_id="other-key", inst=valid.inst,
                direction=valid.direction, offset=valid.offset,
                order_type=valid.order_type, price=valid.price, volume=valid.volume,
            ),
            RetryContext(
                account=valid.account, client_order_id=valid.client_order_id,
                inst=valid.inst, direction=valid.direction, offset=valid.offset,
                order_type=valid.order_type, price=valid.price, volume=valid.volume,
            ),
            replace(valid, client_order_id="other-key"),
            replace(valid, account="acct2"),
            replace(valid, price=1.0),
        ]
        for bad in bad_contexts:
            with pytest.raises(TypeError):
                await client.retry_place_order(bad)
        assert len(cmd_requests(server, "place_order")) == n
        # vars(context) 改原对象字典：独立原值校验拦下，零 REST 请求（全请求数）
        for field, value in (("client_order_id", "vars-key"), ("account", "acct2"), ("price", 1.0)):
            fresh = await client.place_order(**_ORDER)
            payload = vars(fresh.context)
            payload[field] = value
            rest_before = len(server.rest_requests)
            with pytest.raises(TypeError):
                await client.retry_place_order(fresh.context)
            assert len(server.rest_requests) == rest_before
        # 确定拒绝不重试（只发一笔请求）
        before_rej = len(cmd_requests(server, "place_order"))
        server.place_order_script.append(
            {"ok": False, "error": {"code": "risk_rejected", "message": "[gate] 拒"}}
        )
        with pytest.raises(PlaceOrderError) as rej:
            await client.place_order(**_ORDER, client_order_id="reject-k")
        assert rej.value.code == "risk_rejected"
        assert len(cmd_requests(server, "place_order")) == before_rej + 1
        await client.close()


async def test_retry_context_survives_reconnect() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        receipt = await client.place_order(**_ORDER, client_order_id="reconnect-k1")
        await server.drop_connection()
        await wait_until(lambda: not client.consistent)
        await wait_until(lambda: client.consistent)
        retried = await client.retry_place_order(receipt.context)
        assert retried.deduped is True
        assert retried.order_ref == receipt.order_ref
        assert retried.context is receipt.context
        assert server._order_seq == 1 and len(server.idem_orders) == 1
        await client.close()


async def test_invalid_client_order_id_rejected_before_signing() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        for bad in (
            "", "   ", " lead", "trail ", "a b", "a\tb", "\u0085", "x" * 129,
            "中" * 43, 123, b"wire-K1", object(),
        ):
            before = len(server.rest_requests)
            with pytest.raises(ValueError):
                await client.place_order(**_ORDER, client_order_id=bad)  # type: ignore[arg-type]
            assert len(server.rest_requests) == before
        # 省略自动生成；显式 128 UTF-8 字节合法（128 ASCII / 42×中 + 2 ASCII）
        auto = await client.place_order(**_ORDER)
        assert auto.client_order_id
        ok = await client.place_order(**_ORDER, client_order_id="k" * 128)
        assert ok.client_order_id == "k" * 128
        ok_zh = await client.place_order(**_ORDER, client_order_id="中" * 42 + "ab")
        assert ok_zh.client_order_id == "中" * 42 + "ab"
        retried = await client.retry_place_order(ok.context)
        assert retried.client_order_id == "k" * 128
        await client.close()
    # 自动键生成器对含空白/超长/多字节 session 预清洗/截断/哈希并满足同样约束
    for session in ("desk one", "x" * 110, "中" * 43, "a\u0085b"):
        async with MockPQServer() as server:
            client = mk_client(server, session=session)
            await client.connect(["order:*"], resync_on_start=True)
            auto = await client.place_order(**_ORDER)
            cid = auto.client_order_id or ""
            assert 1 <= len(cid.encode("utf-8")) <= 128
            assert not any(ch in "\t\n\x0b\x0c\r \x85\u00a0\u3000" for ch in cid)
            assert cid.split("/")[-1] == "0001"
            retried = await client.retry_place_order(auto.context)
            assert retried.client_order_id == cid and retried.deduped is True
            await client.close()


async def test_str_enum_client_order_id_normalized_plain_str() -> None:
    from enum import Enum

    class Key(str, Enum):
        One = "wire-K1"
        Two = "wire-K2"

    class Weird(str):
        def __str__(self) -> str:
            return "OVERRIDE"

    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        # 受理后回执丢失 → 首查超时 → 上下文/查询/重试全用底层纯字符串 wire-K1
        server.lose_place_reply_once = True
        server.key_query_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "首查超时"}}
        )
        with pytest.raises(UnknownOutcome) as exc_info:
            await client.place_order(**_ORDER, client_order_id=Key.One)
        ctx = exc_info.value.context
        assert ctx is not None
        assert ctx.client_order_id == "wire-K1"
        assert type(ctx.client_order_id) is str
        assert exc_info.value.client_order_id == "wire-K1"
        q = cmd_requests(server, "get_order_by_client_id")
        assert len(q) == 1 and q[0]["body"]["params"]["client_order_id"] == "wire-K1"
        p = cmd_requests(server, "place_order")
        assert len(p) == 1 and p[0]["body"]["params"]["client_order_id"] == "wire-K1"
        retried = await client.retry_place_order(ctx)
        assert retried.client_order_id == "wire-K1" and type(retried.client_order_id) is str
        assert retried.deduped is True and retried.context is ctx
        assert server._order_seq == 1 and len(server.idem_orders) == 1
        assert {k[1] for k in server.idem_orders} == {"wire-K1"}
        assert all(
            r["body"]["params"]["client_order_id"] == "wire-K1"
            for r in cmd_requests(server, "place_order")
        )
        # 自定义 __str__ 的 str 子类也取底层字符串值
        weird = await client.place_order(**_ORDER, client_order_id=Weird("wire-W"))
        assert weird.client_order_id == "wire-W" and type(weird.client_order_id) is str
        # 直接对账回执路径同样全用纯 str（receipt / context / 回执重试 / 公开按键查询）
        server.lose_place_reply_once = True
        rec = await client.place_order(**_ORDER, client_order_id=Key.Two)
        assert rec.reconciled is True and rec.client_order_id == "wire-K2"
        assert type(rec.client_order_id) is str and type(rec.context.client_order_id) is str
        q2 = cmd_requests(server, "get_order_by_client_id")[-1]
        assert q2["body"]["params"]["client_order_id"] == "wire-K2" and type(q2["body"]["params"]["client_order_id"]) is str
        rec_retry = await client.retry_place_order(rec.context)
        assert rec_retry.deduped is True and rec_retry.client_order_id == "wire-K2"
        direct_q = await client.get_order_by_client_id(_ORDER["account"], Key.Two)
        assert direct_q["client_order_id"] == "wire-K2"
        assert cmd_requests(server, "get_order_by_client_id")[-1]["body"]["params"]["client_order_id"] == "wire-K2"
        assert server._order_seq == 3 and len(server.idem_orders) == 3
        await client.close()


def test_auto_key_seq_width_9999_to_10000_and_larger() -> None:
    gen = ClientOrderIdGenerator("x" * 110)
    gen._seq = itertools.count(9999)
    k9999, k10000 = gen.next_id(), gen.next_id()
    assert k9999.endswith("/9999") and k10000.endswith("/10000")
    for key in (k9999, k10000):
        assert 1 <= len(key.encode("utf-8")) <= 128
        assert PQClient._validate_client_order_id(key) == key
    gen._seq = itertools.count(10**19)  # 最大 20 位序号仍不超 128 字节
    kbig = gen.next_id()
    assert kbig.endswith(f"/{10**19}")
    assert len(kbig.encode("utf-8")) <= 128
    assert PQClient._validate_client_order_id(kbig) == kbig
    gen._seq = itertools.count(10**20)  # 超 20 位预留（21/22 位序号）也不超 128 字节且唯一
    k21, k21b = gen.next_id(), gen.next_id()
    assert k21.endswith(f"/{10**20}") and k21 != k21b
    assert 1 <= len(k21.encode("utf-8")) <= 128
    assert PQClient._validate_client_order_id(k21) == k21


async def test_auto_key_seq_9999_10000_client_place_and_retry() -> None:
    async with MockPQServer() as server:
        client = mk_client(server, session="x" * 110)
        await client.connect(["order:*"], resync_on_start=True)
        client._cid._seq = itertools.count(9999)
        first = await client.place_order(**_ORDER)
        second = await client.place_order(**_ORDER)
        assert first.client_order_id.endswith("/9999")
        assert second.client_order_id.endswith("/10000")
        for cid in (first.client_order_id, second.client_order_id):
            assert 1 <= len((cid or "").encode("utf-8")) <= 128
        for receipt in (first, second):
            retried = await client.retry_place_order(receipt.context)
            assert retried.client_order_id == receipt.client_order_id
            assert retried.deduped is True
        await client.close()


async def test_place_response_validation_and_known_state_classification() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        # ok=true,data={} 不得合成 accepted → 按键对账（无记录）→ 未知+原上下文
        server.place_order_script.append({"ok": True, "data": {}})
        with pytest.raises(UnknownOutcome) as miss:
            await client.place_order(**_ORDER, client_order_id="empty-data-k")
        assert miss.value.context is not None
        assert miss.value.context.client_order_id == "empty-data-k"
        # 成功响应异键不得改写重试键；对账行身份错配不得标 reconciled
        server.place_order_script.append({
            "ok": True,
            "data": {
                "accepted": True, "order_ref": "r-wrong", "state": "accepted",
                "source": "strategy:test", "client_order_id": "other-key",
            },
        })
        server.key_query_script.append({
            "ok": True,
            "data": {
                "account": "acct1", "client_order_id": "echo-k",
                "order_ref": "r-good", "state": "accepted", "source": "strategy:test",
            },
        })
        receipt = await client.place_order(**_ORDER, client_order_id="echo-k")
        assert receipt.reconciled is True and receipt.order_ref == "r-good"
        assert receipt.client_order_id == "echo-k"
        assert receipt.context.client_order_id == "echo-k"
        # 对账行身份错配（异账户/异键）不得 reconciled，抛未知并带原上下文
        server.place_order_script.append({
            "ok": False, "error": {"code": "timeout", "message": "超时"},
        })
        server.key_query_script.append({
            "ok": True,
            "data": {
                "account": "acct2", "client_order_id": "other-key",
                "order_ref": "r-other", "state": "submitted", "source": "strategy:test",
            },
        })
        with pytest.raises(UnknownOutcome) as mismatch:
            await client.place_order(**_ORDER, client_order_id="id-k")
        assert mismatch.value.context.client_order_id == "id-k"
        # 对账查到 rejected → 确定拒绝（PlaceOrderError），不是 UnknownOutcome
        server.place_order_script.append({
            "ok": False, "error": {"code": "timeout", "message": "超时"},
        })
        server.key_query_script.append({
            "ok": True,
            "data": {
                "account": "acct1", "client_order_id": "rej-query-k",
                "order_ref": "r-rej", "state": "rejected", "source": "strategy:test",
            },
        })
        with pytest.raises(PlaceOrderError) as qrej:
            await client.place_order(**_ORDER, client_order_id="rej-query-k")
        assert qrej.value.code == "rejected"
        assert not isinstance(qrej.value, UnknownOutcome)
        # 同键重放 deduped=true + state=rejected → 按拒绝抛出
        server.place_order_script.append({
            "ok": True,
            "data": {
                "accepted": True, "order_ref": "r-rej", "client_order_id": "replay-rej-k",
                "state": "rejected", "source": "strategy:test", "deduped": True,
            },
        })
        with pytest.raises(PlaceOrderError) as drej:
            await client.place_order(**_ORDER, client_order_id="replay-rej-k")
        assert drej.value.code == "rejected" and drej.value.details["deduped"] is True
        # 同键重放 deduped=true + state=unknown → 保留未知 + 原上下文
        server.place_order_script.append({
            "ok": True,
            "data": {
                "accepted": True, "order_ref": "r-unk", "client_order_id": "replay-unk-k",
                "state": "unknown", "source": "strategy:test", "deduped": True,
            },
        })
        with pytest.raises(UnknownOutcome) as dunk:
            await client.place_order(**_ORDER, client_order_id="replay-unk-k")
        assert dunk.value.client_order_id == "replay-unk-k"
        assert dunk.value.context.client_order_id == "replay-unk-k"
        assert dunk.value.context.account == "acct1"
        await client.close()


async def test_envelope_identity_and_error_shape_reconcile_or_unknown() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)

        def mutate_place(fn):
            def mut(rsp: dict, method: str, path: str, body: dict) -> dict:
                if method == "POST" and (body or {}).get("cmd") == "place_order":
                    fn(rsp)
                    server.rsp_mutator = None
                return rsp
            server.rsp_mutator = mut

        injections = [
            lambda r: r.update(v=9),
            lambda r: r.update(req_id="other-req"),
            lambda r: r.update(cmd="other-cmd"),
            lambda r: r.pop("type", None),
            lambda r: r.pop("v", None),
            lambda r: r.update({"ok": True}),  # 只剩 ok：同时清掉 data? 下一行构造
        ]
        # 先测 v/req_id/cmd/type 缺失（保留完整 data）→ 转按键对账并恢复受理
        for i, inj in enumerate(injections[:5]):
            cid = f"env-k{i}"
            q_before = len(cmd_requests(server, "get_order_by_client_id"))
            mutate_place(inj)
            receipt = await client.place_order(**_ORDER, client_order_id=cid)
            assert receipt.reconciled is True and receipt.client_order_id == cid
            assert len(cmd_requests(server, "get_order_by_client_id")) == q_before + 1
        # 只剩 ok + data（缺 v/type/req_id/cmd）→ 转对账
        def only_ok_data(r: dict) -> None:
            data = r.pop("data", {})
            r.clear()
            r.update(ok=True, data=data)
        q_before = len(cmd_requests(server, "get_order_by_client_id"))
        mutate_place(only_ok_data)
        r = await client.place_order(**_ORDER, client_order_id="env-only-ok")
        assert r.reconciled is True and r.client_order_id == "env-only-ok"
        assert len(cmd_requests(server, "get_order_by_client_id")) == q_before + 1
        # 异 req_id 的 malformed 拒绝 / 缺 error.message / 匹配拒绝却带 data:null
        # （schema data 仅 object，null 非合法）→ 均不得误判确定拒绝，转原键对账
        for i, mk_bad in enumerate((
            lambda r: r.update({"ok": False, "error": {"code": "malformed", "message": "参数非法"},
                                "req_id": "other-req"}),
            lambda r: r.update({"ok": False, "error": {"code": "malformed"}}),
            lambda r: r.update({"ok": False, "error": {"code": "malformed", "message": "参数非法"},
                                "data": None}),
            # envelope.rsp.json data 仅 type:object（null 不符）且失败互斥不得带 data：
            # 即便 code 是 risk_rejected 带 data:null 也按无效信封转原键对账而非确定拒绝
            lambda r: r.update({"ok": False, "error": {"code": "risk_rejected", "message": "风控拒"},
                                "data": None}),
        )):
            cid = f"env-bad{i}"
            q_before = len(cmd_requests(server, "get_order_by_client_id"))

            def apply_bad(r: dict, mk_bad=mk_bad) -> None:
                err = r.get("error") or {}
                r.pop("data", None)
                mk_bad(r)
                if "message" in (r.get("error") or {}):
                    r["error"]["message"] = err.get("message") or "参数非法"
            mutate_place(apply_bad)
            receipt = await client.place_order(**_ORDER, client_order_id=cid)
            assert receipt.reconciled is True and receipt.client_order_id == cid
            assert len(cmd_requests(server, "get_order_by_client_id")) == q_before + 1
        # 成功信封携带 error:null 也违 schema（error 仅 object/省略）→ 转对账
        q_before = len(cmd_requests(server, "get_order_by_client_id"))
        mutate_place(lambda r: r.update({"error": None}))
        r_err_null = await client.place_order(**_ORDER, client_order_id="env-ok-err-null")
        assert r_err_null.reconciled is True
        assert len(cmd_requests(server, "get_order_by_client_id")) == q_before + 1
        # 完整匹配的业务 malformed 拒绝保留原语义（不查键）
        def matching_malformed(r: dict) -> None:
            r.pop("data", None)
            r.update(ok=False, error={"code": "malformed", "message": "参数非法"})
        q_before = len(cmd_requests(server, "get_order_by_client_id"))
        mutate_place(matching_malformed)
        with pytest.raises(PlaceOrderError) as mal:
            await client.place_order(**_ORDER, client_order_id="env-match-mal")
        assert mal.value.code == "malformed"
        assert len(cmd_requests(server, "get_order_by_client_id")) == q_before
        # 非订单调用（error + data:null）同样按无效信封 malformed
        def non_order_data_null(rsp: dict, method: str, path: str, body: dict) -> dict:
            if method == "POST" and (body or {}).get("cmd") == "get_orders":
                rsp.clear()
                rsp.update({
                    "v": 1, "type": "rsp", "req_id": body["req_id"], "cmd": "get_orders",
                    "ok": False, "error": {"code": "forbidden", "message": "x"}, "data": None,
                })
                server.rsp_mutator = None
            return rsp
        server.rsp_mutator = non_order_data_null
        with pytest.raises(CommandError) as cd:
            await client._rest_cmd("get_orders", {"account": "acct1"})
        assert cd.value.code == "malformed"
        # 查询响应异 req_id → 对账证据无效 → 带原上下文 UnknownOutcome
        server.place_order_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "超时"}}
        )

        def bad_query(rsp: dict, method: str, path: str, body: dict) -> dict:
            if method == "POST" and (body or {}).get("cmd") == "get_order_by_client_id":
                rsp["req_id"] = "other-query-req"
                server.rsp_mutator = None
            return rsp
        server.rsp_mutator = bad_query
        with pytest.raises(UnknownOutcome) as badq:
            await client.place_order(**_ORDER, client_order_id="env-query-req")
        assert badq.value.context.client_order_id == "env-query-req"
        # 查询行 state 为数组 → 协议错误 → 带原上下文 UnknownOutcome
        server.place_order_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "超时"}}
        )
        server.key_query_script.append({
            "ok": True,
            "data": {
                "account": "acct1", "client_order_id": "env-arr",
                "order_ref": "r-arr", "state": ["accepted"], "source": "strategy:test",
            },
        })
        with pytest.raises(UnknownOutcome) as arr:
            await client.place_order(**_ORDER, client_order_id="env-arr")
        assert arr.value.context.client_order_id == "env-arr"
        # 发单后坏 gzip 响应体（httpx.DecodingError）：已受理，转对账；查询失败带原上下文
        order_before = server._order_seq
        query_before = len(cmd_requests(server, "get_order_by_client_id"))
        server.gzip_corrupt_next_place_response = True
        server.key_query_script.append(
            {"ok": False, "error": {"code": "timeout", "message": "首次查询不可用"}}
        )
        with pytest.raises(UnknownOutcome) as gz:
            await client.place_order(**_ORDER, client_order_id="env-gzip")
        assert gz.value.context.client_order_id == "env-gzip"
        assert server._order_seq == order_before + 1
        assert len(cmd_requests(server, "get_order_by_client_id")) == query_before + 1
        await client.close()


async def test_post_send_truncated_response_reconciles_not_malformed() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        # 首单已登记后回包截断：不得判 malformed 无上下文；转按键对账
        server.truncate_next_place_response = True
        server.key_query_script.append({
            "ok": False, "error": {"code": "timeout", "message": "首次查询不可用"},
        })
        with pytest.raises(UnknownOutcome) as err:
            await client.place_order(**_ORDER, client_order_id="trunc-k1")
        assert err.value.context is not None
        assert err.value.context.client_order_id == "trunc-k1"
        assert server._order_seq == 1
        assert len(cmd_requests(server, "place_order")) == 1
        assert len(cmd_requests(server, "get_order_by_client_id")) == 1
        # 对账可用后返回受理
        server.truncate_next_place_response = True
        server.key_query_script.append({
            "ok": True,
            "data": {
                "account": "acct1", "client_order_id": "trunc-k2",
                "order_ref": "acct1/20261220/000002", "state": "accepted",
                "source": "strategy:test-admin",
            },
        })
        receipt = await client.place_order(**_ORDER, client_order_id="trunc-k2")
        assert receipt.reconciled is True and receipt.client_order_id == "trunc-k2"
        # 有效业务信封的 malformed 拒绝语义保留（不转对账）
        before_q = len(cmd_requests(server, "get_order_by_client_id"))
        server.place_order_script.append({
            "ok": False, "error": {"code": "malformed", "message": "参数非法"},
        })
        with pytest.raises(PlaceOrderError) as mal:
            await client.place_order(**_ORDER, client_order_id="bad-param-k")
        assert mal.value.code == "malformed"
        assert len(cmd_requests(server, "get_order_by_client_id")) == before_q
        await client.close()


async def test_place_receipt_additive_defaults_and_retry_market() -> None:
    r = PlaceReceipt(
        order_ref="r", client_order_id="cid", state="accepted", source="s"
    )
    assert r.account is None and r.price is None
    with pytest.raises(ValueError):
        _ = r.context
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        market = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="sell",
            offset="open",
            order_type="market",
            price=None,
            volume=1,
        )
        await client.retry_place_order(market.context)
        sent = cmd_requests(server, "place_order")[-1]["body"]["params"]
        assert sent["order_type"] == "market" and sent["price"] == 0.0
        await client.close()



async def test_cancel_order_explicit_account_and_req_id_unique() -> None:
    async with MockPQServer() as server:
        server.orders = [make_order("acct1", "ord-1")]
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        res = await client.cancel_order("acct1", "ord-1")
        assert res["cancelled"] == "ord-1"
        sent = cmd_requests(server, "cancel_order")[-1]["body"]
        assert sent["params"] == {"account": "acct1", "order_id": "ord-1"}

        await client._rest_cmd("get_orders", {"account": "acct1"})
        await client._rest_cmd("get_orders", {"account": "acct1"})
        reqs = cmd_requests(server, "get_orders")
        ids = [r["body"]["req_id"] for r in reqs]
        assert len(ids) >= 2 and ids[-1] != ids[-2]
        assert all(i for i in ids[-2:])
        await client.close()



async def test_generic_request_removed_and_internal_ws_ping() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=True)
        assert not hasattr(client, "request")
        n_rest = len(server.rest_requests)
        pong = await client._ws_request("ping", {})
        assert pong["pong"] is True
        assert server.received_frames[-1]["cmd"] == "ping"
        assert len(server.rest_requests) == n_rest
        await client.close()


async def test_subscribe_unsubscribe_internal_ws() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        n_rest = len(server.rest_requests)
        rsp = await client.subscribe(["fut.tick:rb2705.SHFE", "order:*"], channel="md:ctp:default")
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
        await client.subscribe(["fut.tick:rb2705.SHFE"], channel="md:ctp:default")
        await client.unsubscribe(["fut.tick:rb2705.SHFE"])
        assert server.unsubscribe_records[-1]["topics"] == ["fut.tick:rb2705.SHFE"]
        await client.close()



async def test_rest_get_401_403_non2xx_and_envelope_error() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        # 具名 get_funds 触发内部 GET：401/403 → GateDenied，500 → CommandError(http_500)
        server.rest_status["/api/v1/funds"] = 401
        with pytest.raises(GateDenied) as e401:
            await client.get_funds("acct1")
        assert e401.value.code == "unauthorized" and e401.value.message
        server.rest_status["/api/v1/funds"] = 403
        with pytest.raises(GateDenied) as e403:
            await client.get_funds("acct1")
        assert e403.value.code == "forbidden" and e403.value.message
        server.rest_status["/api/v1/funds"] = 500
        with pytest.raises(CommandError) as e500:
            await client.get_funds("acct1")
        assert e500.value.code == "http_500"
        server.rest_status.pop("/api/v1/funds")
        server.rest_get_script["/api/v1/funds"] = [
            {"ok": False, "error": {
                "code": "meta_missing", "message": "缺元数据",
                "details": {"op": "get_accounts"}, "suggestion": "补元数据",
            }}
        ]
        with pytest.raises(CommandError) as ebody:
            await client.get_funds("acct1")
        assert ebody.value.code == "meta_missing" and ebody.value.message == "缺元数据"
        assert ebody.value.details == {"op": "get_accounts"}
        assert ebody.value.suggestion == "补元数据"
        # 内部传输 params 透传 + 严格信封（非 dict data 不静默降级为 {}）
        await client._rest_get("/api/v1/orders", {"account": "acct1", "status": "submitted"})
        assert server.rest_requests[-1]["params"] == {
            "account": "acct1",
            "status": "submitted",
        }
        server.rest_get_script["/api/v1/orders"] = [{"ok": True, "data": []}]
        with pytest.raises(CommandError) as eenv:
            await client._rest_get("/api/v1/orders")
        assert eenv.value.code == "malformed"
        server.rest_get_script["/api/v1/orders"] = [{"ok": True, "data": {"orders": "not-a-list"}}]
        with pytest.raises(ProtocolError):
            await client.get_orders("acct1")
        await client.close()



async def test_get_orders_source_filter_additive() -> None:
    async with MockPQServer() as server:
        server.orders = [
            make_order("acct1", "o1", source="strategy:strat-b"),
            make_order("acct1", "o2", source="strategy:strat-c"),
            make_order("acct2", "o3", source="strategy:strat-b"),
        ]
        client = mk_client(server)
        rows = await client.get_orders("acct1", "submitted", "strategy:strat-b")
        assert [r["order_id"] for r in rows] == ["o1"]
        assert server.rest_requests[-1]["params"] == {
            "account": "acct1",
            "status": "submitted",
            "source": "strategy:strat-b",
        }
        rows_default = await client.get_orders("acct1", "submitted")
        assert [r["order_id"] for r in rows_default] == ["o1", "o2"]
        assert "source" not in server.rest_requests[-1]["params"]
        # 合法零行列表：ok=true + orders:[]（+ 服务端 note）不抛异常
        assert await client.get_orders("acct1", None, "strategy:nope") == []
        await client.close()



async def test_rest_cmd_error_classes() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        server.rest_status["cmd:get_orders"] = 403
        with pytest.raises(GateDenied) as e403:
            await client._rest_cmd("get_orders", {"account": "acct1"})
        assert e403.value.code == "forbidden"
        server.rest_status.pop("cmd:get_orders")
        server.rest_cmd_script["get_orders"] = [
            {"ok": False, "error": {"code": "rate_limited", "message": "慢点"}}
        ]
        with pytest.raises(CommandError) as ec:
            await client._rest_cmd("get_orders", {"account": "acct1"})
        assert type(ec.value) is CommandError
        assert ec.value.code == "rate_limited" and ec.value.cmd == "get_orders"
        server.rest_cmd_script["place_order"] = [
            {"ok": False, "error": {"code": "risk_rejected", "message": "[gate] 拒"}}
        ]
        with pytest.raises(PlaceOrderError) as ep:
            await client._rest_cmd("place_order", {"account": "acct1"})
        assert ep.value.code == "risk_rejected"
        assert isinstance(ep.value, CommandError)
        await client.close()



async def test_query_wrappers_cover_server_surface() -> None:
    async with MockPQServer() as server:
        server.accounts = [make_account_view("acct1", available=1.0)]
        server.positions = [make_position_row("acct1")]
        server.position_details = [make_position_detail("acct1")]
        server.orders = [make_order("acct1", "ord-1")]
        server.trades = [make_trade("acct1", "t-1")]
        server.instruments = [make_account_instrument()]
        server.quotes = [{"symbol": "rb2705.SHFE", "last": 3200.0}]
        server.bars = [{"ts": 1, "close": 3200.0}]
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        assert await client.get_accounts("acct1") == server.accounts
        assert await client.get_funds("acct1") == server.accounts
        assert server.rest_requests[-1]["params"] == {"account": "acct1"}
        assert await client.get_positions("acct1") == server.positions
        assert await client.get_position_details("acct1") == server.position_details
        assert await client.get_orders("acct1", "submitted") == server.orders
        assert await client.get_trades("acct1") == server.trades
        inst_rows = await client.get_account_instruments("acct1", "ctp")
        assert inst_rows == server.instruments and isinstance(inst_rows, list)
        assert server.rest_requests[-1]["params"] == {"channel": "ctp", "account": "acct1"}
        assert (await client.get_order("acct1", "ord-1"))["inst"] == "rb2705.SHFE"
        assert len(cmd_requests(server, "get_order")) == 1
        assert cmd_requests(server, "get_order")[-1]["body"]["params"] == {
            "account": "acct1", "order_id": "ord-1",
        }
        with pytest.raises(CommandError) as em:
            await client.get_order("acct1", "missing")
        assert em.value.code == "empty" and em.value.cmd == "get_order"
        assert len(cmd_requests(server, "get_order")) == 2
        assert (await client.get_snapshots(["rb2705.SHFE"], channel="md:ctp:default"))["snapshots"][0]["last"] == 3200.0
        kl = await client.get_bars("rb2705.SHFE", "M5", channel="md:ctp:default", limit=50)
        assert kl["bars"]
        assert kl["actual_end_ts"] == 1
        assert kl["meta"]["gaps"] == [] and kl["meta"]["actual_end_ts"] == 1
        assert cmd_requests(server, "get_bars")[-1]["body"]["params"] == {
            "symbol": "rb2705.SHFE",
            "period": "M5",
            "limit": 50,
            "channel": "md:ctp:default",
        }
        assert not any(r["path"] in ("/api/v1/kline", "/api/v1/quote") for r in server.rest_requests)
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
        await client.connect(["order:*"], resync_on_start=True)
        assert client.consistent is True
        n = len(cmd_requests(server, "place_order"))
        client._set_consistent(False)
        with pytest.raises(InconsistentStateError):
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                price=3200.0,
                volume=1,
            )
        assert len(cmd_requests(server, "place_order")) == n
        client._set_consistent(True)
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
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
        await client.connect(["order:*"], resync_on_start=True)
        assert client.consistent is False
        assert snaps and snaps[-1]["partial"] is True
        assert snaps[-1]["failed"] == ["positions"]
        assert "positions" in snaps[-1]["errors"]
        with pytest.raises(InconsistentStateError):
            await client.place_order(
                account="acct1",
                inst="rb2705.SHFE",
                direction="buy",
                offset="open",
                price=3200.0,
                volume=1,
            )
        assert cmd_requests(server, "place_order") == []
        # REST 恢复后重新校准成功 → 放行
        server.rest_status.pop("/api/v1/positions")
        snap = await client.resync("acct1", reason="manual")
        assert snap["partial"] is False and snap["failed"] == []
        assert client.consistent is True
        receipt = await client.place_order(
            account="acct1",
            inst="rb2705.SHFE",
            direction="buy",
            offset="open",
            price=3200.0,
            volume=1,
        )
        assert receipt.state == "accepted"
        await client.close()


async def test_resync_all_three_paths_fail_keeps_inconsistent() -> None:
    async with MockPQServer() as server:
        for path in ("/api/v1/funds", "/api/v1/positions", "/api/v1/orders"):
            server.rest_status[path] = 503
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        assert client.consistent is False
        snap = await client.resync("acct1", reason="manual")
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
        await client.connect(["fut.tick:*"], resync_on_start=True, channel="md:ctp:default")
        assert client.consistent is True
        assert len(snaps) == 1 and snaps[-1]["reason"] == "startup"
        assert [r["path"] for r in server.rest_requests if r["method"] == "GET"] == [
            "/api/v1/funds", "/api/v1/positions", "/api/v1/orders"
        ]
        await client.close()
    async with MockPQServer() as server:
        client = mk_client(server)
        snaps = []
        client.add_resync_handler(lambda s: snaps.append(s) or asyncio.sleep(0))
        server.next_gap = {"advice": "none"}
        await client.connect(["fut.tick:*"], resync_on_start=False, channel="md:ctp:default")
        assert client.consistent is True
        assert snaps == []
        assert server.rest_requests == []
        await client.close()


async def test_full_resync_and_unknown_gap_advice(monkeypatch) -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        snaps: list[dict] = []
        client.add_resync_handler(lambda s: snaps.append(s) or asyncio.sleep(0))
        await client.connect(["fut.tick:*"], resync_on_start=True, channel="md:ctp:default")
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
        await client.connect(["fut.tick:*"], resync_on_start=True, channel="md:ctp:default")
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
        await client.connect(["fut.tick:*"], resync_on_start=True, channel="md:ctp:default")
        await wait_until(lambda: len(server.subscribe_records) >= 2, timeout=8)
        assert any("静默" in r.getMessage() for r in caplog.records)
        await client.close()
    async with MockPQServer() as server:
        client = mk_client(server, ping_timeout=0)
        await client.connect(["fut.tick:*"], resync_on_start=True, channel="md:ctp:default")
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
        await client.connect(["fut.tick:*"], resync_on_start=True, channel="md:ctp:default")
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
        await client.connect(["fut.tick:*"], resync_on_start=True, channel="md:ctp:default")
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


async def test_key_query_is_account_scoped_and_cross_account_rejected() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=True)
        receipt = await client.place_order(**_ORDER, client_order_id="acct-scope-k1")
        own = await client.get_order_by_client_id("acct1", "acct-scope-k1")
        assert own["order_ref"] == receipt.order_ref
        assert cmd_requests(server, "get_order_by_client_id")[-1]["body"]["params"]["account"] == "acct1"
        with pytest.raises(CommandError) as wrong:
            await client.get_order_by_client_id("acct2", "acct-scope-k1")
        assert wrong.value.code == "empty"
        assert cmd_requests(server, "get_order_by_client_id")[-1]["body"]["params"] == {
            "account": "acct2", "client_order_id": "acct-scope-k1",
        }
        await client.close()


async def test_client_trading_sugar_and_close_helpers_removed() -> None:
    """W-6：糖衣、客户端平仓/flatten 与手传票退出公开面；票内部自动签发。"""
    for name in ("futures_order", "stock_order", "close_position", "flatten_all"):
        assert not hasattr(PQClient, name), f"PQClient 仍暴露 {name}"
    sig = inspect.signature(PQClient.place_order)
    assert "sync_ticket" not in sig.parameters
    assert sig.parameters["offset"].default is inspect.Parameter.empty
    sig_retry = inspect.signature(PQClient.retry_place_order)
    assert list(sig_retry.parameters) == ["self", "context"]
    assert sig_retry.parameters["context"].annotation in ("RetryContext",) or str(
        sig_retry.parameters["context"].annotation
    ).endswith("RetryContext")



def test_w7_removed_public_surface() -> None:
    removed = (
        "request", "rest_get", "rest_cmd",
        "create_token", "get_tokens", "update_token", "get_token_secret", "revoke_token", "delete_token",
        "get_strategies", "sync_init", "sync_confirm", "get_security_list", "start",
        "futures_order", "stock_order", "close_position", "flatten_all", "kline", "quote",
    )
    client = PQClient(ClientConfig(ws_url="ws://127.0.0.1:1/ws"))
    for name in removed:
        assert not hasattr(PQClient, name), f"PQClient 仍暴露 {name}"
        assert not hasattr(client, name), f"client 仍暴露 {name}"
    for present in ("connect", "discover", "get_instruments", "get_funds", "resync",
                    "cancel_order", "get_order", "get_orders", "_rest_get", "_rest_cmd"):
        assert hasattr(PQClient, present), f"具名/内部操作缺失 {present}"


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


async def test_hello_empty_params_and_filter_passthrough_reconnect() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(
            ["order:*"],
            {"account": ["acct1"], "asset": ["fut"], "kind": ["order", "trade"]},
        )
        assert server.hello_seen[-1] == {}
        rec = server.subscribe_records[-1]
        assert rec.filter == {
            "account": ["acct1"],
            "asset": ["fut"],
            "kind": ["order", "trade"],
        }
        # 换 filter 必须重订阅（整体替换）；省略 filter = 不约束
        await client.subscribe(["fut.tick:*"], {"account": ["set2"]}, channel="md:ctp:default")
        assert server.subscribe_records[-1].filter == {"account": ["set2"]}
        await client.subscribe(["fut.tick:*"], channel="md:ctp:default")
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
        assert server.hello_seen[-1] == {}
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



async def test_rest_requests_carry_bearer_and_missing_token_gets_401() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        await client.get_accounts("acct1")
        await client.get_orders("acct1")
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
            await bare.get_accounts("acct1")
        assert e.value.code == "unauthorized"
        await bare.close()


# ------------------------------------------------------------ S4 统一门面（A股行情 / 能力发现）

async def test_s4_new_methods_request_shapes() -> None:
    """七方法请求形状：cmd 名、params 键、channel 恒带解析值；均走 POST /api/v1/cmd。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)

        d = await client.ensure_md_subscribed(["600519.SH"], channel="md:stock-local1:default", source="auto")
        assert d["symbols"] == ["600519.SH"]
        assert cmd_requests(server, "md_subscribe")[-1]["body"]["params"] == {
            "symbols": ["600519.SH"], "channel": "md:stock-local1:default", "source": "auto",
        }
        await client.ensure_md_subscribed(["600519.SH"], channel="md:stock-local2:default")
        assert cmd_requests(server, "md_subscribe")[-1]["body"]["params"] == {
            "symbols": ["600519.SH"], "channel": "md:stock-local2:default",
        }
        assert cmd_requests(server, "get_channel_caps") == []  # 忠实直发，不预检 caps

        # 零历史行 → empty（CommandError），不再 ok 空页 + meta.note
        with pytest.raises(CommandError) as em:
            await client.get_bars("600519.SH", channel="md:stock-local1:default")
        assert em.value.code == "empty"
        assert em.value.details["reason"] == "no_data"
        server.bars = [{"ts": 1765500000000, "close": 1500.0, "extra": {"hq_bucket": "server"}}]
        d = await client.get_bars("600519.SH", channel="md:stock-local1:default")
        assert d["bars"][0]["extra"]["hq_bucket"] == "server"
        assert d["meta"]["source"] == "memory"
        assert cmd_requests(server, "get_bars")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "period": "D1", "channel": "md:stock-local1:default",
        }
        await client.get_bars(
            "600519.SH", "M5", channel="md:stock-local2:default",
            limit=10, begin_date=1, end_date=2,
        )
        assert cmd_requests(server, "get_bars")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "period": "M5", "channel": "md:stock-local2:default",
            "limit": 10, "begin_date": 1, "end_date": 2,
        }
        with pytest.raises(ValueError):
            await client.get_bars("600519.SH", channel="md:stock-local1:default", limit=0)
        with pytest.raises(TypeError):
            await client.get_bars("600519.SH", channel="md:stock-local1:default", source="auto")
        with pytest.raises(ValueError):
            await client.get_bars("600519.SH", channel="md:stock-local1:default", begin_date=2000, end_date=1000)
        server.quotes = [{"symbol": "600519.SH", "last": 1500.0}]
        d = await client.get_snapshots(["600519.SH"], channel="md:stock-local1:default")
        assert d["snapshots"][0]["last"] == 1500.0
        assert cmd_requests(server, "get_snapshots")[-1]["body"]["params"] == {
            "symbols": ["600519.SH"], "channel": "md:stock-local1:default",
        }
        with pytest.raises(TypeError):
            await client.get_snapshots(["600519.SH"], channel="md:stock-local1:default", source="auto")

        d = await client.get_instruments(
            channel="md:stock-local1:default",
            market="SH", kind="stock", q="600", limit=5, offset=1
        )
        assert d["securities"][0]["symbol"] == "600519.SH"
        assert cmd_requests(server, "get_security_list")[-1]["body"]["params"] == {
            "channel": "md:stock-local1:default",
            "market": "SH", "kind": "stock", "q": "600", "limit": 5, "offset": 1,
        }
        await client.get_instruments(channel="md:stock-local1:default")
        assert cmd_requests(server, "get_security_list")[-1]["body"]["params"] == {
            "channel": "md:stock-local1:default",
        }

        d = await client.get_f10("600519.SH", channel="md:stock-local1:default", section="公司概况")
        assert d["text"] == "F10 正文"
        assert cmd_requests(server, "get_f10")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "channel": "md:stock-local1:default", "section": "公司概况",
        }
        d = await client.get_f10("600519.SH", channel="md:stock-local2:default")
        assert "sections" in d and "section" not in d
        assert cmd_requests(server, "get_f10")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "channel": "md:stock-local2:default",
        }

        d = await client.get_finance("600519.SH", channel="md:stock-local1:default")
        assert d["reports"] == []
        assert cmd_requests(server, "get_finance")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "channel": "md:stock-local1:default",
        }
        await client.get_finance("600519.SH", channel="md:stock-local2:default")
        assert cmd_requests(server, "get_finance")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "channel": "md:stock-local2:default",
        }

        d = await client.get_xdxr("600519.SH", channel="md:stock-local1:default")
        assert d["events"] == []
        assert cmd_requests(server, "get_xdxr")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "channel": "md:stock-local1:default",
        }

        d = await client.get_channel_caps(channel="md:stock-local1:default")
        assert d["channels"][0]["id"] == "md:stock1:default"
        assert d["channels"][0]["gateway"] == "stock-local1:default"
        assert cmd_requests(server, "get_channel_caps")[-1]["body"]["params"] == {
            "channel": "md:stock-local1:default",
        }
        await client.close()


async def test_get_detail_wrapper_and_error_passthrough() -> None:
    """get_detail：参数拼装、channel 必填、Unsupported 透传 details、Empty 透传；老 server 未知命令透传 malformed。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)

        d = await client.get_detail("600519.SH", channel="md:qmt:default")
        assert d["ticks"][0]["ts"] == 1765500000000
        assert d["decoded"] == {"snapshots": 1, "unknown": 0, "malformed": 0}
        assert cmd_requests(server, "get_detail")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "kind": "tick", "channel": "md:qmt:default",
        }
        await client.get_detail(
            "600519.SH", "tick", channel="md:qmt:default",
            begin_ts=1, end_ts=2, limit=100,
        )
        assert cmd_requests(server, "get_detail")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "kind": "tick", "channel": "md:qmt:default",
            "begin_ts": 1, "end_ts": 2, "limit": 100,
        }
        await client.get_detail("600519.SH", channel="md:qmt:default", limit=0)  # 0 = 服务端缺省 1000
        assert cmd_requests(server, "get_detail")[-1]["body"]["params"]["limit"] == 0
        with pytest.raises(ValueError):
            await client.get_detail("600519.SH", channel="md:qmt:default", limit=-1)
        with pytest.raises(ValueError):
            await client.get_detail("600519.SH", channel="md:qmt:default", begin_ts=-1)
        with pytest.raises(ValueError):
            await client.get_detail("600519.SH", channel="md:qmt:default", begin_ts=5, end_ts=1)

        # 非 tick kind：服务端 Unsupported + details.supported_kinds 透传
        server.rest_cmd_script["get_detail"] = [{
            "ok": False,
            "error": {
                "code": "unsupported",
                "message": '通道 md:stock4:default 不支持 get_detail kind="minute"',
                "suggestion": "支持的 kind: tick",
                "details": {
                    "channel": "md:stock4:default", "op": "get_detail", "kind": "minute",
                    "doc_ref": "resources/channel_ops_doc.json#get_detail",
                    "supported_kinds": ["tick"], "symbol": "600519.SH",
                },
            },
        }]
        with pytest.raises(UnsupportedFeature) as exc:
            await client.get_detail("600519.SH", "minute", channel="md:qmt:default")
        assert exc.value.code == "unsupported"
        assert exc.value.suggestion == "支持的 kind: tick"
        assert exc.value.details["supported_kinds"] == ["tick"]
        assert exc.value.details["kind"] == "minute"
        assert str(exc.value).count("[unsupported]") == 1
        assert exc.value.details["doc_ref"].endswith("#get_detail")

        # 区间无 tick：Empty + details(reason=no_data) 按普通 CommandError 透传
        server.rest_cmd_script["get_detail"] = [{
            "ok": False,
            "error": {
                "code": "empty", "message": "区间无 tick",
                "details": {
                    "channel": "md:qmt:default", "op": "get_detail", "reason": "no_data",
                },
            },
        }]
        with pytest.raises(CommandError) as exc2:
            await client.get_detail("600519.SH", channel="md:qmt:default")
        assert not isinstance(exc2.value, UnsupportedFeature)
        assert exc2.value.code == "empty"
        assert exc2.value.details == {
            "channel": "md:qmt:default", "op": "get_detail", "reason": "no_data",
        }
        await client.close()

    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        before = len(cmd_requests(server))
        with pytest.raises(ChannelRequiredError):
            await client.get_detail("600519.SH")
        for bad in ("", "   "):
            with pytest.raises(ChannelRequiredError):
                await client.get_detail("600519.SH", channel=bad)
        assert len(cmd_requests(server)) == before
        await client.close()

    async with MockPQServer() as server:
        server.old_server = True
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        with pytest.raises(CommandError) as exc3:
            await client.get_detail("600519.SH", channel="md:qmt:default")
        assert exc3.value.code == "malformed" and "未知命令" in exc3.value.message
        assert not isinstance(exc3.value, UnsupportedFeature)
        await client.close()


async def test_channel_required_and_default_resolution() -> None:
    """无参/空白→ChannelRequiredError 且零命令；显式参数唯一来源；caps 无参不套默认。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        before = len(cmd_requests(server))
        for call in (
            client.ensure_md_subscribed(["600519.SH"]),
            client.get_bars("600519.SH"),
            client.get_instruments(),
            client.get_f10("600519.SH"),
            client.get_finance("600519.SH"),
            client.get_xdxr("600519.SH"),
        ):
            with pytest.raises(ChannelRequiredError) as exc:
                await call
            assert "md:stock-local1:default" in str(exc.value)
            assert not isinstance(exc.value, CommandError)
        assert len(cmd_requests(server)) == before  # 零命令发出
        for call in (
            client.ensure_md_subscribed(["600519.SH"], channel="   "),
            client.get_bars("600519.SH", channel="   "),
            client.get_finance("600519.SH", channel="   "),
        ):
            with pytest.raises(ChannelRequiredError):
                await call
        assert len(cmd_requests(server)) == before

        assert "default_channel" not in ClientConfig.__dataclass_fields__
        assert not hasattr(client, "default_channel")
        await client.get_finance("600519.SH", channel="md:stock-local1:default")
        assert cmd_requests(server, "get_finance")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "channel": "md:stock-local1:default",
        }
        await client.get_xdxr("600519.SH", channel="md:stock-local2:default")
        assert cmd_requests(server, "get_xdxr")[-1]["body"]["params"] == {
            "symbol": "600519.SH", "channel": "md:stock-local2:default",
        }
        # caps 无参列举全部、不套默认；显式空白本地拒且零命令
        caps = await client.get_channel_caps()
        assert cmd_requests(server, "get_channel_caps")[-1]["body"]["params"] == {}
        assert len(caps["channels"]) == 1
        n = len(cmd_requests(server, "get_channel_caps"))
        for bad in ("", "   "):
            with pytest.raises(ChannelRequiredError):
                await client.get_channel_caps(channel=bad)
        assert len(cmd_requests(server, "get_channel_caps")) == n
        await client.close()



async def test_s4_caps_passthrough_and_old_server() -> None:
    """caps 忠实直通（无缓存）；unsupported 透传；老 server 未知命令按 malformed 原样透传（不冒充 UnsupportedFeature）。"""
    async with MockPQServer() as server:
        server.caps_rows.append(
            {
                "gateway": "stock-local2:push", "id": "md:stock-local2:push", "channel": "push", "type": "stock-local2",
                "connected": False, "domains": ["market_data"], "commands": ["md_subscribe"],
            }
        )
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        before = len(cmd_requests(server, "get_channel_caps"))
        caps = await client.get_channel_caps()
        assert len(caps["channels"]) == 2
        assert len(cmd_requests(server, "get_channel_caps")) == before + 1
        assert await client.get_channel_caps() == caps
        assert len(cmd_requests(server, "get_channel_caps")) == before + 2
        server.caps_rows = server.caps_rows[:1]
        assert len((await client.get_channel_caps())["channels"]) == 1
        assert len(cmd_requests(server, "get_channel_caps")) == before + 3
        await client.get_channel_caps(channel="md:stock-local2:push")
        assert len(cmd_requests(server, "get_channel_caps")) == before + 4

        server.unsupported_cmds.add("get_f10")
        with pytest.raises(UnsupportedFeature) as exc:
            await client.get_f10("600519.SH", channel="md:stock-local2:push")
        assert exc.value.code == "unsupported"
        assert exc.value.message == '通道 "md:stock-local2:push" 不支持 get_f10'
        assert str(exc.value).count("[unsupported]") == 1
        assert isinstance(exc.value, CommandError)
        await client.close()

    async with MockPQServer() as server:
        server.old_server = True
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        for call in (
            client.get_bars("600519.SH", channel="md:stock-local1:default"),
            client.get_snapshots(["600519.SH"], channel="md:stock-local1:default"),
            client.get_instruments(channel="md:stock-local1:default"),
            client.get_f10("600519.SH", channel="md:stock-local1:default"),
            client.get_finance("600519.SH", channel="md:stock-local1:default"),
            client.get_xdxr("600519.SH", channel="md:stock-local1:default"),
            client.get_channel_caps(),
            client.ensure_md_subscribed(["600519.SH"], channel="md:stock-local1:default"),
        ):
            with pytest.raises(CommandError) as exc:
                await call
            assert exc.value.code == "malformed"
            assert "未知命令" in exc.value.message
            assert not isinstance(exc.value, UnsupportedFeature)
        assert await client.get_orders("acct1") == []
        with pytest.raises(CommandError) as ed:
            await client.discover()
        assert not isinstance(ed.value, UnsupportedFeature)
        await client.close()


async def test_md_s1_short_id_and_vocabulary_passthrough() -> None:
    """MD-S1：短三段出参、get_snapshots/commands 派生词表、单 [code] 词头、旧入参兼容均原样透传。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        row = (await client.get_channel_caps())["channels"][0]
        assert row["id"] == "md:stock1:default"
        assert "get_snapshots" in row["ops"] and "get_snapshot" not in row["ops"]
        assert row["commands"] == [
            "md_subscribe" if op == "subscribe_tick" else
            "get_security_list" if op == "get_instruments" else op
            for op in row["ops"]
        ]

        # 旧两段/旧长三段入参保持兼容（SDK 忠实直发，不做本地相等比较）
        server.quotes = [{"symbol": "600519.SH", "channel": "md:ctp:default", "ts": 1, "last": 3200.0, "volume": 1}]
        for ch in ("ctp:default", "md:stock-local1:default"):
            await client.get_snapshots(["600519.SH"], channel=ch)
            assert cmd_requests(server, "get_snapshots")[-1]["body"]["params"]["channel"] == ch

        server.rest_cmd_script["get_bars"] = [{"data": {
            "symbol": "600519.SH", "period": "D1", "bars": [],
            "meta": {"source": "server", "remote": "md:stock1:default", "gaps": []},
        }}]
        bars = await client.get_bars("600519.SH", "D1", channel="md:stock1:default")
        assert bars["meta"]["remote"] == "md:stock1:default"

        server.rest_cmd_script["get_security_list"] = [{
            "ok": False,
            "error": {
                "code": "unsupported",
                "message": '通道 "md:stock1:default" 不支持 get_security_list',
                "details": {
                    "channel": "md:stock1:default", "op": "get_security_list",
                    "doc_ref": "resources/channel_ops_doc.json#get_instruments",
                },
            },
        }]
        with pytest.raises(UnsupportedFeature) as exc:
            await client.get_instruments(channel="md:stock1:default")
        assert str(exc.value).count("[unsupported]") == 1
        assert exc.value.details["doc_ref"].endswith("#get_instruments")
        await client.close()


async def test_discover_wrapper_tiers_and_old_server() -> None:
    """discover：GET /api/v1/discover 严格 DTO、三档裁剪直通；缺必填/错型抛 ProtocolError。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)

        d = await client.discover()
        assert isinstance(d, dict)
        get_discover = [r for r in server.rest_requests if r["method"] == "GET" and r["path"] == "/api/v1/discover"]
        assert len(get_discover) == 1 and get_discover[0]["headers"].get("authorization") == f"Bearer {DEFAULT_TEST_TOKEN}"
        assert cmd_requests(server, "discover_channels") == []
        assert d["count"] == len(d["channels"]) == 1
        assert d.channels == d["channels"] and d.channels[0]["id"] == "md:stock-local1:default"
        assert d.accounts == d["accounts"] and d.accounts[0]["ops_count"] == 2
        assert d.permissions["permission"] == "admin"
        assert d.permissions["accounts_visible"] is True

        ch_a = make_discover_channel(ops=["get_bars"], ops_count=1)
        acc1 = {
            "id": "td:ctp:set1", "type": "ctp", "label": "set1", "enabled": True,
            "ops": ["place_order"], "ops_count": 1, "account_id": "binding1", "status": "connected",
            "trading_rules": {
                "order_types": ["gfd"], "offset_required": True,
                "quantity_unit": "lot", "simulation": False,
            },
        }
        acc2 = {
            "id": "td:ctp:set2", "type": "ctp", "label": "set2", "enabled": False,
            "ops": ["place_order"], "ops_count": 1,
        }
        tiers = {
            "readonly": {
                "count": 1, "channels": [ch_a], "accounts": [],
                "permissions": {
                    "permission": "readonly", "local_session": False,
                    "visible_scopes": ["market_data"], "accounts_visible": False,
                },
            },
            "trade": {
                "count": 1, "channels": [ch_a], "accounts": [acc1],
                "permissions": {
                    "permission": "trade", "local_session": False,
                    "visible_scopes": ["market_data", "accounts", "trading"],
                    "accounts_visible": True,
                },
            },
            "admin": {
                "count": 1, "channels": [ch_a], "accounts": [acc1, acc2],
                "permissions": {
                    "permission": "admin", "local_session": True,
                    "visible_scopes": ["market_data", "accounts", "trading", "admin"],
                    "accounts_visible": True,
                },
                "extra_field": {"additive": True},
            },
        }
        server.rest_get_script["/api/v1/discover"] = [
            {"ok": True, "data": tiers[name]} for name in ("readonly", "trade", "admin")
        ]
        for name in ("readonly", "trade", "admin"):
            got = await client.discover()
            expected = tiers[name]
            assert got == expected  # dict 全字段直通（含 additive 字段）
            assert got.count == expected["count"]
            assert got.channels == expected["channels"]
            assert got.accounts == expected["accounts"]
            assert got.permissions == expected["permissions"]

        # 残缺/错型一律 ProtocolError（是 CommandError，不是 UnsupportedFeature）
        bad_payloads = [
            {**tiers["trade"], "accounts": [{**acc1, "trading_rules": {"simulation": "false"}}]},
            {"count": 0, "channels": [], "accounts": [{"id": "leak-probe"}], "permissions": tiers["readonly"]["permissions"]},
            {"count": 0, "channels": []},  # 缺 accounts/permissions
            {},  # 空对象
            {**tiers["readonly"], "count": "0"},  # count 类型错
            {**tiers["readonly"], "channels": [{"id": "md:x:y"}]},  # channel 行缺必填键
            {**tiers["readonly"], "permissions": {"permission": "readonly", "accounts_visible": False}},
        ]
        for bad in bad_payloads:
            server.rest_get_script["/api/v1/discover"] = [{"ok": True, "data": bad}]
            with pytest.raises(ProtocolError) as ep:
                await client.discover()
            assert ep.value.code == "protocol_error"
            assert isinstance(ep.value, CommandError)
            assert not isinstance(ep.value, UnsupportedFeature)

        # 服务端显式 code="unsupported" 才是 UnsupportedFeature
        server.rest_get_script["/api/v1/discover"] = [
            {"ok": False, "error": {"code": "unsupported", "message": "服务端声明不支持"}}
        ]
        with pytest.raises(UnsupportedFeature) as eu:
            await client.discover()
        assert eu.value.code == "unsupported"
        await client.close()

    async with MockPQServer() as server:
        server.old_server = True
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        with pytest.raises(CommandError) as exc:
            await client.discover()
        assert not isinstance(exc.value, UnsupportedFeature)
        await client.close()




# ------------------------------------------------------------ W-7 定向断言

async def test_w7_account_required_local_guard_zero_network() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"], resync_on_start=False)
        before = len(server.rest_requests)
        for bad in (None, "", "   "):
            calls = [
                lambda: client.get_accounts(bad),
                lambda: client.get_funds(bad),
                lambda: client.get_positions(bad),
                lambda: client.get_position_details(bad),
                lambda: client.get_orders(bad),
                lambda: client.get_order(bad, "ord-1"),
                lambda: client.get_order("acct1", bad),
                lambda: client.get_trades(bad),
                lambda: client.get_account_instruments(bad, "ctp"),
                lambda: client.get_account_instruments("acct1", bad),
                lambda: client.get_order_by_client_id(bad, "k"),
                lambda: client.cancel_order(bad, "ord-1"),
                lambda: client.cancel_order("acct1", bad),
                lambda: client.resync(bad),
            ]
            for call in calls:
                coro = call()
                with pytest.raises((ValueError, ChannelRequiredError)):
                    await coro
        # 完全省略 account 参数 → Python 签名层 TypeError（零网络）
        for call in (lambda: client.get_orders(), lambda: client.get_positions(),
                     lambda: client.get_accounts(), lambda: client.cancel_order("ord-1"),
                     lambda: client.resync(), lambda: client.get_funds()):
            try:
                c = call()
            except TypeError:
                continue
            c.close()
            raise AssertionError("缺 account 未抛 TypeError")
        assert len(server.rest_requests) == before, "账户参数非法时不得发出任何 HTTP 请求"
        await client.close()


async def test_w7_cross_account_cancel_and_query_rejected() -> None:
    async with MockPQServer() as server:
        server.orders = [make_order("acct1", "ord-cross-1")]
        server.idem_orders[("acct1", "cid-cross-1")] = {
            "params": {"account": "acct1"}, "row": {"order_ref": "r1", "state": "submitted", "source": "s"},
        }
        client = mk_client(server)
        with pytest.raises(CommandError) as ec:
            await client.cancel_order("acct2", "ord-cross-1")
        assert ec.value.code == "malformed" and "无此在挂订单" in ec.value.message
        assert ec.value.details and all(k in ec.value.details for k in ("account", "op", "reason", "order_id"))
        assert ec.value.details["account"] == "acct2" and "acct1" not in str(ec.value.details)
        with pytest.raises(CommandError) as eg:
            await client.get_order("acct2", "ord-cross-1")
        assert eg.value.code == "empty"
        with pytest.raises(CommandError) as ek:
            await client.get_order_by_client_id("acct2", "cid-cross-1")
        assert ek.value.code == "empty"
        await client.close()


async def test_w7_canonical_dto_types_and_row_strictness() -> None:
    import typing
    hints_orders = typing.get_type_hints(PQClient.get_orders)
    assert hints_orders["return"] == list[Order] or hints_orders["return"] == "list[Order]" or "Order" in str(hints_orders["return"])
    assert "PositionRow" in str(typing.get_type_hints(PQClient.get_positions)["return"])
    from powerquant import Strategy as _Strat
    assert "Tick" in str(typing.get_type_hints(_Strat.on_tick)["tick"])
    assert "ResyncResult" in str(typing.get_type_hints(PQClient.resync)["return"])

    async with MockPQServer() as server:
        # 行缺 canonical 必填键 → ProtocolError（不补 0/None 默认值）
        server.rest_get_script["/api/v1/orders"] = [
            {"ok": True, "data": {"orders": [{"order_id": "x", "account": "acct1"}], "count": 1}}
        ]
        client = mk_client(server)
        with pytest.raises(ProtocolError):
            await client.get_orders("acct1")
        # 合法零行 + note 不报错，与 empty 错误信封严格区分
        server.rest_get_script["/api/v1/orders"] = [
            {"ok": True, "data": {"orders": [], "count": 0, "note": "该账户今日无委托记录"}}
        ]
        rows = await client.get_orders("acct1")
        assert rows == []
        server.rest_get_script["/api/v1/orders"] = [
            {"ok": False, "error": {"code": "empty", "message": "上游无数据", "details": {"reason": "no_data"}}}
        ]
        with pytest.raises(CommandError) as ee:
            await client.get_orders("acct1")
        assert ee.value.code == "empty" and not isinstance(ee.value, ProtocolError)
        await client.close()


async def test_w7_get_instruments_named_and_wire_cmd_unchanged() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        page = await client.get_instruments(channel="md:stock-local1:default", limit=5)
        assert page["securities"][0]["symbol"] == "600519.SH"
        assert cmd_requests(server, "get_security_list")[-1]["body"]["params"] == {
            "channel": "md:stock-local1:default", "limit": 5,
        }
        assert not hasattr(client, "getSecurityList")
        await client.close()


async def test_w9_source_self_report_rejected() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.resync("acct1", reason="manual")
        orders_before = len(server.orders)
        idem_before = len(server.idem_orders)
        for idx, bad_source in enumerate((None, "", "  ", "strategy:test-admin", "strategy:spoofed@deadbeef", 123, {"declared": "manual"})):
            with pytest.raises(PlaceOrderError) as exc:
                await client._rest_cmd("place_order", {
                    **_ORDER, "client_order_id": f"w9-source-{idx}",
                    "source": bad_source,
                })
            assert exc.value.code == "malformed"
            assert "不再接受 source" in str(exc.value)
            assert exc.value.details["op"] == "place_order"
            assert "source_self_report" not in (exc.value.details or {})
        assert len(server.orders) == orders_before
        assert len(server.idem_orders) == idem_before
        # 合法单仍按凭证归因，且不发 source
        receipt = await client.place_order(**_ORDER, client_order_id="w9-legal")
        assert receipt.source == "strategy:test-admin"
        assert "source" not in cmd_requests(server, "place_order")[-1]["body"]["params"]
        await client.close()


async def test_watch_market_sessions_are_isolated() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        events = []
        async def record(ev):
            events.append(ev.seq)

        with pytest.raises(ValueError):
            await client.watch_market(["order:*"], record, channel="md:ctp:default")
        with pytest.raises(ValueError):
            await client.watch_market(["*"], record, channel="md:ctp:default")
        for bad_channel in ("ctp:default", "td:ctp:default"):
            with pytest.raises(ValueError):
                await client.watch_market(["fut.tick:*"], record, channel=bad_channel)
        with pytest.raises(ValueError):
            await client.watch_market([], record, channel="md:ctp:default")
        assert not server.subscribe_records
        await client.connect(["order:*"], resync_on_start=False)
        stock_events = []
        async def record_stock(ev):
            stock_events.append(ev.seq)

        stock = await client.watch_market(["stock.tick:*"], record_stock, channel="md:qmt:default")
        stock_srv = server._conn
        fut = await client.watch_market(["fut.tick:*"], record, channel="md:ctp:default")
        records = server.subscribe_records
        assert len({r.session for r in records}) == 3
        assert [r.channel for r in records] == [None, stock.channel, fut.channel]
        # stock 服务端连接定向投递：stock 收到 tick、忽略混入的高 seq order；fut 不受干扰
        await stock_srv.send(json.dumps({"v": 1, "type": "event", "topic": "stock.tick:x", "ts": 1, "seq": 11, "data": {}}))
        await stock_srv.send(json.dumps({"v": 1, "type": "event", "topic": "order:x", "ts": 1, "seq": 99, "data": {}}))
        await wait_until(lambda: stock_events == [11])
        assert events == [] and stock.last_seq == 11 and fut.last_seq == 0
        await server.push_event({"v": 1, "type": "event", "topic": "order:x", "ts": 1, "seq": 1, "data": {}})
        await server.push_event({"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 2, "seq": 2, "data": {}})
        await wait_until(lambda: events == [2])
        server.next_gap = {"advice": "full_resync", "server_final_seq": 5}
        await server.drop_connection()
        await wait_until(lambda: fut.gap_count == 1)
        assert records[-1].session == records[2].session and records[-1].last_seq == 2
        assert fut.last_seq == 5 and stock.last_seq == 11 and client.last_seq == 0
        assert stock.gap_count == 0 and stock.connected
        assert not server.rest_requests
        await fut.close()
        await fut.close()
        assert fut.closed and stock.connected and client.consistent
        assert client.topics == ["order:*"]
        await client.close()
        assert stock.closed and not stock.connected
        with pytest.raises(RuntimeError):
            await client.watch_market(["fut.tick:*"], record, channel="md:ctp:default")


async def test_status_commands_validate_monitoring_shape() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        server.rest_cmd_script["get_trader_status"] = [{"data": {"gateways": []}}, {"data": {}}]
        server.rest_cmd_script["get_risk_status"] = [{"data": {"kill_latched": False}}, {"data": {"kill_latched": "false"}}]
        assert await client.get_trader_status() == {"gateways": []}
        assert await client.get_risk_status() == {"kill_latched": False}
        with pytest.raises(ProtocolError):
            await client.get_risk_status()
        with pytest.raises(ProtocolError):
            await client.get_trader_status()
        await client.close()


async def test_connect_without_topics_and_close_without_reconnect_warning(caplog) -> None:
    def reconnect_warnings() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and "连接中断" in r.getMessage()]

    async with MockPQServer() as server:
        c1 = mk_client(server)
        with pytest.raises(ConnectionError, match="WS 未连接"):
            await c1.subscribe(["order:*"])
        assert c1.topics == []
        await c1.connect(["order:*"], resync_on_start=False)
        assert c1.connected and len(server.subscribe_records) == 1
        with caplog.at_level(logging.WARNING, logger="powerquant"):
            caplog.clear()
            await c1.close()
            assert reconnect_warnings() == []

        c2 = mk_client(server)
        with caplog.at_level(logging.WARNING, logger="powerquant"):
            await c2.connect()
            assert c2.connected and c2._reader is not None and not c2._reader.done()
            assert len(server.subscribe_records) == 1  # 未发送空 topics subscribe
            # 无订阅时 REST 查询可用
            server.rest_cmd_script["get_trader_status"] = [{"data": {"gateways": []}}]
            assert await c2.get_trader_status() == {"gateways": []}
            # 空订阅状态下断线仍由监督循环重连，且重连也不发空 subscribe
            n_hello = len(server.hello_seen)
            await server.drop_connection()
            await wait_until(lambda: len(server.hello_seen) > n_hello and c2.connected)
            assert c2._running and len(server.subscribe_records) == 1
            # 随后 subscribe 可用，监督循环未被杀死
            await c2.subscribe(["order:*"])
            assert len(server.subscribe_records) == 2 and c2.topics == ["order:*"]
            caplog.clear()
            await c2.close()
            assert reconnect_warnings() == [] and not c2._running

        c3 = mk_client(server)
        n_sub = len(server.subscribe_records)
        await c3.connect([], resync_on_start=False)
        assert c3.connected and len(server.subscribe_records) == n_sub
        with caplog.at_level(logging.WARNING, logger="powerquant"):
            caplog.clear()
            await c3.close()
            assert reconnect_warnings() == []

# ------------------------------------------------------------ R10 行情权限 / 登录门 / 订阅上限


def _policy_view(**over):
    view = {
        "policy": {
            "policy_version": 3,
            "qps_per_sec": 20,
            "daily_limit": 50000,
            "subscription_symbol_limit": 50,
            "effective_at_ms": 1765500000000,
        },
        "pending": None,
        "source": "server",
        "policy_version": 3,
        "qps_per_sec": 20,
        "day": "20261229",
        "day_used": 120,
        "day_limit": 50000,
        "subscription_symbol_limit": 50,
        "used_symbols": 12,
        "last_fetch_ms": 1765500009000,
        "last_fetch_ok": True,
        "last_reject_reason": None,
    }
    view.update(over)
    return view


async def test_r10_get_md_permission_policy_ok_and_strict_dto() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        server.rest_cmd_script["get_md_permission_policy"] = [
            {"ok": True, "data": _policy_view()},
        ]
        view = await client.get_md_permission_policy()
        reqs = cmd_requests(server, "get_md_permission_policy")
        assert len(reqs) == 1
        assert reqs[0]["body"]["params"] == {}
        assert len(view) == 13
        assert set(view) == {
            "policy", "pending", "source", "policy_version", "qps_per_sec", "day",
            "day_used", "day_limit", "subscription_symbol_limit", "used_symbols",
            "last_fetch_ms", "last_fetch_ok", "last_reject_reason",
        }
        assert set(view["policy"]) == {
            "policy_version", "qps_per_sec", "daily_limit",
            "subscription_symbol_limit", "effective_at_ms",
        }
        assert view["policy"]["subscription_symbol_limit"] == 50
        assert view["used_symbols"] == 12

        # 严格 DTO：policy 不得为 null、source 仅三值、pending 可空或同形
        assert set(MdPermissionPolicy.__required_keys__) == {
            "policy_version", "qps_per_sec", "daily_limit",
            "subscription_symbol_limit", "effective_at_ms",
        }
        assert set(MdPermissionPolicyView.__required_keys__) == {
            "policy", "pending", "source", "policy_version", "qps_per_sec", "day",
            "day_used", "day_limit", "subscription_symbol_limit", "used_symbols",
            "last_fetch_ms", "last_fetch_ok", "last_reject_reason",
        }
        # 6 键摘要单独验（不借 13 键测试）
        assert set(MdPermissionSummary.__required_keys__) == {
            "policy_version", "qps_per_sec", "day_limit", "day_used",
            "subscription_symbol_limit", "used_symbols",
        }
        assert set(MdPermissionSummary.__optional_keys__) == set()
        for src in ("server", "cache", "default"):
            server.rest_cmd_script["get_md_permission_policy"].append(
                {"ok": True, "data": _policy_view(source=src)}
            )
            got = await client.get_md_permission_policy()
            assert got["source"] == src
        # 容忍旧 qps_burst 与未知扩展键（原样保留，不报错不剥键）
        legacy = dict(view["policy"], qps_burst=5, future_field={"v": 1})
        server.rest_cmd_script["get_md_permission_policy"].append(
            {"ok": True, "data": _policy_view(policy=legacy, pending=dict(legacy))}
        )
        view3 = await client.get_md_permission_policy()
        assert view3["policy"]["qps_burst"] == 5
        assert view3["policy"]["future_field"] == {"v": 1}
        assert view3["pending"]["qps_burst"] == 5

        # 缺键 / 错型 / policy=null / source 非三值 → ProtocolError（不静默补 0），且不重试
        bad_cases = [
            {k: v for k, v in _policy_view().items() if k != "policy"},
            {k: v for k, v in _policy_view().items() if k != "pending"},
            _policy_view(day_limit="50000"),
            _policy_view(policy=None),
            _policy_view(policy=[1, 2, 3]),
            _policy_view(policy={"policy_version": 3, "qps_per_sec": 20}),
            _policy_view(policy={"policy_version": "3", "qps_per_sec": 20, "daily_limit": 1,
                                 "subscription_symbol_limit": 1, "effective_at_ms": 0}),
            _policy_view(pending={"policy_version": 4, "qps_per_sec": 40}),
            _policy_view(pending="none"),
            _policy_view(source="policy_file"),
            _policy_view(source=None),
            _policy_view(source=1),
            _policy_view(last_fetch_ok="yes"),
            _policy_view(used_symbols=[1, 2]),
        ]
        for bad in bad_cases:
            server.rest_cmd_script["get_md_permission_policy"].append(
                {"ok": True, "data": bad}
            )
            with pytest.raises(ProtocolError) as e:
                await client.get_md_permission_policy()
            assert e.value.code == "protocol_error"
            assert e.value.cmd == "get_md_permission_policy"
        n = len(cmd_requests(server, "get_md_permission_policy"))
        assert n == 1 + 3 + 1 + len(bad_cases)
        await client.close()


async def test_r10_policy_unavailable_old_server_and_gate_denied() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        details = {
            "scope": "market_data",
            "reason": "policy_unavailable",
            "op": "get_md_permission_policy",
        }
        server.rest_cmd_script["get_md_permission_policy"] = [
            {
                "ok": False,
                "error": {
                    "code": "unreachable",
                    "message": "无可用行情权限策略",
                    "details": details,
                    "suggestion": "请稍后重试或检查策略下发",
                },
            }
        ]
        with pytest.raises(CommandError) as eu:
            await client.get_md_permission_policy()
        assert type(eu.value) is CommandError
        assert eu.value.code == "unreachable"
        assert eu.value.details == details
        assert eu.value.suggestion == "请稍后重试或检查策略下发"
        assert not isinstance(eu.value, UnsupportedFeature)
        # 旧服务端：未知命令 malformed 原样透传（不映射 UnsupportedFeature），且拒绝后不重发
        server.old_server = True
        before_old = len(cmd_requests(server, "get_md_permission_policy"))
        with pytest.raises(CommandError) as eo:
            await client.get_md_permission_policy()
        assert eo.value.code == "malformed"
        assert "未知命令" in eo.value.message
        assert not isinstance(eo.value, UnsupportedFeature)
        await asyncio.sleep(0.15)
        assert len(cmd_requests(server, "get_md_permission_policy")) == before_old + 1
        server.old_server = False

        # 401 need_login：GateDenied 保留 reason/details，不自动重试
        server.rest_status["cmd:get_md_permission_policy"] = 401
        server.rest_deny["cmd:get_md_permission_policy"] = {
            "message": "[need_login] 请先登录 PowerQuant",
            "details": {"reason": "need_login"},
            "suggestion": "请先扫码登录 PowerQuant 账号",
        }
        before = len(cmd_requests(server, "get_md_permission_policy"))
        with pytest.raises(GateDenied) as g401:
            await client.get_md_permission_policy()
        assert g401.value.code == "unauthorized"
        assert g401.value.reason == "need_login"
        assert g401.value.details == {"reason": "need_login"}
        assert len(cmd_requests(server, "get_md_permission_policy")) == before + 1

        await client.close()


async def test_r11_market_command_scope_denied_exact_object() -> None:
    """真实行情命令 scope_denied（非策略查询模拟 403）：原始对象逐键比较与继承/except 顺序。"""
    assert issubclass(GateDenied, CommandError)
    details = {
        "reason": "scope_denied",
        "scope": "md:api",
        "channel": "md:pq:default",
        "op": "md_subscribe",
    }
    async with MockPQServer() as server:
        client = mk_client(server)
        server.rest_status["cmd:md_subscribe"] = 403
        server.rest_deny["cmd:md_subscribe"] = {
            "message": "[scope_denied] 当前账号未开通行情服务（md:api）",
            "details": details,
            "suggestion": "当前账号未开通行情服务，请到 pq-accounts 开通后重试",
        }
        before = len(cmd_requests(server, "md_subscribe"))
        try:
            await client.ensure_md_subscribed(["600519.SH"], channel="md:pq:default")
        except GateDenied as e:  # 子类先接（except 顺序）
            assert e.code == "forbidden"
            assert e.reason == "scope_denied"
            assert e.message == "[scope_denied] 当前账号未开通行情服务（md:api）"
            assert e.details == details
            assert e.suggestion == "当前账号未开通行情服务，请到 pq-accounts 开通后重试"
        except CommandError as e:  # pragma: no cover —— GateDenied 必须先被接住
            pytest.fail(f"GateDenied 先于 CommandError 捕获失败: {e!r}")
        else:
            pytest.fail("预期 GateDenied，但 md_subscribe 未抛异常")
        await asyncio.sleep(0.15)
        assert len(cmd_requests(server, "md_subscribe")) == before + 1
        assert cmd_requests(server, "md_subscribe")[-1]["body"]["params"]["channel"] == "md:pq:default"

        # 403 但 details 缺失/无 reason：GateDenied 保留原始对象，不编造字段
        server.rest_deny["cmd:md_subscribe"] = {"message": "forbidden bare"}
        with pytest.raises(GateDenied) as bare:
            await client.ensure_md_subscribed(["600519.SH"], channel="md:pq:default")
        assert bare.value.code == "forbidden"
        assert bare.value.reason is None
        assert bare.value.details is None
        assert bare.value.message == "forbidden bare"

        # 上游拒绝（ok=false 非闸码）保留原始对象为 CommandError
        upstream_details = {"reason": "rate_limited", "limit_type": "qps", "limit": 2}
        server.rest_status.pop("cmd:md_subscribe")
        server.rest_deny.pop("cmd:md_subscribe")
        server.rest_cmd_script["get_bars"] = [{
            "ok": False,
            "error": {
                "code": "rate_limited",
                "message": "[rate_limited] 行情请求过于频繁",
                "details": upstream_details,
                "suggestion": "稍后重试",
            },
        }]
        with pytest.raises(CommandError) as up:
            await client.get_bars("600519.SH", "D1", channel="md:pq:default")
        assert type(up.value) is CommandError
        assert up.value.code == "rate_limited"
        assert up.value.details == upstream_details
        assert up.value.suggestion == "稍后重试"

        # WS 订阅拒绝保留原始错误对象（不自动重放）
        ws_details = {
            "reason": "scope_denied", "scope": "md:api",
            "channel": "md:pq:default", "op": "subscribe",
        }
        server.subscribe_error = {
            "code": "forbidden",
            "message": "[scope_denied] 当前账号未开通行情服务（md:api）",
            "details": ws_details,
        }
        ws_client = mk_client(server)
        with pytest.raises(CommandError) as ws_err:
            await ws_client.connect(["fut.tick:rb2705.SHFE"], channel="md:pq:default")
        assert type(ws_err.value) is CommandError
        assert ws_err.value.code == "forbidden"
        assert ws_err.value.cmd == "subscribe"
        assert ws_err.value.details == ws_details
        assert ws_client._running is False
        n_hs = len(server.ws_handshakes)
        await asyncio.sleep(0.8)
        assert len(server.ws_handshakes) == n_hs
        await ws_client.close()
        await client.close()


async def test_r10_subscription_limit_error_fields_and_no_replay() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        details = {
            "scope": "market_data",
            "policy_version": 3,
            "limit_type": "subscription",
            "limit": 50,
            "used_symbols": 49,
            "requested_new_symbols": 2,
            "channel": "md:stock-local1:default",
            "op": "md_subscribe",
        }
        server.rest_cmd_script["md_subscribe"] = [
            {
                "ok": False,
                "error": {
                    "code": "subscription_limit",
                    "message": "[subscription_limit] 订阅品种数超上限",
                    "details": details,
                    "suggestion": "请先退订不再需要的合约",
                },
            }
        ]
        with pytest.raises(SubscriptionLimitError) as e:
            await client.ensure_md_subscribed(
                ["600519.SH", "000001.SZ"], channel="md:stock-local1:default"
            )
        exc = e.value
        assert isinstance(exc, CommandError)
        assert exc.code == "subscription_limit"
        assert exc.cmd == "md_subscribe"
        assert exc.limit_type == "subscription"
        assert exc.limit == 50
        assert exc.used_symbols == 49
        assert exc.requested_new_symbols == 2
        assert exc.policy_version == 3
        assert exc.details == details
        assert exc.suggestion == "请先退订不再需要的合约"
        await asyncio.sleep(0.15)
        assert len(cmd_requests(server, "md_subscribe")) == 1
        await client.close()


async def test_r10_ws_1008_stops_reconnect_before_and_after_ready() -> None:
    # 握手后 hello 前被 1008 关闭：在途 hello 立即以 GateDenied 失败，不等待超时、不重连
    async with MockPQServer() as server:
        server.close_on_hello = (1008, "need_login")
        client = mk_client(server)
        with pytest.raises(GateDenied) as e:
            await client.connect([], resync_on_start=False)
        assert e.value.code == "unauthorized"
        assert e.value.reason == "need_login"
        assert e.value.message == "[need_login] 请先登录 PowerQuant"
        assert client._running is False
        await asyncio.sleep(0.8)
        assert len(server.ws_handshakes) == 1
        await client.close()

    # 就绪后服务端单次 1008 need_login：Stop 自动重连，交调用方重新登录
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect([], resync_on_start=False)
        assert client.connected is True
        assert server._conn is not None
        await server._conn.close(1008, "need_login")
        await wait_until(lambda: client._subscribe_error is not None, timeout=3)
        gate = client._subscribe_error
        assert isinstance(gate, GateDenied)
        assert gate.code == "unauthorized"
        assert gate.reason == "need_login"
        assert client._running is False
        await asyncio.sleep(0.8)
        assert len(server.ws_handshakes) == 1
        await client.close()


async def test_r10_handshake_rejected_probes_rest_401_403_no_reconnect() -> None:
    async with MockPQServer() as server:
        server.rest_status["/api/v1/status"] = 401
        server.rest_deny["/api/v1/status"] = {
            "message": "[need_login] 请先登录 PowerQuant",
            "details": {"reason": "need_login"},
            "suggestion": "请先扫码登录 PowerQuant 账号",
        }
        server.reject_next_ws = True  # 平台锁定态：WS 握手 401（未进入 hello）
        client = mk_client(server)
        with pytest.raises(GateDenied) as e:
            await client.connect([], resync_on_start=False)
        assert e.value.code == "unauthorized"
        assert e.value.reason == "need_login"
        assert e.value.suggestion == "请先扫码登录 PowerQuant 账号"
        # 探活走 GET /api/v1/status（带 Bearer 探活），且只握手一次不重连
        probe = [r for r in server.rest_requests if r["path"] == "/api/v1/status"]
        assert len(probe) == 1
        assert probe[0]["method"] == "GET"
        assert probe[0]["headers"]["authorization"] == f"Bearer {DEFAULT_TEST_TOKEN}"
        assert server.hello_seen == []
        await asyncio.sleep(0.8)
        assert len(server.ws_handshakes) == 1
        await client.close()

    async with MockPQServer() as server:
        server.rest_status["/api/v1/status"] = 403
        server.rest_deny["/api/v1/status"] = {
            "message": "[scope_denied] 无行情数据授权",
            "details": {"reason": "scope_denied", "scope": "market_data"},
        }
        server.reject_next_ws = True
        server.reject_ws_status = 403
        client = mk_client(server)
        with pytest.raises(GateDenied) as e:
            await client.connect([], resync_on_start=False)
        assert e.value.code == "forbidden"
        assert e.value.reason == "scope_denied"
        assert e.value.details == {"reason": "scope_denied", "scope": "market_data"}
        await asyncio.sleep(0.8)
        assert len(server.ws_handshakes) == 1
        await client.close()


async def test_r10_subscribe_rejected_no_replay_on_reconnect() -> None:
    async with MockPQServer() as server:
        client = mk_client(server)
        await client.connect(["order:*"])
        n_hs = len(server.ws_handshakes)
        n_sub = len(server.subscribe_records)
        assert n_hs == 1 and n_sub == 1
        server.subscribe_error = {
            "code": "subscription_limit",
            "message": "[subscription_limit] 订阅超限",
            "details": {
                "limit_type": "subscription",
                "limit": 10,
                "used_symbols": 10,
                "requested_new_symbols": 1,
                "policy_version": 7,
            },
        }
        await server.drop_connection()
        await wait_until(lambda: len(server.ws_handshakes) >= n_hs + 1, timeout=4)
        await wait_until(lambda: client._subscribe_error is not None, timeout=3)
        assert isinstance(client._subscribe_error, SubscriptionLimitError)
        assert client._subscribe_error.policy_version == 7
        assert client._running is False
        await asyncio.sleep(0.9)
        # 被拒 subscribe 不自动重放：握手/订阅次数停在 2，无第三次
        assert len(server.ws_handshakes) == n_hs + 1
        assert len(server.subscribe_records) == n_sub + 1
        await client.close()


async def test_r10_get_bars_final_only_and_long_channel_passthrough() -> None:
    """兼容组：旧字符串 remote_error / 短通道名输入原样透传（新对象形状见 test_r13_gaps）。"""
    async with MockPQServer() as server:
        client = mk_client(server)
        server.bars = [{"ts": 1765500000000, "close": 1500.0}]
        server.rest_cmd_script["get_bars"] = [
            {
                "ok": True,
                "data": {
                    "symbol": "600519.SH",
                    "period": "D1",
                    "actual_begin_ts": 1765500000000,
                    "actual_end_ts": 1765500000000,
                    "ts_convention": "end",
                    "bars": [{"ts": 1765500000000, "close": 1500.0}],
                    "meta": {
                        "source": "server",
                        "actual_begin_ts": 1765500000000,
                        "actual_end_ts": 1765500000000,
                        "gaps": [],
                        "remote": None,
                        "loading": False,
                        "partial": True,
                        "remote_error": "upstream timeout",
                        "note": "部分回源",
                    },
                },
            }
        ]
        data = await client.get_bars("600519.SH", "D1", channel="md:stock1:default")
        req = cmd_requests(server, "get_bars")[-1]
        params = req["body"]["params"]
        # 桌面默认 include_forming=false：SDK 不发送该参数（只取 final）
        assert params == {
            "symbol": "600519.SH",
            "period": "D1",
            "channel": "md:stock1:default",
        }
        # 旧长通道名输入原样透传（兼容由服务端处理），回源 meta additive 键不丢
        assert data["meta"]["loading"] is False
        assert data["meta"]["partial"] is True
        assert data["meta"]["remote_error"] == "upstream timeout"
        assert data["meta"]["note"] == "部分回源"
        assert "forming" not in data["meta"]
        await client.close()

