# powerquant 0.5.0

PowerQuant 策略 SDK（TypeScript）。**REST-first 命令面 + WS 事件流**：下单/查询走 `POST /api/v1/cmd` 与既有 GET 面；WS 只做 `hello` / `subscribe` / `unsubscribe` / `ping` + 事件流 + 断线补发。零运行时依赖，浏览器与 Node ≥22 直接用全局 `fetch` / `WebSocket`。

> **W-7 BREAKING**：删公开 `request`/`restGet`/`restCmd`、token 六方法与 `getStrategies`；`syncInit`/`syncConfirm` 内部化；账户域读/撤/按号查必填 `account`（`cancelOrder(account, orderId)`、`getOrder(account, orderId)`）；`getSecurityList` 改名 `getInstruments`；`discover()` 走 `GET /api/v1/discover` 严格校验（残缺抛 `ProtocolError`）。
>
> **公开面为平铺方法**（`connect()` / `discover()` / `getBars()` / `ensureMdSubscribed()` / `placeOrder()` / `cancelOrder(account, orderId)` 等）；桌面规格 §9 示例中的 `pq.market` / `pq.trading` 嵌套门面**非当前承诺**（未实现）。
>
> **R10（additive，0.5.0 开发段）**：新增 `getMdPermissionPolicy()`（严格空 params，13 键 `MdPermissionPolicyView`，`parseMdPermissionPolicyView` 严格校验：`policy` 非 `null`、`pending` 可空或同形、`source` 仅 `server`/`cache`/`default`、容忍 `qps_burst` 与未知扩展；缺键/错型抛 `ProtocolError`；`policy_unavailable` 经 `CommandError.details` 透传，不映射 `UnsupportedFeatureError`；查询本身不设 `md:api` 门，`scope_denied` 由行情命令触发）。新增 `SubscriptionLimitError`（`code="subscription_limit"`，容量上限非时间限流，属性 `limitType`/`limit`/`usedSymbols`/`requestedNewSymbols`/`policyVersion`，不自动重放）。`GateDeniedError` 新增 `reason`；REST 401/403、WS 握手不可读经 REST `GET /api/v1/status` 探活、WS `1008 need_login` 均归类 `GateDeniedError` 并停止自动重连（`lastGateError` 可读；浏览器拿不到握手状态，探活回 401/403 才归闸——**不宣称识别所有握手失败**，探活失败/非闸门按普通断线退避；被拒命令不自动重放；403 `scope_denied` 不循环扫码）。手动 `subscribe()` 被拒保留原已确认 `topics`/`filter`/`channel`，重连只重发已确认集合；`connect()` 空 topics 只发 `hello` 不发空 `subscribe`（对齐 Python）。`getBars` 只返回 final（桌面默认 `include_forming=false`，SDK 不暴露该参数）。旧客户端遇新错误码仍以 `CommandError` 失败并忽略新增键；旧桌面端缺策略命令回 `malformed`「未知命令」原样透传（与 Python 同断言）、信封 `v` 非 1 拒绝且不重发、空授权 `discover()` 原样保留。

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

