# powerquant 0.5.0

PowerQuant 策略 SDK（TypeScript）。**REST-first 命令面 + WS 事件流**：下单/查询走 `POST /api/v1/cmd` 与既有 GET 面；WS 只做 `hello` / `subscribe` / `unsubscribe` / `ping` + 事件流 + 断线补发。零运行时依赖，浏览器与 Node ≥22 直接用全局 `fetch` / `WebSocket`。

> **0.4.0 BREAKING**：交易/账户 topic 去 asset 前缀——`order:<symbol>` / `trade:<symbol>` /
> `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` / `position:*` /
> `account:*`）；旧形 `{asset}.order:...` 等拒收，`fut.*` 通配不再罩住交易事件。新增
> `deleteToken(id)`（命令 `token_delete`，admin 级；物理删除、不留墓碑、id 可复用），与
> `revokeToken(id)`（撤销留墓碑）区分。
>
> **0.3.0（历史 BREAKING）**：身份 = **token id**（订单 `source = strategy:<token-id>`）；
> 选项删除 `strategyId` / `instanceId`，改用 `session`（缺省自动生成）；
> `hello` 只发 `md_source`；WS 鉴权改握手子协议
> `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（删除 URL query token）；
> REST 恒带 `Authorization: Bearer <token>`；`subscribe(topics, filter?)` 与
> `Strategy.filter` 支持 `filter{account?,asset?,kind?}`；新增 token 管理方法。

## 安装与构建

发布形态：官网直发（npm registry 上架暂缓、观望中；未来包名已定 `powerquant`）。包内含编译产物 `dist/`（`.gitignore` 排除）。本地构建：

```bash
npm install --no-save typescript   # 仓库无 node_modules 时的一次性工具链
npm run build                      # tsc -p tsconfig.json → dist/
npm test                           # 编译测试产物 → node --test
```

## 升级不兼容说明（0.3.0 → 0.4.0）

- 交易/账户 topic 去 asset 前缀：`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`
  （通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `fut.order:*` 等拒收。
- 新增 `deleteToken(id)`（`token_delete`，物理删除、不留墓碑、id 可复用）；`revokeToken(id)`（撤销留墓碑）语义不变。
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
await client.connect(["fut.tick:*", "order:*"]);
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
  account: "你的账户名", inst: "au2612.SHFE", direction: "buy", price: 3000, volume: 1,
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
| `PQClient(ClientConfig(ws_url, rest_base, token, session, ...))` | `new PQClient({ baseUrl, wsUrl?, token?, session?, mdSource?, ... })` | `baseUrl` 必填；`wsUrl` 缺省由 baseUrl 推导；`session` 缺省自动生成 |
| `start(topics)` / `close()` | `connect(topics?, filter?)` / `close()` | 命名；`connect` 无参重连保留当前 filter |
| `subscribe(topics, filter=None)` | `subscribe(topics, filter?)` | 整体替换 topics+filter；filter `{account?,asset?,kind?}` |
| `place_order(...)` | `placeOrder({ account, inst, direction, offset?, orderType?, price?, volume, clientOrderId? })` | 驼峰入参，`price: null` = 市价（发 `order_type:"market"`, `price:0`） |
| `PlaceReceipt` | `PlaceReceipt`（含原单参数字段） | 还原重试所需 |
| `retry_place_order(receipt, **overrides)` | `retryPlaceOrder(receipt, overrides?)` | 无 overrides 还原原单 |
| `get_order_by_client_id` / `cancel_order` / `get_strategies` | 同名驼峰 `getOrderByClientId` / `cancelOrder` / `getStrategies` | 走 REST cmd；`get_strategies` 为连接快照 |
| `create_token` / `get_tokens` / `update_token` / `get_token_secret` / `revoke_token` / `delete_token` | `createToken` / `getTokens` / `updateToken` / `getTokenSecret` / `revokeToken` / `deleteToken` | 同名语义；admin 级；`getTokenSecret` 对应 `token_secret_get`；`deleteToken` 物理删除（不留墓碑、id 可复用） |
| `get_accounts` / `get_positions` / `get_orders` / `get_trades` / `quote` / `kline` | 同名驼峰 | 相同 GET 面；`kline(symbol, period?, limit?, source?, beginDate?, endDate?)`：`limit` 缺省 100、传 `null`/显式 `undefined` 省略该键（不截断）；`beginDate`/`endDate` 映射 wire `begin_date`/`end_date`（epoch ms 半开区间，违反本地抛 `PQError`）；空结果返回 `ok` 空页（`bars: []`，`actual_begin_ts`/`actual_end_ts` 为 `null`），不抛 `empty` |
| `get_position_details` / `get_account_instruments` / 按单号查 | `getPositionDetails` / `getAccountInstruments` / `getOrder` | 便捷面补齐 |
| `close_position` | `closePosition({ account, inst, volume? })` | 无持仓抛 `CommandError(code="empty")` |
| `request(cmd, params)` | `request(cmd, params, { transport? })` | 缺省 REST；`transport:"ws"` 仅四连接命令 |
| `rest_get` / `rest_cmd` | `restGet` / `restCmd` | req_id 每次唯一；REST 恒带 Bearer |
| `add_event_handler` 等 | `addEventHandler` 等 | 回调异常兜底 |
| `Strategy.run/start_in_task/stop` | `Strategy.run/startInTask/stop` | `startInTask` 返回 `Promise<void>`（JS 无 Task 对象）；类属性 `session` / `filter` |
| `on_start/on_stop/on_tick/on_bar/on_order/on_trade/on_position/on_account/on_resync/on_consistency` | `onStart/onStop/onTick/onBar/onOrder/onTrade/onPosition/onAccount/onResync/onConsistency` | 缺省 no-op，可同步或 async |
| `ClientOrderIdGenerator(session)` | `createClientOrderIdGenerator(session)` | `<session>/<yyyymmdd>/<rand6>/<seq:04>` |
| `build_hello_params` / `build_subscribe_params` / `validate_filter` / `ws_subprotocols` | `buildHelloParams` / `buildSubscribeParams` / `validateFilter` / `wsSubprotocols` | 协议构造与鉴权单一落点 |
| `PlaceOrderError` / `UnknownOutcome` / `InconsistentStateError` / `GateDenied` | `PlaceOrderError` / `UnknownOutcomeError` / `InconsistentStateError` / `GateDeniedError` | 通用命令错误 `CommandError`；基类 `PQError` |

## 鉴权与策略归因

- **身份 = token id**：REST 订单 `source` 由服务端按握手验签 token 派生为
  `strategy:<token-id>`（不再有 `strategy_id` 绑定，也不生成 `@<hash8>` 形态）。
- 全部 API 面（含 `127.0.0.1`）一律鉴权：REST 恒带 `Authorization: Bearer <token>`；
  WS 握手报价子协议 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`
  （`new WebSocket(url, protocols)`，SDK 自动完成；URL 永不拼 token）。
