# powerquant 0.5.0

PowerQuant 策略 SDK（TypeScript）。**REST-first 命令面 + WS 事件流**：下单/查询走 `POST /api/v1/cmd` 与既有 GET 面；WS 只做 `hello` / `subscribe` / `unsubscribe` / `ping` + 事件流 + 断线补发。零运行时依赖，浏览器与 Node ≥22 直接用全局 `fetch` / `WebSocket`。

> **W-7 BREAKING**：删公开 `request`/`restGet`/`restCmd`、token 六方法与 `getStrategies`；`syncInit`/`syncConfirm` 内部化；账户域读/撤/按号查必填 `account`（`cancelOrder(account, orderId)`、`getOrder(account, orderId)`）；`getSecurityList` 改名 `getInstruments`；`discover()` 走 `GET /api/v1/discover` 严格校验（残缺抛 `ProtocolError`）。
>
> **公开面为平铺方法**（`connect()` / `discover()` / `getBars()` / `ensureMdSubscribed()` / `placeOrder()` / `cancelOrder(account, orderId)` 等）；桌面规格 §9 示例中的 `pq.market` / `pq.trading` 嵌套门面**非当前承诺**（未实现）。

> **0.4.0 BREAKING**：交易/账户 topic 去 asset 前缀——`order:<symbol>` / `trade:<symbol>` /
> `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` / `position:*` /
> `account:*`）；旧形 `{asset}.order:...` 等拒收，`fut.*` 通配不再罩住交易事件。新增
> `deleteToken(id)`（命令 `token_delete`，admin 级；物理删除、不留墓碑；仅未用于下单的 id 可复用，已用于下单的 id 持久占用不可复用），与
> `revokeToken(id)`（撤销留墓碑）区分。
>
> **0.3.0（历史 BREAKING）**：身份 = **token id**（订单 `source = strategy:<token-id>`）；
> 选项删除 `strategyId` / `instanceId`，改用 `session`（缺省自动生成）；
> WS 鉴权改握手子协议
> `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（删除 URL query token）；
> REST 恒带 `Authorization: Bearer <token>`；`subscribe(topics, filter?)` 与
> `Strategy.filter` 支持 `filter{account?,asset?,kind?}`；新增 token 管理方法。

## 安装与构建

发布形态：官网直发（npm registry 上架暂缓、观望中；未来包名已定 `powerquant`）。包内含编译产物 `dist/`（`.gitignore` 排除）。PowerQuant 桌面端下载：https://www.powerquant.top/download。本地构建：

```bash
npm install --no-save typescript   # 仓库无 node_modules 时的一次性工具链
npm run build                      # tsc -p tsconfig.json → dist/
npm test                           # 编译测试产物 → node --test
```

## 升级不兼容说明（0.3.0 → 0.4.0）

- 交易/账户 topic 去 asset 前缀：`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`
  （通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `fut.order:*` 等拒收。
- 新增 `deleteToken(id)`（`token_delete`，物理删除、不留墓碑；仅未用于下单的 id 可复用，已用于下单的 id 持久占用不可复用）；`revokeToken(id)`（撤销留墓碑）语义不变。
- 服务端幂等注册表镜像 `idem_state.json`：重启自动恢复；损坏/版本未知 fail-closed。
- 完整迁移见 [`../docs/versioning.md`](../docs/versioning.md) 与 `CHANGELOG.md`。

## 浏览器最小示例

```ts
import { PQClient } from "powerquant";

const client = new PQClient({
  baseUrl: "http://127.0.0.1:9600",
  token: "<token>", // 鉴权恒开：REST Bearer + WS 子协议 pq.v1, pq-token.<base64url(token)>
  session: "web-demo/i-1", // 续传基线（缺省自动生成；非身份）
});
client.addEventHandler((ev) => console.log(ev.topic, ev.data));
await client.connect(["fut.tick:*", "order:*"], undefined, "md:ctp:default"); // 行情订阅须显式三段 channel id
```

浏览器跨域需服务端开启 CORS。凭据不出现在日志/应答中；URL 不带 token。

## Node 最小示例

```ts
import { PQClient } from "powerquant";

