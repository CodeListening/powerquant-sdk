# powerquant CHANGELOG

版本政策：SemVer；破坏性变更须升 major 或按契约 `v2` 同步，弃用别名至少保留 1 个 minor。

### 契约测试与行为缺口修复（R13，0.5.0 开发段内，信封仍 v1）

- **共享契约向量消费测试**：新增 `python/tests/test_fixture_contract.py` 消费 `fixtures/contract/strategy-api-cases.json` 101 例与 14 条错误 details 样本（`jsonschema` 校验入站帧 + 真实错误映射），含 4 个负断言红测。
- **策略 DTO 收紧**：`validate_md_permission_policy` 要求 `policy` 非 `null`、`pending` 可空或同形 5 键、`source` 仅 `server`/`cache`/`default`；`policy` 容忍 `qps_burst` 与未知扩展；`MdPermissionSummary` 6 键摘要单独校验。
- **手动订阅拒绝后不丢原集合**：`subscribe()` 先校验成功再写 `topics`/`filter`/`channel`；被拒保留原集合与一致态，重连只重发已确认集合（`test_r13_manual_subscribe_rejected_keeps_confirmed_set_and_replays_only_x`）。
- **握手 401/403 优先**：`_rest_probe_gate` 探活失败/超时不再遮蔽已知握手 401/403（仍抛 `GateDenied` 不重连）；新增 `_ws_handshake_status` 兼容 websockets 13 `InvalidStatusCode.status_code` 与新版 `InvalidStatus`；`connect()` 空 `topics` 只建 WS 不发空 `subscribe`。
- **旧桌面端兼容与文案**：新增 `python/tests/test_r13_gaps.py`（长通道 id + 嵌套 `remote_error` + 未知 `meta` 透传、三态分支、旧桌面端五格、继承链）；修正 `get_md_permission_policy` 文档/注释中「查询本身要求 `md:api`」误述；真实行情命令（`md_subscribe`/`ensure_md_subscribed`/`get_bars`）覆盖 `forbidden + scope_denied` 对象、`except` 顺序与请求不重发。**真实旧版本包未实跑，跨版本兼容标注「未确认」**。

### 行情权限策略与登录门（R10，同步桌面端契约，additive）

- **新增权限策略查询**：`get_md_permission_policy()`（严格空 `params`；成功应答 13 键，新增 DTO `MdPermissionPolicy`（5 键）/ `MdPermissionPolicyView`（13 键）/ `MdPermissionSummary`（6 键摘要）；缺键或错型抛 `ProtocolError` 不静默补 0；无可用策略回 `unreachable`，`details={scope:"market_data",reason:"policy_unavailable",op:"get_md_permission_policy"}` 经 `CommandError.details` 原样透传，不映射 `UnsupportedFeature`；旧桌面端回 `malformed`「未知命令」原样透传）。
- **新增错误码 `subscription_limit`**：新增 `SubscriptionLimitError(CommandError)`（附 `limit_type`/`limit`/`used_symbols`/`requested_new_symbols`/`policy_version` 属性；容量上限非时间限流，无 `retry_after`/`kind`）；`ERROR_CODES` 词表追加（17 码）；被拒命令不自动重放。
- **身份/权限闸与登录门**：`GateDenied` 新增 `reason`（取 `details.reason`，如 `need_login` / `scope_denied`），`details`/`suggestion` 原样保留；REST 401/403、WS 握手 401、WS 关闭码 `1008`（含 `need_login`）统一归类 `GateDenied` 并停止自动重连；握手不可读时先 `GET /api/v1/status` 探活（401/403 → `GateDenied`，不可达才退避重连）；订阅被拒（`malformed`/`subscription_limit`/`forbidden`/`unauthorized`）不自动重放；403 `scope_denied` 不循环扫码；收到 1008 时在途 `hello`/`subscribe` 立即以 `GateDenied` 失败。
- **历史只取 final 与通道名兼容**：`get_bars` 不暴露 `include_forming`（桌面默认 `false`，只返回 final）；`meta` 的 `loading`/`partial`/`remote_error`/`note` 等 additive 键原样透传；旧长通道名输入兼容、输出规范短三段（客户端不做名称归一）。
- **契约镜像与测试**：`docs/strategy-api/*` 与 `fixtures/contract/strategy-api-cases.json` 随桌面端同步；`python/docs/api.md`、README、mock（1008 / subscribe 拒 / 401/403 details）与测试同步。版本号仍为 `0.5.0`（标签不动）。

