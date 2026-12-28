"""示例实跑验证：examples/*.py 的策略/客户端以 MockPQServer 端到端启动。"""

from __future__ import annotations

import asyncio
import contextlib
import io
import sys
from pathlib import Path

from mock_server import DEFAULT_TEST_TOKEN, READONLY_TEST_TOKEN, MockPQServer

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
if str(EXAMPLES) not in sys.path:
    sys.path.insert(0, str(EXAMPLES))

import ma_cross_demo  # noqa: E402
import place_and_cancel  # noqa: E402
import readonly_gate  # noqa: E402
import tick_printer  # noqa: E402
import two_strategies_demo  # noqa: E402


async def wait_until(pred, timeout: float = 5.0, step: float = 0.02) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if pred():
            return
        await asyncio.sleep(step)
    raise AssertionError("wait_until 超时")


async def test_tick_printer_example_against_mock() -> None:
    async with MockPQServer() as server:
        s = tick_printer.TickPrinter()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            task = s.start_in_task(
                server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
            )
            await wait_until(lambda: s.client is not None and s.consistent)
            await server.push_event({
                "v": 1, "type": "event", "topic": "fut.tick:rb2701.SHFE",
                "ts": 1, "seq": 1, "data": {"symbol": "rb2701.SHFE", "last": 1234.5},
            })
            await wait_until(lambda: "1234.5" in buf.getvalue())
            await s.stop()
            await asyncio.wait_for(task, timeout=5)
        assert server.subscribe_records[-1].topics == ["fut.tick:rb2701.SHFE"]
        assert s.client is None


async def test_ma_cross_example_places_order_against_mock() -> None:
    async with MockPQServer() as server:
        s = ma_cross_demo.MaCrossDemo(account="acct1", inst="rb2705.SHFE")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            task = s.start_in_task(
                server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
            )
            await wait_until(lambda: s.client is not None and s.consistent)
            for i in range(20):
                await server.push_event({
                    "v": 1, "type": "event", "topic": "fut.tick:rb2705.SHFE",
                    "ts": i + 1, "seq": i + 1,
                    "data": {"symbol": "rb2705.SHFE", "last": 100.0 + i},
                })
            await wait_until(lambda: any(
                r["path"] == "/api/v1/cmd" and (r["body"] or {}).get("cmd") == "place_order"
                for r in server.rest_requests
            ))
            await s.stop()
            await asyncio.wait_for(task, timeout=5)
        assert "受理 open" in buf.getvalue()


async def test_place_and_cancel_example_runs_against_mock() -> None:
    async with MockPQServer() as server:
        s = place_and_cancel.PlaceAndCancel()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            task = s.start_in_task(
                server.ws_url, rest_base=server.rest_url, token=DEFAULT_TEST_TOKEN
            )
            await wait_until(lambda: "[3/5 订单监控]" in buf.getvalue())
            await s.stop()
            await asyncio.wait_for(task, timeout=5)
        # 模拟流程只打印，不发真实下单/撤单命令
        cmds = [(r["body"] or {}).get("cmd") for r in server.rest_requests
                if r["path"] == "/api/v1/cmd"]
        assert "place_order" not in cmds and "cancel_order" not in cmds


async def test_readonly_gate_example_against_mock() -> None:
    async with MockPQServer() as server:
        server.rest_status["place_order"] = 403
        old_argv = sys.argv
        sys.argv = [
            "readonly_gate.py", "--ws", server.ws_url, "--rest", server.rest_url,
            "--token", READONLY_TEST_TOKEN,
        ]
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                await readonly_gate.main()
        finally:
            sys.argv = old_argv
        out = buf.getvalue()
        assert "readonly GET accounts" in out
        assert "readonly 下单 → 拒绝 [forbidden]" in out
        assert "REST 只读下单 → 403 [forbidden]" in out


async def test_ma_cross_unknown_freezes_intent_until_reconciled() -> None:
    from powerquant import CommandError, RetryContext, UnknownOutcome

    s = ma_cross_demo.MaCrossDemo(account="acct1", inst="rb2705.SHFE")
    ctx = RetryContext(
        account="acct1", client_order_id="open-k1", inst="rb2705.SHFE",
        direction="buy", offset="open", order_type="gfd", price=100.0, volume=1,
    )
    calls: list[dict] = []

    class FakeClient:
        state = "unknown"

        async def place_order(self, **kw):
            calls.append(kw)
            raise UnknownOutcome("open-k1", "lost", context=ctx)

        async def get_order_by_client_id(self, account: str, cid: str):
            assert account == "acct1" and cid == "open-k1"
            if self.state == "unknown":
                raise CommandError("empty", "no record")
            return {
                "account": "acct1", "client_order_id": "open-k1",
                "state": self.state, "order_ref": "r1", "source": "strategy:test",
            }

    s.client = FakeClient()  # type: ignore[assignment]
    for i in range(25):
        await s.on_tick({"last": 100.0 + i})
    assert len(calls) == 1 and s.pending is ctx and not s.position_open
    # 未决期间后续信号不得生成新键
    await s.on_tick({"last": 131.0})
    assert len(calls) == 1
    # 复核已受理后解除冻结，不再补发新单
    s.client.state = "accepted"
    await s.on_tick({"last": 132.0})
    assert s.pending is None and s.position_open
    assert len(calls) == 1


