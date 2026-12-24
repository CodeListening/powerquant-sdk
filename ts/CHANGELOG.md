# powerquant CHANGELOG

版本政策：SemVer；破坏性变更须升 major 或按契约 `v2` 同步，弃用别名至少保留 1 个 minor。

## 0.5.0

### kline range 查询（同步桌面端）
- `PQClient.kline` 签名：`kline(symbol, period = "M1", limit = 100, source?,
  beginDate?, endDate?)`；第 3 位置参语义由旧 `count` 改为 `limit`（旧位置调用
  `kline(sym, period, 50)` 仍发 `limit=50`）；`beginDate`/`endDate` 映射 wire
  `begin_date`/`end_date`（epoch ms，半开 `[begin, end)`）。
- `limit` 缺省 100；传 `null` 或显式 `undefined` 省略该键（不截断）；`limit`/
  `beginDate`/`endDate` 本地校验（正整数 / 非负整数、`beginDate <= endDate`），
  违规抛 `PQError` 且不发网络。
- 应答新形：`actual_begin_ts`/`actual_end_ts`（data 与 meta 双份，空为 `null`），删除
  `count_requested`/`count_returned`/`meta.coverage`；空结果改为 `ok` 空页
  （`bars: []`，`actual_begin_ts`/`actual_end_ts` 为 `null`），不再抛 `empty`。
- 版本升至 0.5.0（`package.json` / `package-lock.json` / `index.ts` `VERSION`）；
  README 与测试同步新参数形。

## 0.4.0（BREAKING）

### Topic 硬切（破坏性）
- 交易/账户四类事件 topic 改为**单段 head、无 asset 前缀**：`order:<symbol>` /
  `trade:<symbol>` / `position:<account>` / `account:<account>`（通配订阅形
  `order:*` / `trade:*` / `position:*` / `account:*`）；`*` 只允许订阅面最后一段
  整段，交易类 rest 恰 1 段（无 period）。
- 旧形带 asset 前缀（`{asset}.order:...` 等）一律拒收：`validateTopic` /
  `validatePattern` 抛 `PQError`（文案点明交易类须无 asset 前缀）；`fut.*` 通配
  不再罩住交易事件。
- `Strategy` 事件分发适配单段 head：`order:*` / `trade:*` / `position:*` /
  `account:*` 正确路由到 `onOrder` / `onTrade` / `onPosition` / `onAccount`；
  `Strategy.topics` 缺省与示例统一新形。
- 公开契约同步：`docs/contract.md` §3.14、`docs/strategy-api/README.md`、
  `docs/topics.md` 与 `schema/envelope.event.json` / `schema/subscribe.params.json` /
  `schema/order.json`。

### Token 管理与订阅退订
- 新增 `deleteToken(id)`（命令 `token_delete`，admin 级）：物理删除 token，
  不留墓碑、id 可复用；保留行/保护行拒。与 `revokeToken(id)`（`token_revoke`，撤销
  并留墓碑、墓碑期间 id 不复用）区分。
- `unsubscribe(topics?)` 无参退订当前全部 topics（显式发送当前列表；线缆约定
  `topics` 缺省/空 = 不移除，清空全部用 `subscribe{topics: []}`）。

### 文档 / 示例 / 测试
- 版本升至 0.4.0（`package.json` / `package-lock.json` / `index.ts` `VERSION`）；
  README、示例补 `await client.close()`，README 同步 topic 新形、`deleteToken` 与
  幂等注册表 `idem_state.json` 重启恢复 / 损坏 fail-closed 口径。
- 测试新增事件分发（单段 head）与无参退订回归。

## 0.3.0（BREAKING）

### 身份与鉴权（破坏性）
- **身份 = token id**：`PQClientOptions` / `Strategy` 删除 `strategyId` / `instanceId`，
  改用 `session`（缺省自动生成 `pq-<8hex>`，连接实例内稳定，兼作幂等键前缀）；
  `Strategy` 新增 `filter` 类属性。订单 `source = strategy:<token-id>`（服务端按
  握手验签 token 归因，不再有 `strategy_id` 绑定与 `@<hash8>` 形态）。
- `hello` 参数只发 `md_source`（插件 `manifest` 保留在 `buildHelloParams`）；
  hello 应答不再回显身份字段。
- WS 鉴权改为握手子协议 `Sec-WebSocket-Protocol: pq.v1,
  pq-token.<base64url(token)>`：`new WebSocket(url, protocols)` /
  `webSocketFactory(url, protocols)`，**删除 URL query token**（绝不拼入 URL）；
  `protocol.wsSubprotocols(token)` / `b64urlNoPad` 单一构造。
- REST 请求恒带 `Authorization: Bearer <token>`（GET 与 POST /api/v1/cmd 同一套）。
- 鉴权恒开（无 loopback 免鉴权口径）。

### 订阅过滤与命令面
- `connect(topics?, filter?)` / `subscribe(topics, filter?)` / `Strategy.filter`：
  `filter{account?, asset?, kind?}` 字符串数组，字段内 OR、字段间 AND；未知键 /
  空数组 / asset·kind 词表外 / 非字符串本地抛 `PQError`（fail-closed）。filter 为
  pre-seq 会话级配置，切换须重订阅（触发 `full_resync`）；重连沿用当前 `session` +
  `last_seq` + 当前 `filter`。
- `protocol.ts` 新增 `buildHelloParams` / `buildSubscribeParams` / `validateFilter` /
  `wsSubprotocols` / `b64urlNoPad`（构造单一落点）。
- 新增 admin 级 token 管理方法：`createToken({id,name?,permission?,token?})` /
  `getTokens()` / `updateToken(...)` / `getTokenSecret(id)`（命令
  `token_secret_get`，唯一明文出声面）/ `revokeToken(id)`。
- `createClientOrderIdGenerator(session)` 种子改 session，键形状
  `<session>/<yyyymmdd>/<rand6>/<seq:04>` 不变。

### 文档 / 示例 / 测试
- README、全部 examples（`dashboard.html` / `ws-web.html` 改子协议鉴权、无 URL
  token、无免鉴权口径；`tick-printer.ts` / `place-and-cancel.ts` 改 session+token）
  同步；新增本 CHANGELOG；版本号 0.2.0 → 0.3.0（package.json / index.ts）。
- 测试：`fixtures/helpers.ts` FakeWS 记录 protocols；`client.test.ts` 增加子协议
  / 无 URL token / hello 无身份 / filter 透传与本地拒绝 / token 管理方法 / Bearer
  头 / 默认 session 测试；`protocol.test.ts` 增加构造器、filter fail-closed 与
  base64url 测试。

## 0.2.0

- REST-first：命令走 `POST /api/v1/cmd` 与既有 GET；WS 只保留 hello/subscribe/
  unsubscribe/ping + 事件流；一致性守卫、断线补发、幂等下单与分歧窗口对账、token
  鉴权（当时为 URL query 传入）。
