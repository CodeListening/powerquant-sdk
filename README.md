# PowerQuant Strategy SDK

<!-- 品牌 mark SVG 待发布前补入本节（当前仅文字 banner） -->

**PowerQuant 策略 SDK（Python + TypeScript）**——把**连接、鉴权、订阅、断线恢复、幂等下单**的范式规定好，策略只写逻辑。

`MIT License` · `Python ≥ 3.10` · `Node ≥ 18` · 当前版本 `v0.5.0`（两包同版本）

面向在 PowerQuant 桌面端上写**期货策略**的开发者：你只写策略逻辑；SDK 负责与桌面端本机服务（REST + WebSocket，默认 `127.0.0.1:9600`）之间的一切接入细节，并把断线纪律写进行为里，不只写在文档里。

## 系统全景

```mermaid
%% 图 1 源文件：docs/images/01-system-overview.mmd
flowchart LR
  subgraph PC["你的机器"]
    S["你的策略进程<br/>powerquant SDK（开源 · 本仓）"]
    D["PowerQuant 桌面端<br/>（闭源 · 免费下载）"]
  end
  B["期货公司柜台（CTP）"]
  M["行情源"]
  S -- "REST + WebSocket<br/>127.0.0.1:9600" --> D
  D <--> B
  D <--> M
  classDef oss fill:#e6f4ea,stroke:#2da44e,color:#1a7f37,stroke-width:2px;
  classDef closed fill:#f6f8fa,stroke:#8c959f,color:#57606a;
  class S oss;
  class D,B,M closed;
```

图例：**绿色 = 本仓开源**，灰色 = 闭源产品。桌面端与策略跑在同一台机器上，策略经本机回环地址接入；柜台与行情由桌面端负责连接。

## SDK 替你管好的事

| 事项 | SDK 行为 |
|---|---|
| 身份 / 鉴权 | 身份 = token id（订单 `source = strategy:<token-id>`）；REST 恒带 `Authorization: Bearer`；WS 握手子协议 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（URL 永不拼 token） |
| 会话 | 重连自动 `hello`（空参数，不声明身份；选源字段 `md_source` 已退役）；`session` 缺省自动生成、连接实例内稳定 |
| 订阅续传 | 自动 `subscribe(topics, session, last_seq[, filter])`；seq 基线跨重连续传 |
| 订阅过滤 | `subscribe(filter=...)`：`{account?, asset?, kind?}` 字段内 OR、字段间 AND；pre-seq（被滤帧不耗 seq）；切换 filter 须重订阅并触发重同步 |
| 缺口补发（replay） | 断线重连后按原 seq 补发；补发期间进入**不一致态**（`consistent == false`），吞完补发帧才恢复 |
| 重同步（full_resync） | 缺口超窗 → REST 快照（accounts/positions/orders）→ `on_resync` 校准 → 三路全成才恢复 |
| 一致性守卫 | 不一致态调用 `place_order` 直接拒（`InconsistentStateError`）——**状态一致前禁止下单** |
| 票据单形状（W-8） | SDK 内部自动签票，`place_order` 的 `sync_ticket` 只发 `ticket_id` 字符串；服务端与 mock 拒收 `{ticket_id}` 对象票（签发/续期应答仍回票据对象） |
| 幂等下单 | `client_order_id` 自动生成（含跨重启防撞随机因子）；同键重试只产生一笔柜台单（`deduped=true` 出声）；服务端幂等注册表镜像持久化 `idem_state.json`，重启自动恢复，文件损坏/版本未知时 fail-closed（拒带幂等键下单并出声） |
| 分歧窗口 | 应答超时/回执通道关闭 → 自动按键查询对账；确认受理返回 `reconciled=True`；仍未知抛 `UnknownOutcome`——**绝不自动补发第二笔** |
| 风控语义 | 拒单抛 `PlaceOrderError(code="risk_rejected")`，message 保留 `[gate] 原因` 形态；每张订单必经服务端风控，无旁路 |
| 心跳 | 服务端心跳帧自动忽略；入站帧静默超时判死重连（缺省 30s，可关） |
| 行情路由 / 历史源 | 策略类属性 `channel`（三段 gateway id，如 `md:ctp:default`；行情订阅必填，缺失本地拒）；历史查询 `source` 透传；bar 的 `extra.src` 原样透传供核验 |