### 历史归属收敛（W-10，破坏性变更，服务端主导）

- 服务端拒收旧形订单 `source`（`strategy:<id>@<hash8>`），存量历史须先离线迁移（`ops/w10_migrate.py`）；`tokens.json` 根级 `used_ids` 使已用于下单的 token id 撤销/删除后均不可复用（缺失/损坏 fail-closed）。SDK 不生成旧形 `source`、不调用 token 管理命令，调用代码无需改动。
- mock/测试旧形成功语料（`strategy:mock@deadbeef`）改为新形 `strategy:mock`；`docs/strategy-api/` 与 `fixtures/contract/strategy-api-cases.json` 镜像同步（`token-delete` 新注记、`token-create-occupied-id-rejected` 向量）。

### 拒绝 `source` 自报（W-9，破坏性变更）

- `place_order` 请求拒绝任意 `source` 字段（含 `null`/空串/等于本人/冒名/非字符串），一律 `malformed`（票据门之前零副作用）；写入 `source` 恒由服务端按凭证/连接身份绑定，无改绑兼容分支、无 `strategy.source_self_report` 审计与应答 `source_self_report` 字段。SDK 发单形状不变、不发 `source`；`mock_server.py` 同步拒收并补负向测试。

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

- 双包只留单一 `place_order` / `placeOrder`：删除 `futures_order` / `stock_order`
  （`futuresOrder` / `stockOrder`）糖衣与 `FuturesOrderParams` / `StockOrderParams`；
  `offset` 显式必填、删除默认 `"open"` 本地补齐（`None`/`null` 表示 wire 不发 `offset` 键，
  股票由服务端按 direction 派生并过滤显式值；`volume` 期货=手、股票=股）。
- 删除 `place_order` 公开 `sync_ticket` / `syncTicket` 入参：票据为内部状态，SDK 内部
  自动签票/续票（服务端 wire 发字符串票）。
- 公开一处 `retry_place_order` / `retryPlaceOrder`，仅接受 `RetryContext`（原账户、
  原 `client_order_id`、原订单参数）；删除仅键旧签名、overrides 覆盖参数重试与
  `Strategy.retry` / `Strategy.retryPlaceOrder`；`Strategy` 不再转发下单/重试，只用 `client`。
- `UnknownOutcome` / `UnknownOutcomeError` 携带同一 `context: RetryContext` 与订单键；
  先按原账户+原键复核，再同上下文同键重试（禁止换键补发）。
- 删除客户端交易工具 `close_position` / `flatten_all`（`closePosition` / `flattenAll`）；
  持仓规则与执行真源在服务端，平仓用 `place_order` 显式传方向/`offset`/手数。
- 按键复核 `get_order_by_client_id` 保持显式账户；测试/mock 同步新形状与幂等去重断言。
- Codex 复核返工补充：`RetryContext` 为发单时捕获的不可变快照（回执/异常同引用；只认本客户端
  SDK 签发对象，改键/复制/重建副本拒且零请求；跨重连可用）；TS 八键自有键校验；显式
  `client_order_id` 空白/首尾空白/超长在首次签票前拒；发单后回包截断/读体超时/缺字段/身份错配
  转按键对账，对账 `rejected` 与同键重放 `rejected/unknown` 正确分流；TS 市价须显式
  `orderType:"market"`（空价仅市价补 0、非市价缺价签票前拒、显式限价 0 合法）；显式重试强制完整
  重签新票（普通新单保留有效票复用）；策略/示例未知结果冻结原意图不换键（far_pair/探针/示例）。

### 历史读切换（W-5，同步桌面端契约）

- 删除 `PQClient.kline()` 与 `PQClient.quote()` 便捷面（旧 REST `/api/v1/kline`、`/api/v1/quote` 消费者迁空）。
- `get_bars(symbol, period="D1", *, channel=None, limit=None, begin_date=None, end_date=None)` 删除 `source` 参数（服务端拒绝显式 `source` 含 `auto`）；零历史行服务端回 `empty`（`CommandError(code="empty")`，不再返回 `ok` 空页）；最新 final bar 取同实例 `limit=1` 尾行。
- 新增 `get_snapshots(symbols, *, channel=None)`（`POST /api/v1/cmd` `get_snapshots`，显式三段 `channel`）。

### 路由强制显式三段 ID（W-4，同步桌面端契约）

