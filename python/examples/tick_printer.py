"""第一个策略：订阅行情并打印（只读，不下单）。

启动桌面端、在 API 服务页创建凭证后运行：
    python tick_printer.py
按提示粘贴 Token，Ctrl-C 停止。
"""

import asyncio

from powerquant import Strategy


class TickPrinter(Strategy):
    channel = "md:ctp:default"  # 改为本机实际通道
    session = "tick-printer/demo-01"
    topics = ["fut.tick:rb2701.SHFE"]  # 换成 "fut.tick:<合约>"；"fut.tick:*" 订阅全部

    async def on_tick(self, tick):
        print(tick)


async def main():
    token = input("Token: ").strip()
    await TickPrinter().run(ws_url="ws://127.0.0.1:9600/ws", token=token)


if __name__ == "__main__":
    asyncio.run(main())
