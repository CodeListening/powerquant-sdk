# powerquant CHANGELOG

版本政策：SemVer；破坏性变更须升 major 或按契约 `v2` 同步，弃用别名至少保留 1 个 minor。

### 契约测试与行为缺口修复（R13，0.5.0 开发段内，信封仍 v1）

- **共享契约向量消费测试**：新增 `ts/tests/fixture_contract.test.ts` 消费 `fixtures/contract/strategy-api-cases.json` 101 例与 14 条错误 details 样本（`parseFrame` 走真实入站帧 + `rspErrorPayload`），含 4 个负断言红测；`ts/tests/env.d.ts` 补 `node:fs`/`node:url`/`node:path` 测试类型声明。
- **策略 DTO 收紧**：`parseMdPermissionPolicyView` 要求 `policy` 非 `null`、`pending` 可空或同形 5 键、`source` 仅 `server`/`cache`/`default`（导出 `MD_POLICY_SOURCES`）；`policy` 容忍 `qps_burst` 与未知扩展；6 键摘要单独校验。
- **手动订阅拒绝后不丢原集合**：`subscribe()` 成功后写入 `_topics`/`_filter`/`_subscriptionChannel`；被拒保留原集合与一致态，重连只重发已确认集合。
- **空 topics 与握手失败**：`connect()` 空 topics 只发 `hello` 不发空 `subscribe`（对齐 Python）；`_probeGate` 注释明确浏览器拿不到握手状态、不宣称识别所有握手失败（探活非 401/403 按普通断线退避）。
- **旧桌面端兼容与测试**：新增 `ts/tests/r13_gaps.test.ts`（长通道 id + 嵌套 `remote_error` + 未知 `meta` 透传、三态分支、旧桌面端五格含 malformed 原样透传、`FakeWS.close` 两种关闭、`PQError` 基线）；修正 `getMdPermissionPolicy` 注释中「查询本身要求 `md:api`」误述；真实行情命令覆盖 `forbidden + scope_denied` 对象。**真实旧版本包未实跑，跨版本兼容标注「未确认」**。

### 行情权限策略与登录门（R10，同步桌面端契约，additive）

- **新增权限策略查询**：`getMdPermissionPolicy()`（严格空 `params`；成功应答 13 键，新增 interface `MdPermissionPolicy`（5 键）/ `MdPermissionPolicyView`（13 键）/ `MdPermissionSummary`（6 键摘要），`parseMdPermissionPolicyView` 严格校验；缺键或错型抛 `ProtocolError` 不静默补 0；无可用策略回 `unreachable`，`details={scope:"market_data",reason:"policy_unavailable",op:"get_md_permission_policy"}` 经 `CommandError.details` 原样透传，不映射 `UnsupportedFeatureError`；旧桌面端回 `malformed`「未知命令」原样透传）。
- **新增错误码 `subscription_limit`**：新增 `SubscriptionLimitError(CommandError)`（属性 `limitType`/`limit`/`usedSymbols`/`requestedNewSymbols`/`policyVersion`；容量上限非时间限流，无 `retry_after`/`kind`）；`ERROR_CODES` 词表追加（17 码）；被拒命令不自动重放。
- **身份/权限闸与登录门**：`GateDeniedError` 新增 `reason`（取 `details.reason`，如 `need_login` / `scope_denied`），`details`/`suggestion` 原样保留；REST 401/403、WS 握手不可读经 REST 探活、WS 关闭码 `1008`（含 `need_login`）统一归类 `GateDeniedError` 并停止自动重连，`lastGateError` 可读；被拒订阅不自动重放；403 `scope_denied` 不循环扫码。
- **历史只取 final 与通道名兼容**：`getBars` 不暴露 `include_forming`（桌面默认 `false`，只返回 final）；`meta` 的 `loading`/`partial`/`remote_error`/`note` 等 additive 键原样透传；旧长通道名输入兼容、输出规范短三段（客户端不做名称归一）。
- **契约镜像与测试**：`docs/strategy-api/*` 与 `fixtures/contract/strategy-api-cases.json` 随桌面端同步；README 对照表、测试 helper（1008 / 握手拒绝）与测试同步。版本号仍为 `0.5.0`（标签不动）。

