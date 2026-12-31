# 快速上手（Quickstart）

> 目标：从零开始，**5 分钟内跑通第一个策略**（先只读行情，再一行代码切入交易）。
> 遇到问题直接翻 [`troubleshooting.md`](troubleshooting.md)；架构背景见 [`architecture.md`](architecture.md)。
>
> 公开面为平铺方法；桌面规格 §9 示例中的 `pq.market` / `pq.trading` 嵌套门面**非当前承诺**（未实现），本文示例一律用平铺 API。

## 1. 前置：装桌面端

1. 下载并安装 **PowerQuant 桌面端**（闭源、免费）：**[下载 PowerQuant 桌面端](https://www.powerquant.top/download)**。
2. 启动桌面端，完成**平台登录**（默认锁：未登录时业务命令回 `unauthorized [need_login]`，WS 以关闭码 `1008 need_login` 断开，SDK 抛 `GateDenied` 并停止自动重连；桌面端重启不恢复登录，需重新授权）与期货账户的交易自动登录（账户在桌面端内管理，SDK 不接触账户口令）。
3. API 服务默认监听本机 `127.0.0.1:9600`（REST + WebSocket，鉴权恒开）。远程部署属进阶场景，见 [FAQ：能否远程连接](faq.md#能否远程连接桌面端)。

## 2. 创建 API 凭证（token）

在桌面端的 **API 服务页**创建一张 token：

| 权限档 | 能做什么 | 建议 |
|---|---|---|
| `readonly`（新建缺省） | 只读命令（查询、订阅行情） | **先用它验证行情订阅**，最小权限原则（readonly 需桌面端已预订阅合约；不触发行情自动扩张） |
| `trade` | + 交易写（下单 / 撤单 / 平仓） | 跑交易策略时用 |
| `admin` | + 管理面（token 管理等） | 日常策略**不需要** |

- 身份 = token id：这个 token 下的订单 `source` 恒为 `strategy:<token-id>`，归因只认 token。
- token 明文仅在创建时展示（桌面「API 服务」页可查看/轮换明文；SDK 不封装 token 管理方法）；泄露/轮换可在服务页撤销或重建。

## 3. Python：5 分钟

```bash
cd python
pip install -e ".[dev]"
```

**第一步（只读，不下单）**——运行自带的行情打印示例，验证连通性：

```bash
python examples/tick_printer.py
# 提示 Token: 时粘贴你的 readonly 凭证明文，回车
# 看到 on_tick 持续打印行情即成功；Ctrl-C 停止
```

（不安装也可以：`PYTHONPATH=src python examples/tick_printer.py`；PowerShell：`$env:PYTHONPATH="src"; python examples/tick_printer.py`。）

**第二步（交易）**——把打印换成下单，只需要十几行：

```python
import asyncio
from powerquant import Strategy


class MaCross(Strategy):
    channel = "md:ctp:default"  # 行情订阅须显式三段 gateway id
    session = "ma-cross/i-01"
    topics = ["fut.tick:rb2705.SHFE", "order:*", "trade:*",
              "position:*", "account:*"]

    async def on_tick(self, tick):
        if not self.consistent:      # 一致态守卫：不一致期间不下单
            return
        receipt = await self.client.place_order(
            account="你的账户名", inst="rb2705.SHFE",
            direction="buy", offset="open", order_type="gfd",
            price=tick["last"] - 5, volume=1,
        )
        print("受理:", receipt.order_ref, receipt.state)   # 受理 ≠ 成交

    async def on_order(self, order):
        print("订单:", order["status"], order.get("source"))  # 终态在这里


async def main():
    await MaCross().run("ws://127.0.0.1:9600/ws", token="<trade-token>")


if __name__ == "__main__":
    asyncio.run(main())
```

验证清单：

- [ ] `on_tick` 持续收到行情（合约 code 用规范形态，如 `rb2705.SHFE`）；
- [ ] 下单返回 `PlaceReceipt`（`state == "accepted"` 只表示受理）；
- [ ] `on_order` 跟到终态（`filled / cancelled / rejected / risk_rejected`）；
- [ ] 断网重连后策略自动恢复（补发或重同步期间 SDK 拒单，恢复后继续）。
- [ ] 若收到 `GateDenied(reason="need_login")` 或 `SubscriptionLimitError`：分别按 [`troubleshooting.md`](troubleshooting.md) 的登录门/订阅上限处置（SDK 已停止自动重连/不自动重放，重登或退订后再试）。

**幂等与重启恢复**：

- `client_order_id` 由 SDK 自动生成（`<session>/<yyyymmdd>/<rand6>/<seq:04d>`，`rand6` 跨重启防撞键）；同键重试只产生一笔柜台单（`deduped=true` 出声）。
- 服务端幂等注册表镜像持久化在数据目录 `idem_state.json`，桌面端重启后自动恢复；文件损坏/版本未知时 fail-closed（拒绝带幂等键下单并出声）——按桌面端日志提示处置，不要换新键绕过。

更多范例：`python/examples/`（趋势策略 / 幂等下单撤单 / 两 token 并存 / 只读权限演示）；文档四篇见 `python/docs/`。

## 4. TypeScript：5 分钟

```bash
cd ts
npm install --no-save typescript   # 一次性工具链
npm run build                      # 产出 dist/
npm test                           # 测试全绿即环境 OK
```

最小示例（Node ≥ 22 全局 `WebSocket` 直接可用；浏览器同理）：

```ts
import { PQClient } from "powerquant";

const client = new PQClient({
  baseUrl: "http://127.0.0.1:9600",
  token: "<token>",
  session: "node-demo/i-1",
});
client.addEventHandler((ev) => console.log(ev.topic, ev.data));
await client.connect(["fut.tick:*"], undefined, "md:ctp:default"); // 行情订阅须显式三段 channel id
const receipt = await client.placeOrder({
  account: "你的账户名", inst: "au2612.SHFE", direction: "buy", offset: "open",
  price: 3000, volume: 1,
});
console.log(receipt.orderRef, receipt.clientOrderId, receipt.source); // 受理 ≠ 成交
await client.close();
```

- Node 18/20 需注入 `ws` 工厂（见 [`ts/README.md`](../ts/README.md)）。
- 浏览器示例：`ts/examples/ws-web.html`（不依赖 SDK，演示子协议鉴权与「命令走 REST」）与 `ts/examples/dashboard.html`（监控大屏，需先 build 并在服务页开 CORS）。

## 升级提示（0.3.0 → 0.4.0，BREAKING）

- 交易/账户 topic 去 asset 前缀：`order:*` / `trade:*` / `position:*` / `account:*`（如 `order:<symbol>`）；旧形 `fut.order:*` 等拒收，`fut.*` 通配不再罩住交易事件。
- token 删除/撤销在桌面「API 服务」页操作（W-7 起 SDK 已移除 token 管理方法）。
- 迁移与兼容政策见 [`versioning.md`](versioning.md) 与 [`CHANGELOG.md`](../CHANGELOG.md)。

## 5. 下一步

- [`topics.md`](topics.md)：想订什么事件、怎么写 topic、怎么过滤；
- [`architecture.md`](architecture.md)：生命周期 / 幂等 / 断线恢复的设计为什么是这样；
- [`contract.md`](contract.md) 与 [`docs/strategy-api/`](strategy-api/README.md)：逐命令、逐字段的契约口径；
- [`versioning.md`](versioning.md)：升级 SDK 时要看什么。
