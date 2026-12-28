"""第二个策略（连服务·模拟下单）：连真实服务探行情，下单/撤单只打印、不下真单。

走 SDK 真实连接（hello/subscribe/行情），但下单与撤单替换为日志，
并伪造订单回报让「监控 → 撤单 → 退出」流程完整可见。
"""

import asyncio

from powerquant import Strategy

INST = "c2705.DCE"   # 大商所玉米
ACCOUNT = "ctp"      # 账户 label


class PlaceAndCancel(Strategy):
    channel = "md:ctp:default"  # 改为本机实际通道
    session = "place-cancel-demo/sim-01"
    topics = [f"fut.tick:{INST}", "order:*"]

    def __init__(self):
        super().__init__()
        self.order_id = None
        self.price = None

    async def on_start(self):
        # 1. 真实探查行情（只读），取跌停价；行情源缺席时用模拟价演示流程
        try:
            tick = (
                await self.client.get_snapshots([INST], channel="md:ctp:default")
            )["snapshots"][0]
            print(f"[1 探查行情-真实] {tick}")
        except Exception as exc:  # noqa: BLE001
            tick = {"symbol": INST, "last": 2286.0, "low": 2280.0,
                    "lower_limit": 2251.0, "upper_limit": 2321.0}
            print(f"[1 探查行情] {INST} 无实时快照（{type(exc).__name__}），用模拟价演示")
        print(f"     最新价={tick.get('last')} 当日最低={tick.get('low')} "
              f"跌停价={tick.get('lower_limit')} 涨停价={tick.get('upper_limit')}")
        self.price = tick["lower_limit"]

        # 2. 模拟跌停价买入 1 手（真实版：await self.client.place_order(...)）
        print(f"[2 模拟下单·未真下] account={ACCOUNT} inst={INST} direction=buy "
              f"offset=open order_type=gfd price={self.price}(跌停价) volume=1")

        # 3. 模拟订单回报，让监控流程跑起来
        await self.on_order({
            "order_id": "SIM-0001", "client_order_id": "SIM-0001",
            "status": "accepted", "price": self.price, "volume": 1,
            "traded_volume": 0, "cause": "",
        })

        # 4. 10s 后模拟撤单
        asyncio.create_task(self._cancel_later())

    async def _cancel_later(self):
        await asyncio.sleep(10)
        # 真实版：await self.client.cancel_order(ACCOUNT, self.order_id)
        print(f"[4 模拟撤单·未真撤] order_id={self.order_id}")
        await self.on_order({
            "order_id": self.order_id, "status": "cancelled",
            "price": self.price, "volume": 1, "traded_volume": 0, "cause": "模拟撤单",
        })

    async def on_order(self, order):
        # 3/5. 监控订单打印，收到 cancelled 就结束
        print(f"[3/5 订单监控] status={order.get('status')} order_id={order.get('order_id')} "
              f"price={order.get('price')} volume={order.get('volume')} "
              f"traded={order.get('traded_volume')} cause={order.get('cause')}")
        if order.get("order_id"):
            self.order_id = order["order_id"]
        if order.get("status") == "cancelled":
            print("[5 撤单成功，策略结束]")
            await self.stop()


async def main():
    token = input("Token: ").strip()
    await PlaceAndCancel().run(ws_url="ws://127.0.0.1:9600/ws", token=token)


if __name__ == "__main__":
    asyncio.run(main())