- 行情 `channel` 唯一口径 = 三段 gateway id `md:<type>:<label>`；裸 label / 两段 /
  旧别名一律服务端 `malformed`「通道不存在」，SDK 以 `CommandError` 透出。
- 删除 `ClientConfig.default_channel` / `PQClient.default_channel` / `Strategy.default_channel`
  与 `Strategy.md_source`；`ClientConfig` 删 `md_source`，`PQClient` 删 `md_source` 属性，
  `_resolve_channel` 改 `_require_channel`（只认显式参数，缺失/空白本地抛
  `ChannelRequiredError`，不发请求）；`Strategy` 新增 `channel` 类属性（`run()` 传给
  `client.start(..., channel=...)`）。
- `get_channel_caps(*, channel=None)` 删 `gateway` 参数；`build_hello_params()` 只构造
  可选 `manifest`（`md_source` 删）；`ensure_md_subscribed` / `get_bars` / `get_detail` /
  `get_security_list` / `get_f10` / `get_finance` / `get_xdxr` / `quote` / `subscribe` 同口径。
- 文档（`README`、`docs/{api,guide,01-行情订阅策略,02-Bar合成与订阅规则}.md`、仓库
  `docs/*` 与 `docs/strategy-api/*` 镜像）与示例（`examples/*.py`）改显式三段 `channel`；
  测试同步。

## 0.6.0

### BREAKING CHANGE — channel 必填 + 复合身份（stock-local1 / stock-local2）
- `ensure_md_subscribed` / `get_security_list` / `get_f10` / `get_finance` /
  `get_xdxr` 不再支持 `channel=None` 静默落 `default`：未传 `channel` 且未配置
  `ClientConfig.default_channel` / `PQClient.default_channel` 时，本地抛
  `ChannelRequiredError`（`PQError` 子类，非 `CommandError`），**不发请求**；与
  `UnsupportedFeature(CommandError)`（目标通道无能力）严格区分。
- 通道唯一身份 = `(channel_type, label)`，对外为 gateway id 全形 `type:label`
  （内置 `stock-local1:default` / `stock-local2:default`；两通道 label 可同名 `default`）。
  裸 label 同名歧义由服务端回 `malformed`、SDK 以 `CommandError` 透出，客户端不判歧义。
- 新增 `ClientConfig.default_channel` 与可写属性 `PQClient.default_channel`（gateway id
  全形；空白视同未配置），解析顺序 = 显式参数 > 默认 > `ChannelRequiredError`，
  `params["channel"]` 恒带解析值；与 `md_source` 语义不同、互不干扰。
- `ensure_md_subscribed` 不再先懒查 `get_channel_caps` 再决定，直接发 `md_subscribe`；
  `get_channel_caps` 改为忠实直通（每次直取服务端应答、无客户端缓存与连接态失效、
  不做字段解释/过滤/合成），移除 0.5.0 落地的 caps 缓存。无参「列出全部通道」保留、
  不套用默认 channel；显式 `channel=""`/空白本地拒 `ChannelRequiredError`。
  `get_bars` 同步纳入 `channel` 必填（显式 gateway id 或默认 channel，缺能力服务端直接报错、不回退选源）；`subscribe(topics)`（跟随既有显式行）签名与语义不变；
  SDK 除 `default_channel` 外无跨调用隐含状态。
- **SDK 根面删减（BREAKING）**：
  - `PQClient.kline` 删除 `count` 参数/弃用别名与哨兵区分逻辑，只认 `limit`
    （缺省 100；`None` 省略键；显式 `limit=100` 正常发送）；测试改验 `limit` 形。
  - 根导出移除低层协议件与幂等键生成器（`ENVELOPE_VERSION`/`ERROR_CODES`/`PERIODS`/
    `TOPIC_ASSETS`/`TOPIC_KINDS`、`build_hello_params`/`build_subscribe_params`/
    `validate_filter`/`validate_pattern`/`validate_topic`/`ws_subprotocols`/
    `parse_frame`、`ClientOrderIdGenerator`）及 `BarGenerator`；保留 `Req`/`Rsp`/`Event`、
    `ClientConfig`/`DiscoverResult`/`PlaceReceipt`/`PQClient`/`Strategy` 与错误判别类。
    低层件留在内部模块（协议/幂等测试改走内部路径）。
  - 错误基类与 payload 对齐：`ChannelRequiredError` 改继承 `PQError`（不再继承
    `ValueError`，仍非 `CommandError`）；`GateDenied` 继承 `CommandError` 并补齐
    `details`/`suggestion`；`PlaceOrderInconsistentError` 仅继承 `PlaceOrderError`
    （不再继承 `SyncInconsistentError`，保留 `resync_required`/`resync_hint`）；
    `rsp_error_payload` 与 REST/WS 错误路径统一规范化 `code/message/details/suggestion`。
  - 文档/测试同步：`README`/`api.md`/`guide.md`/`01-*` 清理 `count` 与 `BarGenerator`
    宣传（guide 改原生 bar 订阅示例）；协议测试走内部模块路径。
