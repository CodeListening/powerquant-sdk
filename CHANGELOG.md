# Changelog

两套 SDK 自 `0.3.0` 起同版本发布；详细变更见各包 CHANGELOG：

- Python SDK：[`python/CHANGELOG.md`](python/CHANGELOG.md)
- TypeScript SDK：[`ts/CHANGELOG.md`](ts/CHANGELOG.md)

### 契约测试与行为缺口修复（R13，0.5.0 开发段内，信封仍 v1）

- **共享契约向量消费测试**：Python `python/tests/test_fixture_contract.py` 与 TS `ts/tests/fixture_contract.test.ts` 共读 `fixtures/contract/strategy-api-cases.json`（101 例：data/error 互斥、键集合与精确值、类型、禁键、`req_id`/`cmd`、`transport` 归类、HTTP 状态映射）与 14 条错误 details 样本（经 SDK 真实入站解析与错误映射原样消费），含 4 个负断言红测（删键 / 加禁键 / 换 `op` / 篡改 HTTP 状态）。
- **策略 DTO 收紧**：双端 `MdPermissionPolicyView` 校验 `policy` 不得为 `null`、`pending` 可空或同形 5 键、`source` 仅 `server`/`cache`/`default`（TS 新增 `MD_POLICY_SOURCES`）；`policy` 容忍旧 `qps_burst` 与未知扩展并原样保留；`MdPermissionSummary` 6 键摘要单独校验。
- **手动订阅拒绝后不丢原集合**：双端 `subscribe()` 请求成功后才写入已确认 `topics`/`filter`/`channel`；被拒（如 `subscription_limit`）保留原集合与 `consistent` 态，断线重连只重发已确认集合（被拒集合累计只发送一次）。
- **TS `connect()` 空 `topics`**：对齐 Python，只发 `hello` 建 WS、不发空 `subscribe`。
- **握手 401/403 优先**：Python 已知 WS 握手 401/403 时即使 REST `GET /api/v1/status` 探活失败/超时也抛 `GateDenied` 并停止重连（探活只补信息，不遮蔽已知拒绝；兼容 websockets 13 `InvalidStatusCode.status_code` 与新版 `InvalidStatus`）。TS 浏览器拿不到握手状态，只在探活 401/403 时归闸（不宣称识别所有握手失败）。
- **旧桌面端兼容测试**：双端补 `get_bars` 长通道 id（`md:stock-local1:default`）+ 嵌套 `remote_error` + 未知 `meta` 键透传 + 同桶 final + 三态分支；新 SDK→旧桌面端四格（旧 meta 不伪造缺失键 / 缺策略命令 `malformed` 原样透传且不重发 / 未知错误码兜底通用 `CommandError` / 信封 `v=2` 拒绝且不重发 / 空授权 `discover()` 原样保留）；TS 补齐与 Python 同等的旧桌面 malformed 原样透传断言。**真实旧版本包未实跑，跨版本兼容标注「未确认」**（见 `docs/versioning.md`）。
- **文案与真实行情 `scope_denied`**：修正文档/注释中「`get_md_permission_policy` 查询本身要求 `md:api`」的误述（桌面端该查询不设 `md:api` 门）；单元测试改用真实行情命令（`md_subscribe`/`ensure_md_subscribed`/`get_bars`）覆盖 `forbidden + scope_denied` 对象、`GateDenied`/`CommandError` 继承与 `except` 顺序。

### 行情权限策略与登录门（R10，同步桌面端契约，additive）

