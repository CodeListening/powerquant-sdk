"""两凭证并存演示：同一账户、两张独立 token、归因各自独立。

PowerQuant 桌面端侧：API 服务页创建两张 trade 权限 token（id 分别取
``strategy-a`` / ``strategy-b``）→ 两凭证并存互不踢线 → 独立撤销互不影响。
订单 ``source = strategy:<token-id>``；会话续传基线用 ``session``（不再声明策略身份）。

用法::

    python two_strategies_demo.py --token-a pq_aaa --token-b pq_bbb
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from powerquant import PQClient, ClientConfig


async def run_one(
    token_id: str, token: str, inst: str, account: str, stop: asyncio.Event
) -> None:
    cfg = ClientConfig(
        ws_url="ws://127.0.0.1:9600/ws",
        rest_base="http://127.0.0.1:9600",
        token=token,
        session=f"{token_id}/instance-01",
    )
    client = PQClient(cfg)
    seen: list[str] = []

    async def on_event(ev) -> None:
        if ev.kind == "order":
            source = str(ev.data.get("source", ""))
            if source == f"strategy:{token_id}":
                seen.append(source)

    client.add_event_handler(on_event)
    await client.start(["order:*", "account:*"])
    print(f"[{token_id}] 在线（identity={client.identity}）")

    while not stop.is_set():
        await asyncio.sleep(0.5)
        try:
            rows = await client.get_strategies()
            mine = [r for r in rows if r.get("token_id") == token_id]
            print(f"[{token_id}] 连接快照: {mine}")
        except Exception as exc:  # noqa: BLE001
            print(f"[{token_id}] 查询失败: {exc}")
    await client.close()


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--token-a", required=True)
    ap.add_argument("--token-b", required=True)
    ap.add_argument("--id-a", default="strategy-a", help="token A 的 id（归因 strategy:<id>）")
    ap.add_argument("--id-b", default="strategy-b", help="token B 的 id（归因 strategy:<id>）")
    ap.add_argument("--inst", default="au2612.SHFE")
    ap.add_argument("--account", default="你的账户名")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)

    stop = asyncio.Event()
    tasks = [
        asyncio.create_task(run_one(args.id_a, args.token_a, args.inst, args.account, stop)),
        asyncio.create_task(run_one(args.id_b, args.token_b, args.inst, args.account, stop)),
    ]
    try:
        await asyncio.gather(*tasks)
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    asyncio.run(main())