async def test_ma_cross_pending_identity_and_cancelled_position_verify() -> None:
    from powerquant import CommandError, PlaceReceipt, RetryContext, UnknownOutcome

    # 复核返回异账户/异键的 rejected 行不得清意图、不得二次发单（开/平各一）
    for offset, start, step, expect_before in (
        (None, 100.0, 1.0, False),
        ("close", 200.0, -1.0, True),
    ):
        s = ma_cross_demo.MaCrossDemo(account="acct1", inst="rb2705.SHFE")
        calls: list[dict] = []
        ctx = RetryContext(
            account="acct1", client_order_id=f"{offset or 'open'}-wrong-row",
            inst="rb2705.SHFE", direction="buy" if offset is None else "sell",
            offset=offset or "open", order_type="gfd", price=100.0, volume=1,
        )

        class FakeClient:
            async def place_order(self, **kw):
                calls.append(kw)
                raise UnknownOutcome(ctx.client_order_id, "lost", context=ctx)

            async def get_order_by_client_id(self, account: str, cid: str):
                # 异账户/异键的 rejected 行
                return {
                    "account": "acct2" if offset is None else account,
                    "client_order_id": "other-key" if offset is not None else cid,
                    "state": "rejected", "order_ref": "r-x", "source": "strategy:test",
                }

        s.client = FakeClient()  # type: ignore[assignment]
        s.position_open = expect_before
        for i in range(20):
            if s.pending is not None:
                break
            await s.on_tick({"last": start + step * i})
            if i < 19:
                # 未到 20 根不产生信号，清掉 pending 让后续只测首次下单路径
                pass
        # 强制进入 pending（上面若 20 根后未触发则直接设置并验证）
        if s.pending is None:
            s.pending = ctx
        before = len(calls)
        for _ in range(5):
            await s.on_tick({"last": start + step * 30})
        assert len(calls) == before, "错行 rejected 清意图导致二次发单"
        assert s.pending is ctx

    # 已撤（cancelled）：按持仓核实；部分成交（volume>0）不得翻成未持仓
    s = ma_cross_demo.MaCrossDemo(account="acct1", inst="rb2705.SHFE")
    ctx = RetryContext(
        account="acct1", client_order_id="cancel-open", inst="rb2705.SHFE",
        direction="buy", offset="open", order_type="gfd", price=100.0, volume=1,
    )

    class CancelClient:
        positions: list[dict] = []

        async def get_order_by_client_id(self, account: str, cid: str):
            return {
                "account": "acct1", "client_order_id": "cancel-open",
                "state": "cancelled", "order_ref": "r-c", "source": "strategy:test",
            }

        async def get_positions(self, account: str):
            return self.positions

    s.client = CancelClient()  # type: ignore[assignment]
    s.pending = ctx
    s.position_open = False
    CancelClient.positions = [{"account": "acct1", "inst": "rb2705.SHFE", "volume": 1}]
    await s._reconcile_pending()
    assert s.pending is None and s.position_open is True
    # 无持仓：核实后为 False
    s.pending = ctx
    s.position_open = True
    CancelClient.positions = []
    await s._reconcile_pending()
    assert s.pending is None and s.position_open is False
    # 持仓接口不可用：保持冻结不翻标记
    class NoPosClient:
        async def get_order_by_client_id(self, account: str, cid: str):
            return {
                "account": "acct1", "client_order_id": "cancel-open",
                "state": "cancelled", "order_ref": "r-c", "source": "strategy:test",
            }
    s.client = NoPosClient()  # type: ignore[assignment]
    s.pending = ctx
    s.position_open = False
    await s._reconcile_pending()
    assert s.pending is ctx and s.position_open is False

    # 直接回执 state=cancelled 且部分成交：按持仓核实为 True（不是无条件翻 False）
    s2 = ma_cross_demo.MaCrossDemo(account="acct1", inst="rb2705.SHFE")
    ctx2 = RetryContext(
        account="acct1", client_order_id="direct-cancel", inst="rb2705.SHFE",
        direction="buy", offset="open", order_type="gfd", price=100.0, volume=1,
    )

    class DirectClient:
        async def place_order(self, **kw):
            return PlaceReceipt(
                order_ref="r-d", client_order_id="direct-cancel", state="cancelled",
                source="strategy:test", reconciled=True, _retry_context=ctx2,
            )

        async def get_positions(self, account: str):
            return [{"account": "acct1", "inst": "rb2705.SHFE", "volume": 1}]

    s2.client = DirectClient()  # type: ignore[assignment]
    for i in range(20):
        await s2.on_tick({"last": 100.0 + i})
    assert s2.pending is None and s2.position_open is True


async def test_two_strategies_example_against_mock() -> None:
    async with MockPQServer() as server:
        stop = asyncio.Event()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            tasks = [
                asyncio.create_task(two_strategies_demo.run_one(
                    "test-admin", DEFAULT_TEST_TOKEN, "au2612.SHFE", "acct1",
                    stop, server.ws_url, server.rest_url,
                )),
                asyncio.create_task(two_strategies_demo.run_one(
                    "readonly-probe", READONLY_TEST_TOKEN, "au2612.SHFE", "acct1",
                    stop, server.ws_url, server.rest_url,
                )),
            ]
            await wait_until(lambda: len(server.subscribe_records) >= 2)
            stop.set()
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
        assert len(server.ws_handshakes) >= 2
        assert all(h["ok"] for h in server.ws_handshakes)