const client = new PQClient({
  baseUrl: "http://127.0.0.1:9600",
  token: "<trade-token>",
  session: "node-demo/i-1",
});
await client.connect(["order:*"]);
const receipt = await client.placeOrder({
  account: "你的账户名", inst: "au2612.SHFE", direction: "buy", offset: "open",
  price: 3000, volume: 1,
});
console.log(receipt.orderRef, receipt.clientOrderId, receipt.source); // 受理 ≠ 成交
await client.close();
```

**Node 18/20 没有全局 `WebSocket`**：装 `ws`（类型 `npm i -D @types/ws`）并注入工厂（Node ≥22 与浏览器无需）：

```ts
import WebSocket from "ws";
const client = new PQClient({ baseUrl, token: "<token>", session: "s/i-1",
  webSocketFactory: (url, protocols) => new WebSocket(url, protocols) as unknown as globalThis.WebSocket });
```

`fetchImpl` 同理可注入自定义 fetch（假件/代理场景）。

## 凭证与部署边界（安全）

- 凭证只走两条通道：REST `Authorization: Bearer <token>`；WS 握手子协议
  `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`。SDK **从不**把 token 拼进 URL。
- 服务端已删除 `?token=` 兼容通道（只解析子协议）。显式传入带 `token` / `*_token`
  查询参数的 `wsUrl` 会在构造期抛 `PQError`，避免凭证被代理/访问日志留档。
- **默认仅 loopback**：服务端默认绑 `127.0.0.1`。远程部署（非 loopback）须显式关闭
  `api.loopback_only`：关闭后允许局域网/远程/公网明文直连（鉴权恒开为唯一门槛），
  **强烈建议**经 TLS（`https`/`wss`：反向代理终止或 VPN/受控私网），且反向代理/网关
  不得记录 `Sec-WebSocket-Protocol` 请求头。
- **远程部署禁用 URL token**：`?token=` 在远程场景等同长效 trade 级凭证暴露（代理日志、
  浏览器历史、Referer 都可能留档）。浏览器不能自定义 WS 握手头，只能用子协议；若将来要支持
  「浏览器 + 远程」，应另立短期单次票据方案（0.4.0 不含）。
- 示例中的 token 只留内存：不写 localStorage/sessionStorage/cookie、不打印、不回显到地址栏。

## 与 Python SDK 对照

| Python `powerquant` | TS `powerquant` | 差异 |
|---|---|---|
| `PQClient(ClientConfig(ws_url, rest_base, token, session, ...))` | `new PQClient({ baseUrl, wsUrl?, token?, session?, ... })` | `baseUrl` 必填；`wsUrl` 缺省由 baseUrl 推导；`session` 缺省自动生成 |
| `connect(topics, filter=None, ...)` / `close()` | `connect(topics?, filter?)` / `close()` | 两端统一 `connect`（Python 原 `start` 已删）；`connect` 无参重连保留当前 filter |
| `subscribe(topics, filter=None)` | `subscribe(topics, filter?)` | 整体替换 topics+filter；filter `{account?,asset?,kind?}` |
| `place_order(...)` | `placeOrder({ account, inst, direction, offset, orderType?, price?, volume, clientOrderId? })` | 唯一订单入口；驼峰入参，`price: null` 仅与显式 `orderType:"market"` 搭配才合法（发 `order_type:"market", price:0`）；非市价缺价/空价在签票前拒绝，显式限价 `price: 0` 保留；`offset` 显式必填、无默认 `"open"` 本地补齐（`null` = wire 不发键，股票省略由服务端按 direction 派生）；票据内部自动签票/续期（无公开 `syncTicket`，wire 只发 `ticket_id` 字符串，W-8 起拒对象票） |
| `retry_place_order(context)` | `retryPlaceOrder(context)` | 唯一重试入口：只接受 `RetryContext`（原账户、原 `clientOrderId`、原订单参数），同键同参；仅键/覆盖参数被拒；未知结果异常携带同一 `context` |
| （低层 `sync_init`/`sync_confirm` 内部化） | （`syncInit`/`syncConfirm` 已不公开） | 票据由 `placeOrder` 内部自动签票/续期；REST-only 内部传 `mode="snapshot_only"` |
| `PlaceReceipt` / `RetryContext` | `PlaceReceipt` / `RetryContext` | 回执含原单参数与 `context`；`RetryContext` 为 `retry_*` 唯一入参 |
| `get_order_by_client_id` / `cancel_order` / `get_order` | `getOrderByClientId` / `cancelOrder` / `getOrder` | 均必填显式 `(account, ...)`；撤单/按号查服务端校验归属（跨账户撤单 `malformed`、查询 `empty`）；`get_strategies` 已移出 SDK |
| （token 六方法已移出 SDK） | （`createToken` 等六方法已删） | token 创建/轮换/撤销归桌面「API 服务」页（admin 管理面） |
| `get_accounts` / `get_funds` / `get_positions` / `get_orders` / `get_trades` | `getAccounts` / `getFunds` / `getPositions` / `getOrders` / `getTrades` | 首个位置参数均必填非空 `account`（本地拒空白且零网络）；返回 canonical `AccountView`/`PositionRow`/`Order`/`Trade` 行数组 |
| `get_bars(symbol, period?, { channel, limit?, beginDate?, endDate? })` / `get_snapshots(symbols, { channel })` | 同名驼峰 | 显式实例 `channel` 必填三段 gateway id；旧 `kline()`/`quote()` 与 `source` 参数已删；`getBars` 零历史行返回服务端 `empty`（`CommandError`），最新 final bar 取同实例 `limit:1` 尾行；`limit`/`beginDate`/`endDate` 本地校验同前 |
| `get_detail(symbol, kind="tick", *, channel=None, begin_ts=None, end_ts=None, limit=None)` | `getDetail(symbol, kind?, { channel?, beginTs?, endTs?, limit? })` | 明细历史（QTICK 先行 `kind="tick"`）；`channel` 恒必填三段 gateway id；原样透传 `ticks`/`decoded`；非 tick → `UnsupportedFeatureError`（`details.supported_kinds`）、无数据 `CommandError(code="empty")`、未连接 `unreachable` 按既有错误透传 |
| `discover()` | `discover()` | 唯一公开发现入口 `GET /api/v1/discover`：`DiscoverResult`（`count/channels/accounts/permissions` 必填键严格校验）；三档可见性服务端裁剪、合法空表原样保留；缺键/错型抛本地 `ProtocolError`（仅 wire `code="unsupported"` 抛 `UnsupportedFeatureError`） |
| `get_position_details` / `get_account_instruments` | `getPositionDetails` / `getAccountInstruments` | 均 `(account, ...)` 必填；`getAccountInstruments(account, channel)` 去 `"ctp"` 默认且直接返回 `instruments` 行数组 |
| `add_event_handler` 等 | `addEventHandler` 等 | 回调异常兜底 |
| `Strategy.run/start_in_task/stop` | `Strategy.run/startInTask/stop` | `startInTask` 返回 `Promise<void>`（JS 无 Task 对象）；类属性 `session` / `filter`；Strategy 只调其 `client`，不转发下单/重试 |
| `on_start/on_stop/on_tick/on_bar/on_order/on_trade/on_position/on_account/on_resync/on_consistency` | `onStart/onStop/onTick/onBar/onOrder/onTrade/onPosition/onAccount/onResync/onConsistency` | 缺省 no-op，可同步或 async |
| `PlaceOrderError` / `UnknownOutcome` / `InconsistentStateError` / `GateDenied` / `UnsupportedFeature` | `PlaceOrderError` / `UnknownOutcomeError` / `InconsistentStateError` / `GateDeniedError` / `UnsupportedFeatureError` | 通用命令错误 `CommandError`（统一 payload 字段 `code/details/suggestion`）；基类 `PQError`；`ChannelRequiredError` 两端均直接继承 `PQError`；`GateDeniedError` 继承 `CommandError`；`inconsistent` 映射 `SyncInconsistentError` / `PlaceOrderInconsistentError`（带 `details` 与 `resyncHint`，后者仅继承 `PlaceOrderError`） |

## 鉴权与策略归因

- **身份 = token id**：REST 订单 `source` 由服务端按握手验签 token 派生为
  `strategy:<token-id>`（不再有 `strategy_id` 绑定，也不生成 `@<hash8>` 形态）。
- 全部 API 面（含 `127.0.0.1`）一律鉴权：REST 恒带 `Authorization: Bearer <token>`；
  WS 握手报价子协议 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`
  （`new WebSocket(url, protocols)`，SDK 自动完成；URL 永不拼 token）。