### 查询与订阅的常见坑（empty / unsupported / 毫秒时间戳）

- **零数据不是空列表**：`get_bars` / `get_snapshots` 零数据抛 `CommandError(code="empty")`（TS 同名 `CommandError`，`e.code === "empty"`），不会返回 `bars=[]`；通道不支持抛 `UnsupportedFeature`（Python 与 TS 的 `UnsupportedFeature(Error)` 均继承自 `CommandError`）。只捕获 `UnsupportedFeature` 会漏掉 `empty`，请捕获 `CommandError` 后按 `code`（`empty` / `unsupported`）分支处理。
- **`begin_date` / `end_date`（TS `beginDate` / `endDate`）只收非负 epoch 毫秒整数**：例如 `1796083200000`（2026-12-01 00:00:00 UTC）至 `1798502400000`（2026-12-29 00:00:00 UTC），传 ISO 日期字符串抛参数错误（Python `ValueError` / TS `PQError`），不做隐式时区解析。
- **先连接再订阅（Python）**：未 `await connect(...)` 直接 `subscribe()` 抛 `ConnectionError`（`WS 未连接`）。纯 REST 查询或稍后动态订阅可先 `await client.connect()` / `connect([])`（双端一致：只建 WS 发 `hello`，不发空 `subscribe`），再 `await client.subscribe(topics)`；手动 `subscribe()` 被拒保留原已确认 `topics`/`filter`/`channel`，重连只重发已确认集合；正常 `await close()` 不会触发重连或刷 `连接中断` 告警。

### 行情权限与登录门（R10，additive）

- **登录门默认锁**：桌面端未登录平台时仅七项白名单可达，其余命令回 `[need_login]`（WS 1008 `need_login`）；SDK 抛 `GateDenied`（保留 `reason`）并停止自动重连，不循环扫码、不自动重放；Python 已知 WS 握手 401/403 优先归闸（REST 探活只补信息，失败不遮蔽），握手不可读时探活 401/403 才归闸。重启桌面不恢复登录，须重新授权。
- **权限策略查询**：新增 `get_md_permission_policy()` / `getMdPermissionPolicy()`（严格空 params，13 键应答：`policy` 非 `null`、`pending` 可空或同形、`source` 仅 `server`/`cache`/`default`、容忍 `qps_burst` 与未知扩展；缺键/错型抛 `ProtocolError`；无策略回 `unreachable` + `details.reason="policy_unavailable"`；查询本身不设 `md:api` 门，`scope_denied` 由行情命令触发）。
- **订阅上限与拒绝**：新错误码 `subscription_limit` → `SubscriptionLimitError`（容量上限，非时间限流；属性 `limit_type`/`limit`/`used_symbols`/`requested_new_symbols`/`policy_version`；不自动重放）。手动 `subscribe()` 被拒保留原已确认 `topics`/`filter`/`channel`，重连只重发已确认集合。
- **历史只取 final**：`get_bars`/`getBars` 不返回 forming bar（桌面默认 `include_forming=false`，SDK 不暴露）；零根三态 `timeout`/`empty`/`unreachable`。
- **兼容**：旧客户端遇新码 `subscription_limit` 仍按 `CommandError` 失败并忽略新应答键；新 SDK 调旧桌面端缺命令回 `malformed`「未知命令」原样透传（双端一致）、信封 `v` 非 1 拒绝且不重发、空授权 `discover()` 原样保留；旧长通道名输入兼容、输出规范短三段；`connect()` 空 `topics` 只建 WS 不发空 `subscribe`（双端一致）。跨版本真实旧包未实跑，矩阵详见 [`docs/versioning.md`](docs/versioning.md)（标注未确认）。

## 安装

**Python**（包名 `powerquant`，Python ≥ 3.10，运行时依赖仅 `websockets` + `httpx`）：