- 文档/示例：双语言示例与文档代码块统一为现行平铺 API（`discover` / `get_bars` / `ensure_md_subscribed` / `place_order` / `cancel_order` / `sync_init` / `sync_confirm` / `retry_place_order` 等），并补齐行情订阅示例的默认 `channel`；明确桌面规格 §9 的 `pq.market` / `pq.trading` 嵌套门面**非当前承诺**（未实现）。
- 迁移：把原「省略 channel」或「裸 label」的调用改为显式 gateway id（或配置默认 channel）。
- 旧 REST `kline` 的 `source` 改为必填：`kline(symbol, source, period="M1", limit=100, *, ...)`；
  缺/空/词表外本地抛 `ValueError` 且不发请求，不再缺省 auto（服务端 `source` 必填，缺/空 `malformed`）。

## 0.5.0

### S4 统一门面新增七方法 + `UnsupportedFeature`（additive）
- `PQClient` 新增：`ensure_md_subscribed(symbols, *, channel=None, source=None)`、
  `get_bars(symbol, period="D1", *, channel=None, limit=None, begin_date=None, end_date=None, source=None)`、
  `get_security_list(*, channel=None, market=None, kind=None, q=None, limit=None, offset=None)`、
  `get_f10(symbol, *, channel=None, section=None)`、`get_finance(symbol, *, channel=None)`、
  `get_xdxr(symbol, *, channel=None)`、`get_channel_caps(*, channel=None, gateway=None)`；
  均经 `POST /api/v1/cmd`、原样返回应答 `data` 的 dict；`kline(...)` 保留不改义。
- `UnsupportedFeature(CommandError)`：`code=="unsupported"` 或老 server 未知命令时抛，
  message 原样透传服务端文案（老 server 提示升级桌面端）；`ERROR_CODES` 追加 `unsupported`。
- `get_channel_caps` 无参应答进程内缓存、连接状态变化失效；`channel` 参数对任意
  label 开放（`default` / `push`），切换供数方只改 `channel` 值。
- 文档与测试（`mock_server` 七命令臂 + unsupported/old_server 开关、双包同步签名检查）同波。

### kline range 查询（同步桌面端）
- `PQClient.kline` 新参数形：`limit` + `begin_date`/`end_date`（epoch ms，半开 `[begin, end)`）。
- `limit` 缺省仍发 `limit=100`（旧缺省行为不变）；`limit=None` 省略该键（不截断）；
  正整数校验、`begin_date`/`end_date` 非负整数且 `begin <= end`（bool 不算整数），
  违规本地抛 `ValueError`。
- 应答新形：`actual_begin_ts`/`actual_end_ts`（data 与 meta 双份，空为 `null`），删除
  `count_requested`/`count_returned`/`meta.coverage`；空结果改为 `ok` 空页
  （`bars: []`，`actual_begin_ts`/`actual_end_ts` 为 `null`），不再抛 `empty`。
- 文档（`docs/api.md`、`docs/guide.md`、`docs/01-行情订阅策略.md`、README、OpenAPI）
  同步新口径；单测覆盖缺省 limit、位置参、begin/end 透传、非法参数拒、`limit=None`
  省略键；`mock_server` 的 `/api/v1/kline` 应答补 `actual_begin_ts`/`actual_end_ts`
  与 `meta{gaps,actual_*}`。

## 0.4.0（BREAKING）

### Topic 硬切（破坏性）
- 交易/账户四类事件 topic 改为**单段 head、无 asset 前缀**：`order:<symbol>` /
  `trade:<symbol>` / `position:<account>` / `account:<account>`（通配订阅形
  `order:*` / `trade:*` / `position:*` / `account:*`）；`*` 只允许订阅面最后一段
  整段，交易类 rest 恰 1 段（无 period）。
