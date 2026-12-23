"""只读凭证权限闸演示：readonly 凭证 GET 200 / 下单 403。

服务端侧：API 服务页创建一张 readonly 凭证。

用法::

    python readonly_gate.py --token pq_xxxxxxxx
"""

from __future__ import annotations

import argparse
import asyncio

from powerquant import ClientConfig, GateDenied, PQClient


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws", default="ws://127.0.0.1:9600/ws")
    ap.add_argument("--rest", default="http://127.0.0.1:9600")
    ap.add_argument("--token", required=True, help="readonly 凭证明文")
    args = ap.parse_args()

    client = PQClient(
        ClientConfig(ws_url=args.ws, rest_base=args.rest, token=args.token,
                     session="readonly-probe/i-01")
    )
    await client.start(["account:*"], resync_on_start=False)

    # ① 只读查询放行
    accounts = await client.get_accounts()
    print(f"readonly GET accounts → 200 ok（{len(accounts)} 行）")

    # ② 下单走 REST POST /api/v1/cmd（与 GET 查询同一鉴权闸）→ 403 GateDenied
    try:
        await client.place_order(account="你的账户名", inst="au2612.SHFE", direction="buy",
                                 offset="open", order_type="gfd", price=1.0, volume=1)
        print("!! 只读凭证竟然下单成功——权限闸失效，立即停手并报修")
    except GateDenied as exc:
        print(f"readonly 下单 → 拒绝 [{exc.code}]（预期行为）")
    try:
        await client.rest_cmd("place_order", {"account": "你的账户名", "inst": "au2612.SHFE",
                                              "direction": "buy", "offset": "open",
                                              "order_type": "gfd", "price": 1.0, "volume": 1})
    except GateDenied as exc:
        print(f"REST 只读下单 → 403 [{exc.code}]（预期行为）")
    await client.close()


if __name__ == "__main__":
    asyncio.run(main())