> 服务端契约同步（MD-S1）：对外通道 ID 统一规范短三段（`md:stock1..4:default` / `md:ctp:default` / `md:pq:default`，见 `get_md_channels`、`get_md_status`、`get_channel_caps`、`discover`、`get_bars` `meta.remote` 与 `details.channel`）；业务 `channel` 入参兼容短三段/旧长三段/内部两段。能力词表统一复数 `get_snapshots`（无单数 `get_snapshot`），`commands` 由 `ops` 单一映射派生，`details.op` 为真实命令名、`details.doc_ref` 锚点为文档真实词条键；服务端错误 message 为纯文案，`CommandError.message` 不带重复 `[unsupported]`/`[unavailable]` 前缀（`[need_login]`/`[scope_denied]` 保留）。SDK 忠实直透、DTO 校验只查必填键并忽略 additive。
| `get_position_details` / `get_account_instruments` | `getPositionDetails` / `getAccountInstruments` | 均 `(account, ...)` 必填；`getAccountInstruments(account, channel)` 去 `"ctp"` 默认且直接返回 `instruments` 行数组 |
| `add_event_handler` 等 | `addEventHandler` 等 | 回调异常兜底 |
| `Strategy.run/start_in_task/stop` | `Strategy.run/startInTask/stop` | `startInTask` 返回 `Promise<void>`（JS 无 Task 对象）；类属性 `session` / `filter`；Strategy 只调其 `client`，不转发下单/重试 |
| `on_start/on_stop/on_tick/on_bar/on_order/on_trade/on_position/on_account/on_resync/on_consistency` | `onStart/onStop/onTick/onBar/onOrder/onTrade/onPosition/onAccount/onResync/onConsistency` | 缺省 no-op，可同步或 async |
| `PlaceOrderError` / `UnknownOutcome` / `InconsistentStateError` / `GateDenied` / `SubscriptionLimitError` / `UnsupportedFeature` | `PlaceOrderError` / `UnknownOutcomeError` / `InconsistentStateError` / `GateDeniedError` / `SubscriptionLimitError` / `UnsupportedFeatureError` | 通用命令错误 `CommandError`（统一 payload 字段 `code/details/suggestion`）；基类 `PQError`；`ChannelRequiredError` 两端均直接继承 `PQError`；`GateDeniedError` 继承 `CommandError` 并保留 `reason`（`need_login`/`scope_denied`）；`SubscriptionLimitError` 继承 `CommandError`（订阅容量上限）；`inconsistent` 映射 `SyncInconsistentError` / `PlaceOrderInconsistentError`（带 `details` 与 `resyncHint`，后者仅继承 `PlaceOrderError`） |

> **查询易用性提醒**：`getBars` / `getDetail` 等零数据抛 `CommandError(code="empty")`（`e.code === "empty"`，不返回空 `bars` 数组），不支持抛 `UnsupportedFeatureError`（继承自 `CommandError`，`code="unsupported"`）；只 `catch` `UnsupportedFeatureError` 会漏掉 `empty`，建议按 `CommandError` + `err.code` 分支。`beginDate` / `endDate` 只收非负 epoch 毫秒整数（如 `1796083200000` = 2026-12-01 00:00:00 UTC 至 `1798502400000` = 2026-12-29 00:00:00 UTC），传非整数抛 `PQError`，不解析 ISO 日期字符串。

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

## 多源行情与只读监控

`await client.watchMarket(["fut.tick:*"], onEvent, "md:ctp:default")` 返回独立的 `MarketWatch`。
每次调用使用单独的 WS 会话并沿用父客户端凭证，断线后按本路序号恢复。可读取
`channel`、`connected`、`lastSeq`、`gapCount` 与 `closed`。无法补发时增加缺口计数并输出警告，
此时需要按来源重新拉取数据。`await watch.close()` 只关闭这一路，
`await client.close()` 关闭全部。`await client.getTraderStatus()` 与 `await client.getRiskStatus()`
查询网关和风控状态。

`discover()` 返回的账户可含 `account_id`、`status` 与 `trading_rules`。若有规则，
使用 `order_types`、`offset_required`、`quantity_unit` 与 `simulation` 了解交易限制。
缺少规则时应显示未知，不要假设该账户是模拟账户。`connected` 仅反映 SDK 与桌面端的会话连通性。
只读凭证和通配主题不会自动让上游订阅新合约，使用前需确认合约已由操作员订阅。

只读监控（快照 + 带序号变化）由现有平铺方法组合：`getAccounts`/`getPositions`/`getOrders` 与
`getTraderStatus()`/`getRiskStatus()` 取快照，再以带 `filter.account` 的 `connect`/`subscribe` 接收带
`seq` 的增量；无法补发的缺口按既有 `gap.advice` 走 `resync(account)` 重取快照。
