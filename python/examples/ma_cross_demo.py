"""最小趋势策略示例：订阅 tick → 出信号 → 幂等下单 → 跟踪终态。

用法（PowerQuant 桌面端已启动、API 服务页已建 trade 凭证）::

    python ma_cross_demo.py --token pq_xxxxxxxx [--inst au2612.SHFE]
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from powerquant import PlaceOrderError, Strategy, UnknownOutcome


class MaCrossDemo(Strategy):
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

    async def on_start(self) -> None:
        print(f"[{self.session}] 就绪（一致态）——等待行情")

    async def on_tick(self, tick: dict) -> None:
        last = tick.get("last")
        if not last:
            return
        self.prices.append(float(last))
        if len(self.prices) < 20:
            return
        fast = sum(self.prices[-5:]) / 5
        slow = sum(self.prices[-20:]) / 20
        if not self.position_open and fast > slow:
            cid = f"{self.session}/open/{int(fast * 100)}"
            try:
                receipt = await self.place_order(
                    account=self.account, inst=self.inst,
                    direction="buy", offset="open", order_type="gfd",
                    price=last, volume=1, client_order_id=cid,
                )
                print(f"受理 open: {receipt.order_ref} state={receipt.state} cid={receipt.client_order_id}")
                self.position_open = True
            except UnknownOutcome as exc:
                # 分歧窗口：先按键对账，再决定同键重试（永不换键补发）
                row = await self.client.get_order_by_client_id(self.account, str(exc.client_order_id))
                print("结果未知，对账:", row.get("state"))
            except PlaceOrderError as exc:
                print(f"拒单: [{exc.code}] {exc.message}")
        elif self.position_open and fast < slow:
            try:
                receipt = await self.place_order(
                    account=self.account, inst=self.inst,
                    direction="sell", offset="close", order_type="gfd",
                    price=last, volume=1,
                )
                print(f"受理 close: {receipt.order_ref}")
                self.position_open = False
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