```bash
# 开发态安装（在 python/ 目录执行）：
pip install -e ".[dev]"
# PyPI 上架暂缓（观望中）：未来上架后包名已定 powerquant，届时 pip install powerquant 即可。
```

**TypeScript**（包名 `powerquant`，浏览器与 Node ≥ 22 直接用，零运行时依赖；Node 18/20 需注入 `ws` 工厂，见下与 FAQ）：

```bash
# npm registry 上架暂缓（观望中）：未来包名已定 powerquant。
# 当前从 Release / 官网获取源码包；本地构建（在 ts/ 目录执行）：
npm install --no-save typescript   # 一次性工具链
npm run build                      # 产出 dist/
```

## 升级提示（0.3.0 → 0.4.0，BREAKING）

- **交易/账户 topic 去 asset 前缀**：`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`
  （通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `{asset}.order:...` 等一律拒收，
  `fut.*` 通配不再罩住交易事件。
- **Token 管理**：新增 `delete_token` / `deleteToken`（命令 `token_delete`，admin 级；物理删除、不留墓碑；仅未用于下单的 id 可复用，已用于下单的 id 持久占用不可复用），
  与 `revoke_token` / `revokeToken`（撤销并留墓碑）区分。
- 完整迁移说明见 [`CHANGELOG.md`](CHANGELOG.md) 与 [`docs/versioning.md`](docs/versioning.md)。

## 5 分钟跑通

> **W-7**：删公开 `request`/`rest_get`/`rest_cmd`、token 六方法与 `get_strategies`；低层同步签票内部化；Python `start` 改名 `connect`；账户域查询/撤单/按号查必填显式 `account`（`cancel_order(account, order_id)`）；`discover()` 固定 `GET /api/v1/discover`（缺必填抛 `ProtocolError`）；`get_security_list` → `get_instruments`。
>
> 公开面为平铺方法（`connect()` / `discover()` / `get_bars()` / `ensure_md_subscribed()` / `subscribe()` / `place_order()` / `cancel_order()` 等）；桌面规格 §9 示例中的 `pq.market` / `pq.trading` 嵌套门面**非当前承诺**（未实现）。

### Python

```python
import asyncio
from powerquant import Strategy


class MaCross(Strategy):
    channel = "md:ctp:default"          # 行情订阅须显式三段 gateway id
    session = "ma-cross/i-01"           # 会话/续传基线（缺省自动生成；非身份）
    topics = ["fut.tick:rb2705.SHFE", "order:*", "trade:*",
              "position:*", "account:*"]
    # 可选：订阅过滤（字段内 OR、字段间 AND；省略 = 不约束）
    filter = {"account": ["你的账户名"]}

    async def on_tick(self, tick):
        # 事件回调不会因不一致态暂停；下单由 SDK 一致性守卫拦截
        if not self.consistent:
            return
        receipt = await self.client.place_order(
            account="你的账户名", inst="rb2705.SHFE",
            direction="buy", offset="open", order_type="gfd",
            price=tick["last"] - 5, volume=1,
        )
        print("受理:", receipt.order_ref, receipt.state)   # 受理 ≠ 成交

    async def on_order(self, order):
        print("订单回报:", order["status"], order.get("client_order_id"), order.get("source"))

    async def on_trade(self, trade):
        print("成交:", trade["price"], trade["volume"])


async def main():
    await MaCross().run("ws://127.0.0.1:9600/ws", token="pq_xxx")


if __name__ == "__main__":
    asyncio.run(main())
```

### TypeScript

```ts
import { PQClient } from "powerquant";

const client = new PQClient({
  baseUrl: "http://127.0.0.1:9600",
  token: "<token>",            // 鉴权恒开：REST Bearer + WS 子协议
  session: "node-demo/i-1",    // 续传基线（缺省自动生成；非身份）
});
await client.connect(["order:*"]);
const receipt = await client.placeOrder({
  account: "你的账户名", inst: "au2612.SHFE", direction: "buy", offset: "open",
  price: 3000, volume: 1,
});
console.log(receipt.orderRef, receipt.clientOrderId, receipt.source); // 受理 ≠ 成交
await client.close();
```