### 历史归属收敛（W-10，破坏性变更，服务端主导）

- 服务端拒收旧形订单 `source`（`strategy:<id>@<hash8>`），存量历史须先离线迁移（`ops/w10_migrate.py`）；`tokens.json` 根级 `used_ids` 使已用于下单的 token id 撤销/删除后均不可复用（缺失/损坏 fail-closed）。SDK 不生成旧形 `source`、不调用 token 管理命令，调用代码无需改动。
- `docs/strategy-api/`、schema 与 `fixtures/contract/strategy-api-cases.json` 镜像同步（`token-delete` 新注记、`token-create-occupied-id-rejected` 向量）。

### 拒绝 `source` 自报（W-9，破坏性变更）

- `place_order` 请求拒绝任意 `source` 字段（含 `null`/空串/等于本人/冒名/非字符串），一律 `malformed`（票据门之前零副作用）；写入 `source` 恒由服务端按凭证/连接身份绑定，无改绑兼容分支、无 `strategy.source_self_report` 审计与应答 `source_self_report` 字段。SDK 发单形状不变、不发 `source`；`ticketGateRsp` mock 同步拒收并补负向测试。

### 票据单形状收口（W-8，破坏性变更）

- wire `place_order` 请求 `sync_ticket` **只收非空 `ticket_id` 字符串**，删除 `{ticket_id}` 对象兼容（对象/数字/null/空白一律按 `ticket_missing` 回 `inconsistent`，无别名）。
- `sync_confirm` 签发/续期应答仍回完整票据对象 `sync_ticket{ticket_id, session, watermark_seq, epoch, expires_at, expires_at_ms}`；双包自动签票/续票仍内部完成、wire 上送字符串，mock 只接受字符串票。

### 调用面收敛与 canonical DTO（W-7）

- **删除公开通用出口与管理面封装**：删 `request` / `rest_get` / `rest_cmd`（TS `request` / `restGet` / `restCmd`）、
  token 六方法（`create_token`/`get_tokens`/`update_token`/`get_token_secret`/`revoke_token`/`delete_token` 及驼峰）
  与 `get_strategies`/`getStrategies`（token 与策略连接管理归桌面 admin/REST 管理面，SDK 不留替代）；不留兼容别名。
- **低层同步与连接命名**：`sync_init`/`sync_confirm`（TS `syncInit`/`syncConfirm`）收进内部，票据仍自动签票/续期；
  Python `start` 统一改名 `connect`（与 TS 一致）。
- **发现与证券码表**：唯一公开发现入口 `discover()` 改走 `GET /api/v1/discover`，严格校验 `count/channels/accounts/permissions`
  及各字段类型，残缺/错型抛本地 `ProtocolError`（`CommandError` 子类，`code="protocol_error"`）；仅服务端 `code="unsupported"`
  映射 `UnsupportedFeature`（TS `UnsupportedFeatureError`），删除 `_NEW_CMDS`/`NEW_CMDS`「未知命令 → Unsupported」升级猜测分支。
  `get_security_list`/`getSecurityList` 改名 `get_instruments`/`getInstruments`（wire 命令仍 `get_security_list`），返回 `SecurityListPage`。
- **账户域显式 `account` 与归属校验**：`cancel_order`/`get_order`（`cancelOrder`/`getOrder`）改 `(account, order_id)`；
  账户读方法全部必填非空 `account`（`get_account_instruments` 另必填 `channel` 去 `"ctp"` 默认，两端返回 `instruments` 行数组）；
  `get_accounts(account)` 改读 `GET /api/v1/funds?account=` 返回 `AccountView` 并新增 `get_funds(account)`；公开
  `resync(account, reason="manual")`（`resync(account, reason?)`）必填账户并返回 `ResyncResult`，内部断线/gap 校准走私有方法。