- **新增权限策略查询**：双包新增 `get_md_permission_policy()` / `getMdPermissionPolicy()`（严格空 `params`；成功应答 13 键，新增 DTO `MdPermissionPolicy`（5 键）/ `MdPermissionPolicyView`（13 键）/ `MdPermissionSummary`（6 键摘要）；缺键或错型抛 `ProtocolError` 不静默补 0；无可用策略回 `unreachable`，`details={scope:"market_data",reason:"policy_unavailable",op:"get_md_permission_policy"}` 由 `CommandError.details` 原样透传，不映射 `UnsupportedFeature`；旧桌面端回 `malformed`「未知命令」原样透传）。
- **新增错误码 `subscription_limit`**：Python / TS `SubscriptionLimitError`（`CommandError` 子类，附 `limit_type`/`limit`/`used_symbols`/`requested_new_symbols`/`policy_version`（TS 驼峰）属性；容量上限非时间限流，无 `retry_after`/`kind`）；`docs/strategy-api/schema/envelope.rsp.json` 与协议词表同步追加（17 码）。
- **身份/权限闸与登录门**：`GateDenied` / `GateDeniedError` 新增 `reason`（取 `details.reason`，如 `need_login` / `scope_denied`），`details`/`suggestion` 原样保留；REST 401/403、WS 握手 401、WS 关闭码 `1008`（含 `need_login`）统一归类 `GateDenied` 并停止自动重连；握手不可读时先 `GET /api/v1/status` 探活（401/403 → `GateDenied`，不可达才退避重连）；被拒命令（含 `subscription_limit` / 订阅被拒）不自动重放；403 `scope_denied` 不循环扫码。
- **WS 1008 在途请求立即失败**：Python 收到 1008 时以 `GateDenied` 立刻失败在途 `hello`/`subscribe`（不再等请求超时误判普通断线）；TS 同步归类。
- **历史只取 final 与通道名兼容**：`get_bars` / `getBars` 不暴露 `include_forming`（桌面默认 `false`，只返回 final）；`meta` 的 `loading`/`partial`/`remote_error`/`note` 等 additive 键原样透传；旧长通道名输入兼容、输出规范短三段（客户端不做名称归一）。
- **契约镜像与测试**：`docs/strategy-api/{openapi,asyncapi}.yaml`、`README.md`、11 份 `schema/*.json` 与 `fixtures/contract/strategy-api-cases.json` 与桌面端逐字节同步（对拍 `matched 14 contract files`）；Python 与 TS 补权限策略/错误类/登录门/1008/探活/不重放/通道与 `include_forming` 双端测试，mock 支持 1008、subscribe 拒绝与 401/403 details。版本号仍为 `0.5.0`（标签不动）。

### 历史归属收敛（W-10，破坏性变更，服务端主导）

- 服务端拒收旧形订单 `source`（`strategy:<id>@<hash8>`）：解析/装载/提交入口一律 malformed/fail-closed，存量历史须先经离线迁移 `ops/w10_migrate.py`（只读预检 + 强证据映射 + 最小写集原子替换）；SDK 永不生成旧形 `source`，调用代码无需改动。
- `tokens.json` 根级 `used_ids` 持久占用已进入下单流程的 token id：撤销/物理删除/清账/淘汰不释放，重建按重复 id 拒绝；缺失/损坏占用信息 fail-closed。`token_delete` 物理删除后仅未用于下单的 id 可复用。
- 双仓镜像同步：`docs/strategy-api/` 与 `fixtures/contract/strategy-api-cases.json` 逐字节一致（含 `token-delete` 新注记与 `token-create-occupied-id-rejected` 向量）；mock 旧形成功语料改新形 `strategy:mock`。

### 拒绝 `source` 自报（W-9，破坏性变更）

- `place_order` 请求拒绝任意 `source` 字段（含 `null`/空串/等于本人/冒名/非字符串），一律 `malformed`（票据门之前零副作用）；写入 `source` 恒由服务端按凭证/连接身份绑定，无改绑兼容分支、无 `strategy.source_self_report` 审计与应答 `source_self_report` 字段。双包 wire 发单形状不变、不发 `source`；mock 同步拒收并补负向测试。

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

- 双包只留单一 `place_order` / `placeOrder`：删糖衣（`futures_order`/`stock_order` /
  `futuresOrder`/`stockOrder`）与 `close_position`/`flatten_all`（`closePosition`/`flattenAll`）；
  `offset` 显式必填、删默认 `"open"` 本地补齐；删公开 `sync_ticket`/`syncTicket` 入参，票据内部自动签票。
- 公开一处 `retry_place_order` / `retryPlaceOrder`，仅接受 `RetryContext`（原账户、原键、原订单参数）；
  删仅键/overrides/Strategy 转发；`UnknownOutcome` 携带同一 `context` 与订单键，先按原账户+原键
  复核再同键重试（禁止换键补发）。

### 历史读切换（W-5，同步桌面端契约）

- 删除双包 `kline()` / `quote()` 便捷面（旧 REST `/api/v1/kline`、`/api/v1/quote` 消费者迁空）；
  `get_bars` / `getBars` 删除 `source` 参数，零历史行服务端回 `empty`（`CommandError`），
  最新 final bar 取同实例 `limit=1` 尾行；新增 `get_snapshots` / `getSnapshots`（显式三段 `channel`）。
- `docs/strategy-api/*` 镜像与 `fixtures/contract/strategy-api-cases.json` 随桌面端同步。

### 路由强制显式三段 ID（W-4，同步桌面端契约）

- 对外行情通道引用唯一口径 = 三段 gateway id `md:<type>:<label>`（如 `md:ctp:default` /
  `md:stock-local1:default`）；裸 label、两段 `type:label`、旧别名（`official`、
  `ctp-default` 等）一律由服务端回 `malformed`「通道不存在」，SDK 以 `CommandError`
  透出，无隐式兜底。