- 旧形带 asset 前缀（`{asset}.order:...` / `{asset}.trade:...` /
  `{asset}.position:...` / `{asset}.account:...`）一律拒收：客户端协议校验对
  topic/pattern 本地抛 `ValueError`（文案点明交易类须无 asset 前缀）；
  `fut.*` 通配不再罩住交易事件。
- `Strategy.topics` 缺省、全部示例与公开文档统一新形（`order:*` / `trade:*` /
  `position:*` / `account:*`）；`Event.kind` / `Event.symbol` 对无 asset 前缀
  head 正确解析。
- 公开契约同步：`docs/contract.md` §3.14、`docs/strategy-api/README.md`、
  `docs/topics.md` 与 `schema/envelope.event.json` / `schema/subscribe.params.json` /
  `schema/order.json`。

### Token 管理
- 新增 `PQClient.delete_token(id)`（命令 `token_delete`，admin 级）：物理删除
  token，不留墓碑、id 可复用（W-10 起仅未用于下单的 id 可复用）；保留行/保护行拒。
- 与 `revoke_token(id)`（命令 `token_revoke`，撤销并留墓碑、墓碑期间 id 不复用）
  语义区分，文档与权限口径同步（`docs/strategy-api/README.md`、`docs/api.md`、
  `docs/guide.md`）。

### 文档 / 示例 / 测试
- README、`docs/api.md`、`docs/guide.md` 等公开文档同步 0.4.0 版本、topic 新形与
  `delete_token` 说明；补充幂等注册表 `idem_state.json` 重启恢复与损坏/
  版本未知 fail-closed 口径。
- `tests/test_docs_examples.py` 版本断言改为 0.4.0，CHANGELOG 检查覆盖 0.4.0 与
  0.3.0；`tests/test_protocol.py` / `tests/test_client_mock.py` 覆盖新 topic 执法与
  token 管理命令。

## 0.3.0（BREAKING）

### 身份与鉴权（破坏性）
- **身份 = token id**：删除 `strategy_id` / `instance_id` 字段、类属性与 hello 自报；
  订单 `source` 由服务端按握手验签 token 归因为 `strategy:<token-id>`（旧
  `strategy:<id>@<hash8>` 仅服务端只读兼容，SDK 永不生成；W-10 起服务端拒收旧形，存量须先离线迁移）。`Strategy.strategy_id`
  删除；`Strategy.instance_id` → `session`；`Strategy` 新增 `filter`。
- `ClientConfig`：删 `strategy_id` / `instance_id`，新增 `session`（缺省自动生成
  `pq-<8hex>`，连接实例内稳定，兼作幂等键前缀）。
- `hello` 参数只发 `md_source`（插件 `manifest` 保留在内部协议层 hello 构造器；
  SDK 客户端不发送 `strategy_id` / `instance_id`）；hello
  应答不再回显身份字段。
- WS 鉴权改为握手子协议 `Sec-WebSocket-Protocol: pq.v1,
  pq-token.<base64url(token)>`（`websockets` `subprotocols` 参数）；**彻底删除
  `?token=` 与 WS 握手头**；子协议构造收敛到内部协议模块单一落点。
- REST 请求恒带 `Authorization: Bearer <token>`（GET 与 POST /api/v1/cmd 同一套）。
- 鉴权恒开（无 loopback 免鉴权口径）；`unauthorized` / `forbidden` 语义保持
  `GateDenied`。

### 订阅过滤与命令面
- `PQClient.subscribe(topics, filter=None)` / `start(topics, filter=None)`：
  `filter{account?, asset?, kind?}` 字符串数组，字段内 OR、字段间 AND；省略字段 =
  不约束；空数组 / 未知键 / asset/kind 词表外本地 `ValueError`（fail-closed）。
  filter 为 **pre-seq 会话级配置**，变更须重订阅（触发 `full_resync`）；重连由
  `subscribe.session + last_seq + 当前 filter` 续传。
- 内部协议模块新增 hello/subscribe 参数构造与 filter/子协议校验（构造单一落点）。
- 新增 admin 级 token 管理方法：`create_token(id, *, name, permission, token)` /
  `get_tokens()` / `update_token(id, *, name, permission, token)` /
  `get_token_secret(id)`（命令 `token_secret_get`，唯一明文出声面）/
  `revoke_token(id)`；`permission` 词表 `readonly` / `trade` / `admin`（新建缺省
  `readonly`）。