- **canonical DTO 与类型注解**：新增 `models.py`（`TypedDict`）与 `models.ts`（`interface`）——`Tick`（五档平铺 `bid_price1` 等）、
  `Bar`、`Instrument`、`Order`、`Trade`、`Position`/`PositionRow`/`PositionSnapshot`/`PositionDetail`、`Account`/`AccountView`、
  `AccountInstrument`、`SecurityRow` 及 discover DTO；策略回调注解同步，`extra` 与可选键原样保留，不 reshape。

### 订单入口与重试（W-6，同步桌面端契约）

- 双包只留单一 `placeOrder`：删除 `futuresOrder` / `stockOrder` 糖衣与
  `FuturesOrderParams` / `StockOrderParams`；`offset` 显式必填、删除默认 `"open"` 本地补齐
  （`null` 表示 wire 不发 `offset` 键，股票由服务端按 direction 派生并过滤显式值；
  `volume` 期货=手、股票=股）。
- 删除公开 `syncTicket` 入参：票据为内部状态，SDK 内部自动签票/续票（wire 发字符串 `ticket_id` 票）。
- 公开一处 `retryPlaceOrder`，仅接受 `RetryContext`（原账户、原 `clientOrderId`、原订单参数）；
  删除 overrides 覆盖参数重试与 `Strategy.retryPlaceOrder`；`Strategy` 不再转发下单/重试，
  只用 `this.client`。
- `UnknownOutcomeError` 携带同一 `context: RetryContext` 与订单键；按原账户+原键复核后同上下文
  同键重试（禁止换键补发）。
- 删除 `closePosition` 客户端交易工具；持仓规则与执行真源在服务端。
- 测试/mock 同步新形状与幂等去重断言。
- Codex 复核返工补充：`RetryContext` 冻结快照（回执/异常同引用；本客户端 SDK 签发校验，改键/
  复制/原型键/重建副本拒且零请求；跨重连可用）；显式键空白/超长签票前拒；发单后读体超时/截断
  JSON 转对账不判 malformed，应答缺字段/回显错配不合成受理，对账 `rejected` 与同键重放
  `rejected/unknown` 分流；市价须显式 `orderType:"market"`（空价仅市价补 0，非市价缺价签票前拒，
  限价 0 合法）；显式重试强制完整重签新票（普通 WS 新单复用有效票）；测试假件票号递增/真实丢包去重。

### 历史读切换（W-5，同步桌面端契约）

- 删除 `PQClient.kline()` 与 `PQClient.quote()` 便捷面（旧 REST `/api/v1/kline`、`/api/v1/quote` 消费者迁空）。
- `getBars(symbol, period?, { channel, limit?, beginDate?, endDate? })` 删除 `source` 选项（服务端拒绝显式 `source` 含 `auto`）；零历史行服务端回 `empty`（`CommandError`，不再返回 `ok` 空页）；最新 final bar 取同实例 `limit:1` 尾行。
- 新增 `getSnapshots(symbols, { channel })`（`POST /api/v1/cmd` `get_snapshots`，显式三段 `channel`）。

### 路由强制显式三段 ID（W-4，同步桌面端契约）

- 行情 `channel` 唯一口径 = 三段 gateway id `md:<type>:<label>`；裸 label / 两段 /
  旧别名一律服务端 `malformed`「通道不存在」，SDK 以 `CommandError` 透出。
- 删除 `PQClientOptions.defaultChannel` / `mdSource` 与 `PQClient.defaultChannel` /
  `mdSource` 属性、`Strategy.defaultChannel` / `mdSource`；`_resolveChannel` 改
  `_requireChannel`（只认显式参数，缺失/空白本地抛 `ChannelRequiredError`，不发请求）；
  `Strategy` 新增 `channel` 配置（`connect` 传入）。
- `getChannelCaps` 删 `gateway` 参数（只认 `channel`）；`buildHelloParams()` 只构造可选
  `manifest`；`ensureMdSubscribed` / `getBars` / `getDetail` / `getSecurityList` /
  `getF10` / `getFinance` / `getXdxr` / `quote` / `connect`/`subscribe` 同口径。