- `hello` 参数只可选带 `manifest`（`md_source` 已退役，未知键 fail-closed malformed）；`session` 仅作断线续传基线与幂等键前缀。
- token 的创建、轮换、查看明文与撤销在桌面「API 服务」页完成（需 admin 权限）；W-7 起 SDK 不封装 token 管理方法。
- `PlaceReceipt.source` 是唯一线上信号。

## 纪律

- `consistent === false`（缺口补发 / `full_resync` 校准中 / 断线）时 `placeOrder` 本地拒绝；resync 三路任一失败即进入不一致态。
- 分歧窗口（timeout/unreachable）自动按键对账；仍未知抛 `UnknownOutcomeError`——**禁止换键补发**：先按原账户 + 原 `clientOrderId` 调 `getOrderByClientId` 复核，再将同一客户端 SDK 签发的上下文（`receipt.context` / `UnknownOutcomeError.context`）传给 `retryPlaceOrder` 同键重试（不要手造、复制或改写上下文）。
- 幂等键含进程启动随机因子，跨进程重启不撞旧单；`/` 洗涤为 `_` 保证键可拆，含空白或超长 session 前缀会清洗/截断并追加 8 位哈希。键长按 **UTF-8 字节 1~128** 校验（服务端 Rust 按字节限；schema `place_order.params.json` 写 128 字符，以字节为准）；自动生成键同样过校验。服务端幂等注册表镜像持久化 `idem_state.json`，重启自动恢复；损坏/版本未知 fail-closed（拒绝带幂等键下单并出声）。
- 交易/账户事件 topic 为单段 head、无 asset 前缀（`order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `{asset}.order:...` 拒收，`fut.*` 通配不再罩住交易事件；`onOrder` / `onTrade` / `onPosition` / `onAccount` 已按新形路由。
- 市价单：必须显式 `orderType: "market"`，空价（`price: null`/省略）才补 wire `0`（服务端 0 = 参考最新价）；非市价缺价/空价在签票前拒绝（零请求）；显式合法限价 `price: 0`（如组合限价）保留 0；首单与重试同口径。
- 订单单一入口：`placeOrder` 无糖衣别名（无 `futuresOrder` / `stockOrder`）、无公开 `syncTicket`、无默认 `offset:"open"` 本地补齐；`offset` 显式必填（`null` 表示 wire 不发键，股票由服务端派生并过滤显式值）；`volume` 期货=手/股票=股；`retryPlaceOrder` 只接受本客户端 SDK 签发且未改写的 `RetryContext`（`receipt.context` / `UnknownOutcomeError.context`，冻结快照；改键/复制/仅键/覆盖参数均拒）；显式重试强制完整签票（有效 WS 连接也不复用旧票）；无客户端 `closePosition`/`flattenAll`；`Strategy` 不转发交易命令，用 `this.client`。
- 过滤 `filter` 为 pre-seq 会话级配置（字段内 OR、字段间 AND；空数组/未知键/词表外本地 `PQError`）；切换 filter 须重订阅并触发 `full_resync`。
- 根导出只保留客户端/配置/策略、事件信封类型（`Req`/`Rsp`/`Event`/`SubscribeFilter`）与错误判别类；低层协议构造器/词表校验/幂等键生成器为内部模块（测试走内部路径），不做根导出；包版本见 `VERSION`。
- `Strategy.run()` 用 try/finally 保证 `onStop` + `close`；`stop()` 等待运行任务收尾；Strategy 不转发下单/重试命令。

## 示例索引

- `examples/tick-printer.ts`：WS 事件流最小示例（订阅 tick 打印）。
- `examples/place-and-cancel.ts`：REST-first 下单/查单/撤单示例（命令走 `POST /api/v1/cmd`）。
- `examples/dashboard.html`：静态监控大屏，浏览器经 `../dist/index.js` 导入 SDK，展示 tick 滚动与账户状态区（先 `npm run build`，服务开 `api.cors_origins` 放行本页 origin；鉴权恒开，填凭证 Token）。
- `examples/ws-web.html`：原生 WebSocket 裸接教学页，不依赖 SDK，演示 WS 子协议鉴权、`hello`（空参数）/ `subscribe`（显式三段 `channel`）收 tick 与「下单等命令走 REST」正交规则。

公开仓根文档（在公开仓内按相对路径可达）：

- `../docs/quickstart.md` — 从装桌面端到跑通第一个策略；
- `../docs/topics.md` — 事件 topic 词表、周期词表与订阅过滤；
- `../docs/architecture.md` — 架构正本（生命周期 / 幂等 / 断线恢复三章）；
- `../docs/troubleshooting.md` — 常见错误码与排查；
- `../docs/versioning.md` — 版本与兼容政策；
- `../docs/contract.md` — 交易契约（人类可读稿）。