- 幂等键生成器前缀从 strategy_id 改 session，键形状
  `<session>/<yyyymmdd>/<rand6>/<seq:04d>` 不变。

### 文档 / 示例 / 测试
- README、`docs/api.md`、`docs/guide.md`、`docs/01-*`、`docs/02-*`、全部
  `examples/*.py` 同步新契约（`two_strategies_demo.py` 改为 token id 归因）。
- `tests/mock_server.py`：按 WS 子协议取 token 验签（缺失/非法 401）、校验 REST
  Bearer、实现 token 管理命令与 admin 权限；`test_protocol` / `test_client_mock` /
  `test_strategy_lifecycle` / `test_sdk_sync` / `test_docs_examples` 全量同步，
  新增 filter / token 命令 / 子协议 / 重连续传协议测试。

## 0.2.0

### 契约 / 传输（REST-first）
- 全部命令（`place_order` / `cancel_order` / 查询）默认走 REST `POST /api/v1/cmd`；
  WS 只保留 `hello` / `subscribe` / `unsubscribe` / `ping` + 事件接收与补发。
- `PQClient.request(cmd, params, *, transport="rest"|"ws")`：缺省 `rest`；
  `ws` 仅合法于 hello/subscribe/unsubscribe/ping，其余命令本地抛
  `CommandError`（不发网络）。
- 新增 `PQClient.subscribe(topics)` / `unsubscribe(topics=None)`（内部 WS）。

### 资金安全修复
- 对账 `_reconcile` 使用真实下单 `account`（此前误用幂等键 session 前缀，永远查错账户）。
- `PlaceReceipt` 增原单参数（`account/inst/direction/offset/order_type/price/volume`）；
  `retry_place_order(receipt, **overrides)` 无 overrides 完整还原原单，空默认不再产生非法单。
- 幂等键格式改为 `<prefix>/<yyyymmdd>/<rand6>/<seq:04d>`（rand6 每生成器实例随机），
  跨进程/重启同日首键不再撞键。
- `resync` 三路（accounts/positions/orders）任一失败 → `consistent=False` 且禁止下单，
  `on_resync` 载荷带 `partial/failed/errors`；不再 `suppress` 吞失败。
- 启动序改为 hello → subscribe → REST 快照校准 → 成功才置 `consistent=True`。
- `place_order` 本地 `request_timeout` / 传输异常进入分歧窗口按键对账（仍未知抛
  `UnknownOutcome`）；`close()` 失败全部在途请求（含 REST 在途协程），不悬挂。

### 错误层次
- 新增 `CommandError(code, message, cmd=None)` 基类；`PlaceOrderError` 降为订单专用子类
  （保留 `client_order_id`）；`GateDenied` 继承 `CommandError` 并补齐 `.message`/`.code`。
- `__all__` 补齐公开错误/配置/回执与帧解析/周期常量（低层协议件现为内部模块，见 0.6.0）。

### 生命周期 / 健壮性
- `Strategy.run` `try/finally` 保证异常/Ctrl-C 也执行 `on_stop` + `client.close`；
  回调内 `stop()` 不再自等 5s；启动未一致时不抢跑 `on_start`。
- raw 事件回调异常记日志（含回调标识与异常）并继续泵；内部帧解析器对畸形帧记日志丢弃不崩泵。
- `rest_cmd` `req_id` 每次唯一。
- `ping_timeout` 接线：入站帧静默超过阈值判死重连（`0` 关闭，缺省 30s）。

### 接口补齐
- 新增 `unsubscribe`、`get_trades`、`get_position_details`、`get_account_instruments`、
  `get_order(order_id)`、`PERIODS`（canonical 14 档周期常量）、市价单
  （`order_type="market"` + `price=None` → 线缆 0.0）、`close_position(account, inst, volume=None)`、
  `flatten_all()`（Beta）。
- `py.typed` 类型标记；`Strategy.place_order/retry` 返回注解补全；`rest_get(path, params=None)` 文档签名对齐。

### 文档 / 测试 / 门禁
- README 5 分钟示例修正（`.wait()` 不存在）；`examples/readonly_gate.py` 异常类型对齐
  （REST 403 → `GateDenied`）；SDK 文档同步键格式/通道分工/错误层次；新增本 CHANGELOG。
- 测试不再依赖 `pytest-asyncio`（conftest 直接跑协程用例，消除 `asyncio_mode` 未知配置警告）；
  仓库门禁新增 SDK pytest 步骤。