- 文档（`README`、仓库 `docs/*` 与 `docs/strategy-api/*` 镜像）与示例
  （`examples/{tick-printer.ts,dashboard.html,ws-web.html}`）改显式三段 `channel`；测试同步。

## 0.6.0

### BREAKING CHANGE — channel 必填 + 复合身份（stock-local1 / stock-local2）
- `ensureMdSubscribed` / `getSecurityList` / `getF10` / `getFinance` /
  `getXdxr` 不再支持 `channel` 缺省静默落 `default`：未传 `channel` 且未配置
  `PQClientOptions.defaultChannel` / `PQClient.defaultChannel` 时，本地抛
  `ChannelRequiredError extends PQError`（非 `CommandError`，`index.ts` 导出），**不发请求**；
  与 `UnsupportedFeatureError(CommandError)`（目标通道无能力）严格区分。
- 通道唯一身份 = `(channel_type, label)`，对外为 gateway id 全形 `type:label`
  （内置 `stock-local1:default` / `stock-local2:default`；两通道 label 可同名 `default`）。
  裸 label 同名歧义由服务端回 `malformed`、SDK 以 `CommandError` 透出，客户端不判歧义。
- 新增 `PQClientOptions.defaultChannel` 与可写属性 `PQClient.defaultChannel`（gateway id
  全形；空白视同未配置），解析顺序 = 显式参数 > 默认 > `ChannelRequiredError`，
  `params.channel` 恒带解析值；与 `mdSource` 语义不同、互不干扰。
- `ensureMdSubscribed` 不再先懒查 `getChannelCaps` 再决定，直接发 `md_subscribe`；
  `getChannelCaps` 改为忠实直通（每次直取服务端应答、无客户端缓存与连接态失效、
  不做字段解释/过滤/合成），移除 0.5.0 落地的 caps 缓存。无参「列出全部通道」保留、
  不套用默认 channel；显式 `channel=""`/空白本地拒 `ChannelRequiredError`。
  `getBars`（历史单源）与 `subscribe(topics)`（跟随既有显式行）签名与语义不变；
  SDK 除 `defaultChannel` 外无跨调用隐含状态。
- **SDK 根面删减（BREAKING）**：
  - 根导出删除 `UnsupportedFeature` 别名（只留 `UnsupportedFeatureError`）；错误
    payload 统一 `code/details/suggestion`（`rspErrorPayload`/`parseFrame` 保留
    details/suggestion 并归一化）；`GateDeniedError` 改继承 `CommandError` 并透传
    `details`/`suggestion`；`ChannelRequiredError` 仍直接继承 `PQError`；
    `PlaceOrderInconsistentError` 仅继承 `PlaceOrderError`（带 `resyncRequired`/`resyncHint`）。
  - 低层协议构造器/词表校验/帧解析/子协议、幂等键生成器退出根导出（留在内部模块，
    协议/幂等测试走内部路径）；根面只保留客户端/配置/策略、`Req`/`Rsp`/`Event`/
    `SubscribeFilter` 与错误判别类。
  - 删除 `BarGenerator` / `updateTick` / `TickLike` 公开面（策略合成自理，原示例与
    测试删除）；文档同步原生 bar 订阅示例。
- 文档/示例：双语言示例与文档代码块统一为现行平铺 API（`discover` / `getBars` / `ensureMdSubscribed` / `placeOrder` / `cancelOrder` / `syncInit` / `syncConfirm` / `retryPlaceOrder` 等），并补齐行情订阅示例的默认 `channel`；明确桌面规格 §9 的 `pq.market` / `pq.trading` 嵌套门面**非当前承诺**（未实现）。
- 迁移：把原「省略 channel」或「裸 label」的调用改为显式 gateway id（或配置默认 channel）。
- 旧 REST `kline` 的 `source` 改为必填：`kline(symbol, source, period?, limit?, beginDate?, endDate?)`；
  缺/空/词表外本地抛 `PQError` 且不发请求，不再缺省 auto（服务端 `source` 必填，缺/空 `malformed`）。