- **删除默认 channel 与本地补齐**：`ClientConfig` / `PQClientOptions` / `Strategy`
  删 `default_channel` / `defaultChannel` / `md_source` / `mdSource`；`_resolve_channel` →
  `_require_channel`（只认显式参数，缺失/空白本地抛 `ChannelRequiredError`，不发请求）；
  `subscribe` / `ensure_md_subscribed` / `get_bars` / `get_detail` / `get_security_list` /
  `get_f10` / `get_finance` / `get_xdxr` / `quote` 同口径；`Strategy` 改以 `channel`
  类属性声明订阅通道（`run()` 传入启动）。
- **`get_channel_caps` 收窄**：删 `gateway` 双键参数（只认 `channel`，显式 `channel`
  须三段 id）；应答行 `id` 为三段 gateway id。
- **hello 选源退役**：`build_hello_params()` 只构造可选 `manifest`（`md_source` 参数删除）；
  hello 应答仅 `connected_ms`；示例与文档同步显式三段 `channel`。
- 文档 `docs/strategy-api/*` 镜像与 `fixtures/contract/strategy-api-cases.json` 随桌面端
  同步；`docs/{contract,topics,versioning,troubleshooting,architecture,quickstart}.md`、
  双包 README/CHANGELOG、`python/docs/*` 同步。

## 0.6.0

### BREAKING CHANGE — channel 必填 + 复合身份（stock-local1 / stock-local2）

- `ensure_md_subscribed` / `get_security_list` / `get_f10` / `get_finance` /
  `get_xdxr` 不再支持 `channel=None` 静默落 `default`：未传 `channel` 且未配置
  客户端默认 channel 时，本地抛 `ChannelRequiredError`（两端均 `PQError` 子类，非
  `CommandError`），**不发请求**；与 `UnsupportedFeature`（Python）/ `UnsupportedFeatureError`（TS）
  （目标通道无能力，`CommandError` 子类）区分。
- 通道唯一身份 = `(channel_type, label)`，对外为 gateway id 全形 `type:label`
  （内置 `stock-local1:default` / `stock-local2:default`；两通道 label 可同名 `default`）。
  仅传裸 label（如 `"default"`）在多类型同名时服务端回 `malformed` 歧义错误，
  须改传完整 gateway id。
- 新增可选配置 `ClientConfig.default_channel` / `PQClientOptions.defaultChannel`（值为
  gateway id），调用时自动填入 `params.channel`，线上必带 channel。
- `ensure_md_subscribed` 不再先懒查 `get_channel_caps` 再决定，直接发 `md_subscribe`；
  `get_channel_caps` 改为忠实直通（每次直取服务端应答、无客户端缓存、不做字段解释/
  过滤/合成），移除 0.5.0 落地的 caps 进程内缓存与连接态失效逻辑。无参「列出全部通道」
  保留、不套默认 channel，显式空/空白本地拒 `ChannelRequiredError`；`get_bars` 同步纳入 `channel` 必填（显式 gateway id 或默认 channel，缺能力服务端直接报错、不回退选源）；`subscribe(topics)`（跟随既有显式行）签名与语义不变。SDK 除 `default_channel` 外
  无跨调用隐含状态。
- **SDK 根面删减（BREAKING）**：
  - Python `PQClient.kline` 删除 `count` 参数/弃用别名与哨兵分支，只认 `limit`
    （缺省 100，`None` 省略键）；DT/文档同步。
  - TS 根导出删除 `UnsupportedFeature` 别名（只留 `UnsupportedFeatureError`）；
    两端错误 payload 统一 `code/details/suggestion` 归一化，`ChannelRequiredError`
    两端直接继承 `PQError`，`GateDenied`/`GateDeniedError` 继承 `CommandError`，
    `PlaceOrderInconsistentError` 仅继承 `PlaceOrderError`（带 `resync_required`/`resync_hint`）。
  - 低层协议构造器/词表校验/帧解析/子协议、幂等键生成器退出根导出（留在内部模块，
    协议测试走内部路径）；根面只保留客户端/配置/策略、`Req`/`Rsp`/`Event` 与错误判别类。
  - 双包删除 `BarGenerator` / `update_tick` / `updateTick` 公开面（策略合成自理，
    原生 bar 订阅示例见 guide）。