- `hello` 参数只保留 `md_source` / `manifest`；`session` 仅作断线续传基线与幂等键前缀。
- token 管理命令（`token_create` / `get_tokens` / `token_update` /
  `token_secret_get` / `token_revoke` / `token_delete`）需 admin 级 token；
  `getTokenSecret` 是唯一明文出声面。
- `PlaceReceipt.source` 是唯一线上信号。

## 纪律

- `consistent === false`（缺口补发 / `full_resync` 校准中 / 断线）时 `placeOrder` 本地拒绝；resync 三路任一失败即进入不一致态。
- 分歧窗口（timeout/unreachable）自动按键对账；仍未知抛 `UnknownOutcomeError`——**禁止换键补发**，持同一 `clientOrderId` 显式重试安全。
- 幂等键含进程启动随机因子，跨进程重启不撞旧单；`/` 洗涤为 `_` 保证键可拆。服务端幂等注册表镜像持久化 `idem_state.json`，重启自动恢复；损坏/版本未知 fail-closed（拒绝带幂等键下单并出声）。
- 交易/账户事件 topic 为单段 head、无 asset 前缀（`order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `{asset}.order:...` 拒收，`fut.*` 通配不再罩住交易事件；`onOrder` / `onTrade` / `onPosition` / `onAccount` 已按新形路由。
- 市价单：`price: null` → 服务端 `order_type:"market"` + `price:0`（服务端 0 = 参考最新价）。
- 过滤 `filter` 为 pre-seq 会话级配置（字段内 OR、字段间 AND；空数组/未知键/词表外本地 `PQError`）；切换 filter 须重订阅并触发 `full_resync`。
- 常量：`PERIODS`（14 档）、`TOPIC_ASSETS` / `TOPIC_KINDS`、`ENVELOPE_VERSION`、`ERROR_CODES`、`FILTER_KEYS`。
- `Strategy.run()` 用 try/finally 保证 `onStop` + `close`；`stop()` 等待运行任务收尾。

## 示例索引

- `examples/tick-printer.ts`：WS 事件流最小示例（订阅 tick 打印）。
- `examples/place-and-cancel.ts`：REST-first 下单/查单/撤单示例（命令走 `POST /api/v1/cmd`）。
- `examples/dashboard.html`：静态监控大屏，浏览器经 `../dist/index.js` 导入 SDK，展示 tick 滚动与账户状态区（先 `npm run build`，服务开 `api.cors_origins` 放行本页 origin；鉴权恒开，填凭证 Token）。
- `examples/ws-web.html`：原生 WebSocket 裸接教学页，不依赖 SDK，演示 WS 子协议鉴权、`hello`（仅 md_source）/ `subscribe` 收 tick 与「下单等命令走 REST」正交规则。

公开仓根文档（在公开仓内按相对路径可达）：

- `../docs/quickstart.md` — 从装桌面端到跑通第一个策略；
- `../docs/topics.md` — 事件 topic 词表、周期词表与订阅过滤；
- `../docs/architecture.md` — 架构正本（生命周期 / 幂等 / 断线恢复三章）；
- `../docs/troubleshooting.md` — 常见错误码与排查；
- `../docs/versioning.md` — 版本与兼容政策；
- `../docs/contract.md` — 交易契约（人类可读稿）。