> Node 18/20 没有全局 `WebSocket`：装 `ws` 并注入工厂（Node ≥ 22 与浏览器无需），见 [`ts/README.md`](ts/README.md)。

### 多源行情与只读监控

- 多源并行：Python `watch_market(topics, on_event, channel=...)` / TS `watchMarket(topics, onEvent, channel)` 返回独立 `MarketWatch`（独立 WS 会话、独立序号与 `gap_count`，逐路重连，`watch.close()` 互不影响；原 `subscribe` 整体替换语义不变）。
- 只读监控：用 `get_accounts`/`get_positions`/`get_orders` 与 `get_trader_status()`/`getTraderStatus()`、`get_risk_status()`/`getRiskStatus()` 取快照，再接带 `account` 过滤的带序号事件流；交易规则经 `discover()` 的 `accounts[].trading_rules`（`TradingRules`）读取。详见 [`python/docs/api.md`](python/docs/api.md) 与 [`ts/README.md`](ts/README.md)。

## 下载桌面端

> **PowerQuant 桌面端是 SDK 接入的服务端：闭源、免费提供。** 它负责连接期货公司柜台与行情源，并在本机开放 REST + WebSocket API（鉴权恒开）。
>
> **[下载 PowerQuant 桌面端](https://www.powerquant.top/download)**

## 文档索引

| 文档 | 内容 |
|---|---|
| [`docs/quickstart.md`](docs/quickstart.md) | 第一次用：装桌面端 → 开 API → 建凭证 → 跑通第一个策略 |
| [`docs/architecture.md`](docs/architecture.md) | 架构正本：图 1–6、生命周期 / 幂等 / 断线恢复三章文字 |
| [`docs/topics.md`](docs/topics.md) | 事件 topic 词表、资产与周期词表、订阅过滤规则 |
| [`docs/contract.md`](docs/contract.md) | 交易契约（人类可读稿，策略面） |
| [`docs/strategy-api/README.md`](docs/strategy-api/README.md) | 契约正本词典（OpenAPI / AsyncAPI / JSON Schema） |
| [`docs/troubleshooting.md`](docs/troubleshooting.md) | 常见错误码与排查（401 / 403 / risk_rejected / 分歧窗口…） |
| [`docs/faq.md`](docs/faq.md) | 常见问题（闭源影响、凭证权限、远程连接、发版节奏） |
| [`docs/versioning.md`](docs/versioning.md) | 版本与兼容政策（SemVer、契约 additive-only、弃用窗口） |
| [`python/README.md`](python/README.md) / [`ts/README.md`](ts/README.md) | 各语言安装 / API 参考 / 示例索引 |

## 开闭源边界

- **本仓只含策略 SDK 与策略 API 契约**（MIT）：`python/`、`ts/`、`docs/`、示例与测试。
- **PowerQuant 桌面端不开源**（闭源、免费下载使用）；行情服务端不开源。
- SDK 是桌面端的**接入方**：本仓只讲「怎么接」，桌面端实现不在本仓、也不在本仓文档范围内。
- 契约单源：机器可读契约只有一份（`docs/strategy-api/`），SDK 与契约同仓同版本、测试同源受检。

## 贡献与许可

- 以 MIT 许可开源，见 [`LICENSE`](LICENSE)；版本历史见 [`CHANGELOG.md`](CHANGELOG.md)。
- 欢迎 issue 与 PR；参与前请读 [`CONTRIBUTING.md`](CONTRIBUTING.md) 与 [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)，安全报告见 [`SECURITY.md`](SECURITY.md)，支持渠道见 [`SUPPORT.md`](SUPPORT.md)。
- 契约（命令 / topic / 字段）改动须服务端、两套 SDK、契约文档同波同步，详见 [`docs/versioning.md`](docs/versioning.md)。

## 跨仓契约校验

发布前在 SDK 仓库运行 `python ops/check_desktop_contract.py ../powerquant-desktop`，末尾参数为对应的桌面源码目录。
检查 OpenAPI、AsyncAPI、全部 JSON Schema 和共用策略测试向量，缺失或内容不一致时返回非零退出码。