- 迁移：把原「省略 channel」或「裸 label」的调用改为显式 gateway id（或配置默认 channel）。
- 旧 REST `kline()` 的 `source` 改为必填（不再缺省 auto）：Python
  `kline(symbol, source, period="M1", limit=100, ...)`、TS
  `kline(symbol, source, period?, limit?, beginDate?, endDate?)`；缺/空/词表外本地拒且不发请求。
  服务端 `/api/v1/kline`、`/api/v1/latest_bar` 的 `source` 必填（缺/空 `malformed`）。
- 文档/示例：双语言示例与文档代码块统一为现行平铺 API，补齐行情订阅示例默认 `channel`；明确桌面规格 §9 的 `pq.market` / `pq.trading` 嵌套门面**非当前承诺**（未实现）。

## 0.5.0

### S4 统一门面新增七方法 + `UnsupportedFeature`（additive，两包同步）

- 新增 A股行情与能力发现方法（Python / TS 同名同签名，均走 `POST /api/v1/cmd`、
  原样返回应答 `data`）：`ensure_md_subscribed` / `ensureMdSubscribed`、
  `get_bars` / `getBars`、`get_security_list` / `getSecurityList`、
  `get_f10` / `getF10`、`get_finance` / `getFinance`、`get_xdxr` / `getXdxr`、
  `get_channel_caps` / `getChannelCaps`；既有 `kline(...)` 保留不改义。
- `channel` 为通道 label（`stock-local1` 用 `default`、`stock-local2` 用 `push`），
  切换供数方只改 `channel` 值，方法表不变；`get_channel_caps` 无参应答在 Client 内
  缓存、连接状态变化失效。
- 新增 `UnsupportedFeature(CommandError)`（TS：`UnsupportedFeatureError`，`index.ts`
  只导出 `UnsupportedFeatureError`，不提供 `UnsupportedFeature` 别名）：`code=="unsupported"` 时抛它，
  message 原样透传服务端文案；老 server 回 `malformed`「未知命令」时显式抛出并提示
  升级桌面端，绝不返回空列表冒充成功。`ERROR_CODES` additive 追加 `unsupported`。
- 文档（`docs/{contract,topics,versioning}.md`、`python/docs/{api,guide}.md`）与
  Python/TS 双包测试同波同步；`docs/strategy-api/*` 镜像由 desktop 契约侧同步。

**两包同步升级到 `0.5.0`**：

- **kline 改 range 查询**：`GET /api/v1/kline` 删除 `count`，改 `limit`（正整数；
  省略 = 不截断）+ `begin_date`/`end_date`（epoch ms，半开 `[begin, end)`；负值/
  非整数/`begin > end` 为 malformed）；应答以 `actual_begin_ts`/`actual_end_ts`
  （data 与 meta 双份，空为 null）替代 `count_requested`/`count_returned`/
  `meta.coverage`；空结果改为 `ok=true, bars:[]`，不再抛 `empty`。
- **Python `PQClient.kline`**：缺省仍发 `limit=100`，`limit=None` 省略键；参数校验
  与校验顺序同 0.6.0（0.6.0 起只认 `limit`）。
- **TS `PQClient.kline`**：`kline(symbol, period?, limit?, source?, beginDate?, endDate?)`；
  第 3 位置参语义为 `limit`（缺省 100；`null`/显式 `undefined` 省略键）；
  `beginDate`/`endDate` 映射 wire `begin_date`/`end_date`；违规本地抛 `PQError`。
- **空结果语义**：无 bar 返回 `ok` 空页（`bars: []`，`actual_begin_ts`/
  `actual_end_ts` 为 `null`），不再报错。

## 0.4.0

**两包同步升级到 `0.4.0`（BREAKING；SDK 版本与线缆信封 `v:1` 无关）**：

- **交易/账户 topic 去 asset 前缀（硬切）**：`order:<symbol>` / `trade:<symbol>` /
  `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` /
  `position:*` / `account:*`）；旧形 `{asset}.order:...` 等拒收，`fut.*` 通配不再
  罩住交易事件。
- **Token 管理**：新增 `delete_token` / `deleteToken`（命令 `token_delete`，admin 级，
  物理删除不留墓碑、id 可复用，W-10 起已用于下单的 id 不可复用）；与 `token_revoke` / `revokeToken`（撤销留墓碑、
  墓碑期间 id 不复用）区分。
- **文档 / 示例 / 测试**：同步 0.4.0 版本、topic 新形、`deleteToken` 与幂等注册表
  `idem_state.json` 重启恢复 / 损坏 fail-closed 口径；TS 事件分发与无参退订对齐。

## 0.3.0

- 两套 SDK 自 `0.3.0` 起同版本发布（身份 = token id、WS 子协议鉴权等）；详见各包 CHANGELOG。
