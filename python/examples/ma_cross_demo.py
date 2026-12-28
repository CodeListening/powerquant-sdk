"""最小趋势策略示例：订阅 tick → 出信号 → 幂等下单 → 跟踪终态。

用法（PowerQuant 桌面端已启动、API 服务页已建 trade 凭证）::

    python ma_cross_demo.py --token pq_xxxxxxxx [--inst au2612.SHFE]
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from powerquant import PlaceOrderError, RetryContext, Strategy, UnknownOutcome


class MaCrossDemo(Strategy):
    channel = "md:ctp:default"  # 改为本机实际通道
    #: 会话/续传基线；订单归因由 token id 承载（source = strategy:<token-id>）。
    session = "ma-cross-demo/instance-01"

    def __init__(self, account: str, inst: str) -> None:
        super().__init__()
        self.account = account
        self.inst = inst
        self.topics = [
            f"fut.tick:{inst}",
            "order:*",
            "trade:*",
            "position:*",
            "account:*",
        ]
        self.prices: list[float] = []
        self.position_open = False
        #: 结果未知的未决意图：冻结原单上下文，未复核清楚前不生成新键。
        self.pending: RetryContext | None = None

    async def on_start(self) -> None:
        print(f"[{self.session}] 就绪（一致态）——等待行情")

    async def _position_open_from_positions(self) -> bool | None:
        """按持仓核实是否仍有本合约持仓；不可用/异常回退成交核实，均不可用返回 None。"""
        get_positions = getattr(self.client, "get_positions", None)
        if get_positions is not None:
            try:
                rows = await get_positions(self.account)
            except Exception as exc:  # noqa: BLE001
                print(f"持仓核实失败（尝试成交核实）: {type(exc).__name__}: {exc}")
                rows = None
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    if row.get("account") not in (None, self.account):
                        continue
                    inst = str(row.get("inst") or "")
                    if inst != self.inst:
                        continue
                    vol = row.get("volume", 0)
                    if isinstance(vol, bool):
                        return None
                    try:
                        if int(vol) > 0:
                            return True
                    except (TypeError, ValueError):
                        return None
                return False
        get_trades = getattr(self.client, "get_trades", None)
        if get_trades is None:
            return None
        try:
            trades = await get_trades(self.account)
        except Exception as exc:  # noqa: BLE001
            print(f"成交核实失败（保持未决）: {type(exc).__name__}: {exc}")
            return None
        if not isinstance(trades, list):
            return None
        net = 0
        for row in trades:
            if not isinstance(row, dict):
                continue
            if row.get("account") not in (None, self.account):
                continue
            inst = str(row.get("inst") or "")
            if inst != self.inst:
                continue
            try:
                vol = int(row.get("volume") or 0)
            except (TypeError, ValueError):
                return None
            direction = str(row.get("direction") or "").lower()
            if direction == "buy":
                net += vol
            elif direction == "sell":
                net -= vol
        return net > 0

    async def _verify_cancelled(self, receipt) -> None:
        """已撤单按持仓/成交核实后再更新 position_open（部分成交不得翻错）。"""
        verified = await self._position_open_from_positions()
        if verified is not None:
            self.position_open = verified
            self.pending = None
            return
        try:
            ctx = receipt.context
        except Exception:  # noqa: BLE001
            ctx = None
        if ctx is not None:
            self.pending = ctx
            print("撤单后持仓无法核实，冻结待复核")
        else:
            print("撤单后持仓无法核实且缺重试上下文，保持原持仓标记")

    async def _reconcile_pending(self) -> bool:
        """有未决意图时先按键复核；返回 True 表示本轮不再产生新信号。"""
        ctx = self.pending
        if ctx is None or self.client is None:
            return False
        try:
            row = await self.client.get_order_by_client_id(ctx.account, ctx.client_order_id)
        except Exception as exc:  # noqa: BLE001
            print(f"未决订单 {ctx.client_order_id} 复核未决（保持冻结）: {type(exc).__name__}: {exc}")
            return True
        if (
            not isinstance(row, dict)
            or row.get("account") != ctx.account
            or row.get("client_order_id") != ctx.client_order_id
        ):
            print(f"未决订单 {ctx.client_order_id} 复核行身份不匹配（保持冻结）")
            return True
        state = row.get("state")
        if not isinstance(state, str):
            print(f"未决订单 {ctx.client_order_id} 复核状态非字符串（保持冻结）")
            return True
        if state in ("accepted", "submitted", "reported", "filled", "part_filled"):
            print(f"未决订单 {ctx.client_order_id} 复核已受理 state={state}")
            if ctx.offset == "open":
                self.position_open = True
            elif ctx.offset and "close" in ctx.offset:
                self.position_open = False
            self.pending = None
            return True
        if state == "cancelled":
            verified = await self._position_open_from_positions()
            if verified is None:
                print(f"未决订单 {ctx.client_order_id} 已撤但持仓无法核实（保持冻结）")
                return True
            print(f"未决订单 {ctx.client_order_id} 已撤 state=cancelled，按持仓核实 position_open={verified}")
            self.position_open = verified
            self.pending = None
            return True
        if state in ("rejected", "risk_rejected"):
            print(f"未决订单 {ctx.client_order_id} 复核终态 state={state}")
            self.pending = None
            return True
        print(f"未决订单 {ctx.client_order_id} 仍未知 state={state}，保持冻结")
        return True

    async def on_tick(self, tick: dict) -> None:
        last = tick.get("last")
        if not last:
            return
        self.prices.append(float(last))
        if await self._reconcile_pending():
            return
        if len(self.prices) < 20:
            return
        fast = sum(self.prices[-5:]) / 5
        slow = sum(self.prices[-20:]) / 20
        if not self.position_open and fast > slow:
            try:
                receipt = await self.client.place_order(
                    account=self.account, inst=self.inst,
                    direction="buy", offset="open", order_type="gfd",
                    price=last, volume=1,
                )
                print(f"受理 open: {receipt.order_ref} state={receipt.state} cid={receipt.client_order_id}")
                if receipt.state == "cancelled":
                    await self._verify_cancelled(receipt)
                else:
                    self.position_open = True
            except UnknownOutcome as exc:
                # 分歧窗口：冻结原上下文，先按键复核，未决期间不生成新键
                self.pending = exc.context
                print("结果未知，冻结意图待复核 cid:", exc.client_order_id)
            except PlaceOrderError as exc:
                print(f"拒单: [{exc.code}] {exc.message}")
        elif self.position_open and fast < slow:
            try:
                receipt = await self.client.place_order(
                    account=self.account, inst=self.inst,
                    direction="sell", offset="close", order_type="gfd",
                    price=last, volume=1,
                )
                print(f"受理 close: {receipt.order_ref} state={receipt.state} cid={receipt.client_order_id}")
                if receipt.state == "cancelled":
                    await self._verify_cancelled(receipt)
                else:
                    self.position_open = False
            except UnknownOutcome as exc:
                self.pending = exc.context
                print("平仓结果未知，冻结意图待复核 cid:", exc.client_order_id)
            except PlaceOrderError as exc:
                print(f"拒单: [{exc.code}] {exc.message}")

    async def on_order(self, order: dict) -> None:
        # source = strategy:<token-id>（该订单由哪张 token 归因即哪个 id）
        if order.get("source", "").startswith("strategy:"):
            print(f"订单 {order['status']}: {order['order_id']} cid={order.get('client_order_id')}")

    async def on_trade(self, trade: dict) -> None:
        print(f"成交: {trade['direction']} {trade['volume']} @ {trade['price']}")

    async def on_resync(self, snapshot: dict) -> None:
        print(f"重同步（{snapshot.get('reason')}）: 持仓 {len(snapshot.get('positions', []))} 行已校准")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws", default="ws://127.0.0.1:9600/ws")
    ap.add_argument("--rest", default="http://127.0.0.1:9600")
    ap.add_argument("--token", required=True, help="API 服务页创建的 trade 凭证明文")
    ap.add_argument("--account", default="你的账户名")
    ap.add_argument("--inst", default="au2612.SHFE")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    strategy = MaCrossDemo(account=args.account, inst=args.inst)
    await strategy.run(ws_url=args.ws, rest_base=args.rest, token=args.token)


if __name__ == "__main__":
    asyncio.run(main())