## 0.5.0

### S4 统一门面新增七方法 + `UnsupportedFeatureError`（additive）
- `PQClient` 新增：`ensureMdSubscribed` / `getBars` / `getSecurityList` / `getF10` /
  `getFinance` / `getXdxr` / `getChannelCaps`；均经 `POST /api/v1/cmd`、返回 `Json`；
  `kline(...)` 保留不改义。
- `UnsupportedFeatureError extends CommandError`（根导出只提供本名，不提供别名）：
  `code=="unsupported"` 或老 server 未知命令时抛，message
  原样透传服务端文案（老 server 提示升级桌面端）；`ERROR_CODES` 追加 `unsupported`。
- `getChannelCaps` 无参应答进程内缓存、连接状态变化失效；`channel` 参数对任意
  label 开放（`default` / `push`），切换供数方只改 `channel` 值。

### kline range 查询（同步桌面端）
- `PQClient.kline` 签名：`kline(symbol, source, period = "M1", limit?, beginDate?,
  endDate?)`；第 3 位置参语义为 `limit`；`beginDate`/`endDate` 映射 wire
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
- 旧形带 asset 前缀（`{asset}.order:...` 等）一律拒收：客户端协议校验对
  topic/pattern 抛 `PQError`（文案点明交易类须无 asset 前缀）；`fut.*` 通配
  不再罩住交易事件。
- `Strategy` 事件分发适配单段 head：`order:*` / `trade:*` / `position:*` /
  `account:*` 正确路由到 `onOrder` / `onTrade` / `onPosition` / `onAccount`；
  `Strategy.topics` 缺省与示例统一新形。
- 公开契约同步：`docs/contract.md` §3.14、`docs/strategy-api/README.md`、
  `docs/topics.md` 与 `schema/envelope.event.json` / `schema/subscribe.params.json` /
  `schema/order.json`。

### Token 管理与订阅退订
- 新增 `deleteToken(id)`（命令 `token_delete`，admin 级）：物理删除 token，
  不留墓碑、id 可复用（W-10 起仅未用于下单的 id 可复用）；保留行/保护行拒。与 `revokeToken(id)`（`token_revoke`，撤销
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
- `hello` 参数只发 `md_source`（插件 `manifest` 保留在内部协议层 hello 构造器）；
  hello 应答不再回显身份字段。
- WS 鉴权改为握手子协议 `Sec-WebSocket-Protocol: pq.v1,
  pq-token.<base64url(token)>`：`new WebSocket(url, protocols)` /
  `webSocketFactory(url, protocols)`，**删除 URL query token**（绝不拼入 URL）；
  子协议与 base64url 构造收敛到内部协议模块单一落点。
- REST 请求恒带 `Authorization: Bearer <token>`（GET 与 POST /api/v1/cmd 同一套）。
- 鉴权恒开（无 loopback 免鉴权口径）。

### 订阅过滤与命令面
- `connect(topics?, filter?)` / `subscribe(topics, filter?)` / `Strategy.filter`：
  `filter{account?, asset?, kind?}` 字符串数组，字段内 OR、字段间 AND；未知键 /
  空数组 / asset·kind 词表外 / 非字符串本地抛 `PQError`（fail-closed）。filter 为
  pre-seq 会话级配置，切换须重订阅（触发 `full_resync`）；重连沿用当前 `session` +
  `last_seq` + 当前 `filter`。
- 内部协议模块新增 hello/subscribe 构造、filter 校验、子协议与 base64url 构造（单一落点）。
- 新增 admin 级 token 管理方法：`createToken({id,name?,permission?,token?})` /
  `getTokens()` / `updateToken(...)` / `getTokenSecret(id)`（命令
  `token_secret_get`，唯一明文出声面）/ `revokeToken(id)`。
- 幂等键生成器种子改 session，键形状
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
