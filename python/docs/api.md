# API 参考（powerquant 0.5.x）


> **W-7 BREAKING（0.5.0 开发段）**：公开面收敛为具名操作与严格 canonical DTO——
> 删公开 `request` / `rest_get` / `rest_cmd`、token 六方法与 `get_strategies`；低层 `sync_init` / `sync_confirm`
> 收进内部（`_sync_init` / `_sync_confirm`），票据仍由 SDK 自动签票/续票；连接方法 `start` 改名 `connect`（无别名）；
> `get_security_list` 改名 `get_instruments`（wire 命令仍 `get_security_list`，返回 `SecurityListPage`）；
> 发现唯一公开入口 `discover()` 固定走 `GET /api/v1/discover`；账户域查询/撤单/按号查全部本地强制显式非空 `account`；
> 撤单 `cancel_order(account, order_id)` 与按号查 `get_order(account, order_id)` 双参必填；
> DTO 缺必填/错型抛 `ProtocolError`（本地错误，非 wire 码），未知命令 `malformed` 原样透传 `CommandError`。

> **W-6 BREAKING（0.6.0 待发段）**：订单面收敛为单一入口 `place_order` 与单一
> `retry_place_order(context)`。删除 `futures_order` / `stock_order` 糖衣、`close_position` /
> `flatten_all` 客户端交易工具、`place_order` 的公开 `sync_ticket` 入参与 `Strategy`
> 的下单/重试转发；`offset` 显式必填、无默认 `"open"` 本地补齐（股票可传 `None` 省略 wire 键），
> 票据由 SDK 内部自动签票/续票。重试仅接受 `RetryContext`（原账户、原
> `client_order_id`、原订单参数），禁止仅键/覆盖参数重试。

> **R10（0.5.0 开发段，additive）**：新增 `get_md_permission_policy()`（严格空 params，成功应答 13 键，
> `policy` 不得为 `null`、`pending` 可 `null` 或同形 5 键、`source` 仅 `server`/`cache`/`default`、容忍 `qps_burst`
> 与未知扩展；策略对象 5 键、`MdPermissionSummary` 为 6 键摘要；无可用策略服务端回 `unreachable` + `details`
> `{scope:"market_data",reason:"policy_unavailable",op:"get_md_permission_policy"}`，经 `CommandError.details` 透传；
> 缺键/错型抛 `ProtocolError`；**查询本身不设 `md:api` 门**，`forbidden`/`scope_denied` 由行情命令触发）。
> 新增错误码 `subscription_limit` → `SubscriptionLimitError`（订阅符号容量上限，
> 不是时间限流，不含 `retry_after*`；客户端**不自动重放**被拒订阅）。`GateDenied.reason` 透出 `details.reason`
> （`need_login` / `scope_denied`）。WS 关闭码 `1008`（含 `need_login`）转 `GateDenied` 并**停止自动重连**；
> WS 握手 401/403 已知拒绝优先（REST 探活 `GET /api/v1/status` 只补信息，探活失败/超时不遮蔽 → 仍抛 `GateDenied`
> 不重连），握手状态不可读时探活 401/403 归闸；两者都非闸门才按普通断线退避重连。手动 `subscribe()` 被拒保留原
> 已确认 `topics`/`filter`/`channel`，重连只重发已确认集合；`connect()` 空 `topics` 只建 WS 不发空 `subscribe`。
> 旧服务端不认识 `get_md_permission_policy` 时回 `malformed`「未知命令」，
> SDK 原样透传 `CommandError`（不映射 `UnsupportedFeature`）——请升级桌面端。旧客户端收到未知码
> `subscription_limit` 仍按 `CommandError` 失败并忽略新应答键（additive 兼容）。`get_bars` 仅返回 final bar
> （桌面默认 `include_forming=false`，SDK 不暴露该参数）。

> **W-5 BREAKING（0.6.0 待发段）**：`kline()` 与 `quote()` 已删除；历史/快照改走显式实例
> `PQClient.get_bars(symbol, period="D1", *, channel=None, limit=None, begin_date=None, end_date=None)`
> 与 `PQClient.get_snapshots(symbols, *, channel=None)`（`channel` 必填三段 gateway id；`get_bars` 不再接受 `source`；零历史行服务端回 `empty`，SDK 抛 `CommandError(code="empty")`；最新 final bar 取同实例 `limit=1` 尾行）。

> **契约同步（MD-S1）**：服务端对外通道 ID 统一规范短三段（`md:stock1..4:default` / `md:ctp:default` / `md:pq:default`），出现于 `get_md_channels` 行 `gateway_id`/`id`、`get_md_status` `gateways[].id`、`get_channel_caps`/`discover_channels` 行 `id`、`get_bars` `meta.remote`、资料/详情命令 `channel`/`gateway`/`details.channel`；业务查询/连接/订阅 `channel` 入参仍兼容短三段、旧长三段与内部两段（`md_channel_update`/`md_channel_remove` 的 `label` 与 WS `subscribe` 的 `channel` 仍仅三段 `md:...`）。能力操作词统一复数 `get_snapshots`（无单数 `get_snapshot`），`commands` 由 `ops` 单一映射派生（`subscribe_tick→md_subscribe`、`get_instruments→get_security_list`、其余同名，含 qmt `get_detail`），`details.op` 为真实命令名、`details.doc_ref` 锚点为文档真实词条键；服务端错误 message 为纯文案，`str(CommandError)` 恰有一个 `[{code}]` 词头（`[need_login]`/`[scope_denied]` 保留）。所有字段原样透传、DTO 校验只查必填键并忽略 additive。
>
> **易用性约定（务必同时处理 `empty` 与 `unsupported`）**：
> - 零数据走 `CommandError(code="empty")`（服务端不会以 `bars=[]` 表示零历史）；通道/命令不支持走 `UnsupportedFeature`（它是 `CommandError` 子类，`code="unsupported"`）。只 `except UnsupportedFeature` 会漏掉 `empty`；建议 `except CommandError as e` 后判 `e.code`。
> - `begin_date` / `end_date` 只收非负 epoch 毫秒整数：如 `begin_date=1796083200000, end_date=1798502400000`（分别为 2026-12-01 00:00:00 UTC 与 2026-12-29 00:00:00 UTC），传 `"2026-12-01"` 这类字符串抛 `ValueError`，不做隐式时区解析。
> - `subscribe()` 须先 `await connect(...)`：未连接调用抛 `ConnectionError`（消息含 `WS 未连接`）且不改动 `client.topics`。纯查询或稍后订阅可先 `await client.connect()` / `connect([])`（跳过空 `subscribe` 建流，WS 会话与断线重连保持可用），随后再 `subscribe(topics)`。正常 `close()` 关闭不再输出 `连接中断…后重连` 警告。

> **0.4.0 BREAKING**：交易/账户 topic 去 asset 前缀（`order:<symbol>` / `trade:<symbol>` /
> `position:<account>` / `account:<account>`；通配 `order:*` 等）；旧形 `{asset}.order:...`
> 拒收，`fut.*` 通配不再罩住交易事件（token 管理在桌面「API 服务」页，SDK 不封装）。

> **0.3.0（历史 BREAKING）**：身份 = token id；`ClientConfig` / `Strategy` 删除
> `strategy_id` / `instance_id`，改 `session`（缺省自动生成）；WS 鉴权走子协议
> `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（无 `?token=`）；
> REST 恒带 `Authorization: Bearer <token>`；`subscribe` 增加 `filter`。

> 0.2.0 通道分工：**全部具名命令（下单/撤单/查询）默认走 REST**
> （`POST /api/v1/cmd` 或既有 `/api/v1/*` GET 面）；WS 只保留 `hello` /
> `subscribe` / `unsubscribe` / `ping` + 事件接收与补发。
>
> **公开面为平铺方法**：无 `pq.market` / `pq.trading` 嵌套门面（桌面规格 §9 嵌套门面**非当前承诺**，未实现）；行情/交易分别用 `discover()` / `get_bars()` / `ensure_md_subscribed()` / `place_order()` / `cancel_order()` / `retry_place_order()` / `get_order_by_client_id()` 等。

## `powerquant.Strategy`

策略基类。类属性：`session`（续传基线，缺省 `None` = 自动生成）、`filter`
（pre-seq 订阅过滤 `{account?, asset?, kind?}`，缺省 `None` = 不约束）、
`topics`（缺省订单/成交/持仓/资金四族）、`channel`（行情订阅通道，三段 gateway id，
如 `"md:ctp:default"`；`topics` 含行情 topic 时必填，缺失/空白本地抛
`ChannelRequiredError` 不发帧；纯交易 topic 可省略）。
不再有 `strategy_id` / `instance_id` / `md_source` / `default_channel`；订单归因由
token id 承载（`source = strategy:<token-id>`）。

| 成员 | 说明 |
|---|---|
| `run(ws_url, rest_base=None, token=None, topics=None, request_timeout=15)` | 托管运行（直到 `stop()`；异常/Ctrl-C 也保证 on_stop + close；启动校准成功才调 on_start）；透传 `session` / `filter` / `channel` |
| `start_in_task(ws_url, **kw)` | 后台任务运行，返回 Task |
| `stop()` | 优雅停止（回调内调用不自等 5s） |
| `consistent` | 事件流一致性（False 期间下单被拒） |
| `client` | 底层 `PQClient`（下单/重试/查询均经 `self.client`；Strategy 不转发交易命令） |

Strategy 只调用自己的 `client`（不转发下单/重试/管理命令），保留生命周期与十个 hooks；旧
`Strategy.place_order / futures_order / stock_order / retry` 已删除。

回调钩子（缺省 no-op）：`on_start / on_stop / on_tick / on_bar / on_order /
on_trade / on_position / on_account / on_resync / on_consistency`。

## `powerquant.PQClient`

| 成员 | 说明 |
|---|---|
| `ClientConfig(ws_url, rest_base=None, token=None, session=None, request_timeout=15.0, max_backoff=15.0, ping_timeout=30.0)` | 构造配置（`session` 缺省自动生成 `pq-<8hex>`；`ping_timeout` 已接线：入站帧静默判死重连，0=关闭；无 `md_source` / 默认 channel 配置） |
| `connect(topics, filter=None, *, resync_on_start=True, channel=None)` | 连接 WS（子协议 `pq.v1, pq-token.<base64url(token)>`）→ hello（空参数）→ subscribe（带 `filter`/`channel`）→ REST 快照校准（成功才 `consistent=True`）；`topics` 含行情 topic 时 `channel` 恒必填（三段 gateway id），缺失/空白本地拒 |
| `close()` | 停止监督循环、失败全部在途请求（含 REST 在途协程）并关闭 |
| `consistent` / `connected` / `identity` / `session` / `last_seq` / `filter` / `topics` | 状态面（`identity` 为 hello 应答 data，只含 `connected_ms`，不回显身份字段） |
| （已删通用出口） | W-7 删公开 `request` / `rest_get` / `rest_cmd`，请用下方具名方法 |
| `subscribe(topics, filter=None, *, channel=None)` / `unsubscribe(topics=None)` | 订阅/退订（内部走 WS；整体替换 topics+filter；缺省退订全部当前 topics）。**`topics` 含行情 topic（tick/bar/市场通配或 `*`）时 `channel` 条件必填**（真源 `subscribe.params.json`：无默认路由，缺/空 → `malformed`；SDK 只认显式三段 gateway id 参数，缺失/空白本地拒不发帧），纯交易/账户 topic 可省略。`filter{account?,asset?,kind?}` 字符串数组，字段内 OR、字段间 AND，空数组/未知键/词表外本地 `ValueError`；切换 filter 须重订阅 |
| `place_order(*, account, inst, direction, offset, order_type="gfd", price=None, volume, client_order_id=None) -> PlaceReceipt` | 唯一幂等下单入口（REST POST /api/v1/cmd）；`offset` 显式必填、无默认 `"open"` 本地补齐（`None` = wire 不发 `offset` 键，股票省略由服务端按 direction 派生并过滤显式值；期货须显式传字符串）；`volume` 期货=手、股票=股；票据为内部状态，SDK 自动 `sync_init` → 应用快照 → `sync_confirm` 签票/续期，无公开 `sync_ticket` 入参（wire 只发 `ticket_id` 字符串，W-8 起服务端拒 `{ticket_id}` 对象票）；受理回执 `receipt.context` 含原单重试上下文 |
| `retry_place_order(context: RetryContext) -> PlaceReceipt` | 唯一重试入口：只接受 `RetryContext`（原账户、原 `client_order_id`、原订单参数），同键同参重试；仅键/直接传回执/覆盖参数一律本地拒；未知结果先按原账户+原键复核再同上下文重试 |
| `get_order_by_client_id(account, client_order_id)` | 按键查询（跨账户/未知键抛 `CommandError(code=empty)`；`account` 显式必填） |
| `cancel_order(account, order_id)` / `get_order(account, order_id) -> Order` | 撤单与按号查（两参显式必填、本地校验非空；跨账户撤单回 `CommandError(code="malformed")`、跨账户/未知查询回 `code="empty"`，不触网关） |
| （token 管理与 `get_strategies` 已移出 SDK） | W-7 起 token 创建/轮换/撤销/删除与连接策略快照在桌面「API 服务」/ admin 管理面完成，SDK 不封装 |
| `get_accounts(account)` / `get_funds(account)` / `get_positions(account)` / `get_orders(account, status=None, source=None)` / `get_trades(account)` / `get_position_details(account)` | 账户域读（`account` 位置参数显式必填、本地校验非空否则抛 `ValueError` 且零网络）；返回 canonical 行列表（`AccountView` / `PositionRow` / `Order` / `Trade` / `PositionDetail`），走 `/api/v1/funds`、`/api/v1/positions` 等 REST GET 面；合法空账户回 `[]` 不抛 |
| `get_bars(symbol, period="D1", *, channel=None, limit=None, begin_date=None, end_date=None)` | 历史 K 线（显式实例 `channel` 必填三段 gateway id，缺能力直接报错不回退；`source` 参数已退役）；`limit` 正整数、`begin_date`/`end_date` 非负 epoch 毫秒半开 `[begin, end)`；零历史行服务端回 `empty`（`CommandError`）；**仅返回 final bar**（桌面默认 `include_forming=false`，SDK 不暴露该参数）；`meta` 含 `source/actual_begin_ts/actual_end_ts/gaps/remote/loading/partial`（部分回源另带 `remote_error`/`note`） |
| `get_snapshots(symbols, *, channel=None)` | 行情快照（显式实例 `channel` 必填三段 gateway id；应答 `snapshots` 行数组；全缺席回 `empty`） |
| `ensure_md_subscribed(symbols, *, channel=None, source=None)` | A股行情订阅落盘（封装 `md_subscribe`；忠实直发、不预检 caps）；`channel` 恒必填三段 gateway id（缺失本地抛 `ChannelRequiredError`），`source` 为 `auto`/`local`/`official` |
| `get_detail(symbol, kind="tick", *, channel=None, begin_ts=None, end_ts=None, limit=None)` | 明细历史（QTICK `get_detail`，先行 `kind="tick"`；`channel` 必填；原样透传 `ticks`/`decoded`）；半开区间 `[begin_ts, end_ts)`，`begin_ts`/`end_ts`/`limit` 非负整数（`limit` 缺省/0=1000、上限 10000 由服务端 clamp）；非 tick kind → `UnsupportedFeature`（`details.supported_kinds`）、无数据 `empty`（`details.reason="no_data"`）、未连接 `unreachable` 均按既有错误透传 |
| `get_instruments(*, channel=None, market=None, kind=None, q=None, limit=None, offset=None) -> SecurityListPage` | 证券码表分页查询（wire 命令仍 `get_security_list`；`channel` 必填；`securities` 行类型为 `SecurityRow` 而非 `Instrument`；外层六键与行必填缺失抛 `ProtocolError`；过滤后空表 `securities: []` 合法） |
| `get_f10(symbol, *, channel=None, section=None)` | F10 基础资料（`channel` 必填；`section` 缺省只回目录，给了回栏目正文） |
| `get_finance(symbol, *, channel=None)` / `get_xdxr(symbol, *, channel=None)` | 财务 / 除权除息查询（`channel` 必填） |
| （低层 `sync_init` / `sync_confirm` 已内部化） | 公开 `sync_init`/`sync_confirm` 已删；`place_order` / `retry_place_order` 内部自动完成签票、续期与原子快照校准 |
| `get_channel_caps(*, channel=None)` | 能力发现（忠实直通：每次直取服务端应答、无缓存、不做字段解释/过滤/合成；参数只认 `channel`，旧 `gateway` 参数已删；无参列举全部、不套默认 channel；显式 `channel=""`/空白本地拒；行 `id` 为三段 gateway id） |
| `get_md_permission_policy() -> MdPermissionPolicyView` | 行情权限策略与当日用量（走 `POST /api/v1/cmd`，严格空 params；查询本身不设 `md:api` 门；成功应答 13 键：`policy` 为 5 键策略对象（不得为 `null`），`pending` 为同形对象或 `null`，`source` 仅 `server`/`cache`/`default`，`day` 字符串，其余键整数或可空状态；`policy` 容忍 `qps_burst` 与未知扩展并原样保留；缺键/错型/`policy=null`/`source` 越界抛 `ProtocolError` 不静默补 0；无可用策略回 `CommandError(code="unreachable")` 且 `details.reason="policy_unavailable"`；通用 REST 401/403 才抛 `GateDenied`，`scope_denied` 实际由行情命令触发；不自动重试） |
| `discover() -> DiscoverResult` | 唯一公开发现入口：固定 `GET /api/v1/discover`；返回 `DiscoverResult`（`dict` 子类 + `.count`/`.channels`/`.accounts`/`.permissions` 属性，additive 字段原样保留）；`channels`/`accounts`/`permissions` 由服务端按 token 三档裁剪（readonly 账户空表、trade 仅启用账户、admin 全量），合法空表不抛；缺必填键/类型错抛 `ProtocolError` |
| `resync(account, *, reason="manual") -> ResyncResult` | 具名账户同步校准（显式 `account` 必填，三路 `/api/v1/funds`、`/api/v1/positions`、`/api/v1/orders` 均带 `?account=`；三路全成才置 `consistent=True`，任一路失败/列表残缺保持不一致并记入 `failed`/`errors`；断线/gap 内部恢复走 `_resync_session`） |
| `add_event_handler` / `add_resync_handler` / `add_state_handler` | 原始回调面（回调异常记日志不拖垮泵） |

> 上表 S4/QTICK 方法均走既有 `POST /api/v1/cmd`，原样返回应答 `data` 的 `dict`（SDK 不解析；`discover()` 返回 `DiscoverResult` = dict 直透 + `.count/.channels/.accounts/.permissions` 属性访问）；
> 除 `get_channel_caps` 外方法 `channel` 恒必填：只认显式参数，缺失/空白本地抛 `ChannelRequiredError`（不发请求；无默认通道配置）；
> `channel` 值唯一口径为三段 gateway id `md:<type>:<label>`（内置 `md:ctp:default` / `md:pq:default` / `md:stock-local1:default` / `md:stock-local2:default`）；
> 裸 label / 两段 / 旧别名由服务端回 `malformed`「通道不存在」、SDK 以 `CommandError` 透出。
> `ChannelRequiredError`（`PQError` 子类，未选 channel；非 `CommandError`）与 `UnsupportedFeature`（仅服务端 `code="unsupported"`）及 `ProtocolError`（SDK 本地 DTO/形状故障，`code="protocol_error"`）严格区分。
> 交易面只保留单一 `place_order` / `retry_place_order`（无 `futures_order` / `stock_order`
> 糖衣，无客户端 `close_position` / `flatten_all`；持仓规则与执行真源在服务端，平仓由策略用
> `place_order` 显式传方向/`offset`/手数）；`stock_*` 方法组仅登记于路线图。

`PlaceReceipt(order_ref, client_order_id, state, source, deduped=False, reconciled=False,
raw=None, account=None, inst=None, direction=None, offset=None, order_type=None,
price=None, volume=None)`；其 `.context` 返回 `RetryContext(account, client_order_id,
inst, direction, offset, order_type, price, volume)`，供 `retry_place_order` 使用。
仅 SDK 返回的回执（`place_order` / `retry_place_order`）携带可重试快照并携带 `.context`；
手动构造的 `PlaceReceipt` 未带快照，访问 `.context` 会抛 `ValueError`。

`client_order_id` 显式值须为 **1~128 UTF-8 字节**且不含空白（含 `U+0085` 等 Rust White_Space；
schema `place_order.params.json` 写 128 字符，服务端按字节限，以字节为准）；省略时自动生成的键
同样过此校验（含空白/超长 `session` 前缀会清洗/截断并追加 8 位哈希）。

`on_bar` 收到的 bar 为服务端帧 `data` 原样 dict（`extra` 含 `forming` / `complete` /
`as_of_ts` / `first_tick_ts` / `last_tick_ts` / `seed` / `src` 等，语义见
`docs/02-Bar合成与订阅规则.md` §4）；SDK 不解析、不合并、不改写 `extra.src`。

## 异常

服务端/命令类错误（`CommandError` 体系）统一 payload 字段：`code`、`message`、`cmd`、`details`、
`suggestion`（无/非合法形状时为 `None`）；`details`/`suggestion` 从信封 `error` 原样透传。
捕获基类两端对齐：`ChannelRequiredError` 直接继承 `PQError`（本地参数异常，非 `CommandError`）；
`GateDenied` 与 `UnsupportedFeature` 继承 `CommandError`；`PlaceOrderInconsistentError` 仅继承
`PlaceOrderError`（带 `resync_required`/`resync_hint`），不再多继承 `SyncInconsistentError`。

| 异常 | 触发 | 处置 |
|---|---|---|
| `InconsistentStateError` | 不一致态下单 | 等 `consistent` 恢复（补发完/重同步完） |
| `CommandError(code, message, cmd=None, *, details=None, suggestion=None)` | 通用命令失败 / REST 非 2xx / 信封 ok=false | 按 `code` 分流 |
| `PlaceOrderError(code, message, client_order_id=None, *, details=None, suggestion=None)` | `place_order` 失败（`CommandError` 子类）；`PlaceOrderInconsistentError` 为服务端 `code="inconsistent"` 专用子类（`PlaceOrderError` 子类，带 `details`/`resync_hint`） | 按 `code` 分流：`risk_rejected`/`malformed`/`forbidden`/`inconsistent`... |
| `SyncInconsistentError(code, message, cmd=None, *, details=None, suggestion=None)` | 服务端 `code="inconsistent"`（非下单命令：票据失效/过期/缺口/epoch 变）；`CommandError` 子类，带 `resync_required=True` 与 `resync_hint`（可重新同步后再试） |
| `UnknownOutcome(cid, detail, *, context=RetryContext)` | 分歧窗口且对账仍未知（含本地超时）；携带同一 `RetryContext`、`client_order_id` 与 `query_cmd="get_order_by_client_id"` | 先按原账户+原键复核 → `retry_place_order(exc.context)` 同键重试；**禁止换键补发** |
| `GateDenied(code, message, *, details=None, suggestion=None)` | REST 401/403、WS 握手 401/403（已知拒绝优先，REST 探活只补信息）或 WS 关闭码 `1008`（`CommandError` 子类）；`reason` 属性取 `details.reason`（`need_login` / `scope_denied` 等，无则 `None`；`scope_denied` 由行情命令 `md:api` 权限闸触发，策略查询本身不设该门）；触发后停止自动重连、不循环扫码、不自动重放 | 重新登录 PowerQuant 或修权限档；非重试问题 |
| `SubscriptionLimitError(code, message, cmd=None, *, details=None, suggestion=None)` | 仅服务端信封 `code="subscription_limit"`（`CommandError` 子类；订阅符号容量上限，非时间限流）；属性 `limit_type`/`limit`/`used_symbols`/`requested_new_symbols`/`policy_version` 从 `details` 只读取值；不自动重放 | 退订不再需要的合约、收紧标的清单或提升订阅上限后显式重试 |
| `UnsupportedFeature(code, message, cmd=None)` | 仅服务端信封 `code="unsupported"`（`CommandError` 子类；未知命令 `malformed` 不再映射此类） | 换支持该能力的通道或升级桌面端；message 原样透传服务端文案 |
| `ProtocolError(message, cmd=None, *, details=None, suggestion=None)` | SDK 本地 DTO/协议形状错误（`code="protocol_error"`，`CommandError` 子类；如 `discover` 缺必填键、列表外层键缺失或非数组、行缺 canonical 必填键） | 核对桌面端版本与契约；绝不当作能力不支持或零行成功 |
| `ChannelRequiredError(message)` | 本地未传 channel 或为空白（`PQError` 子类，请求发出前） | 显式传三段 `channel`（如 `"md:ctp:default"`） |
| `PQError` | 其余 SDK 错误基类 | — |

## 内部协议件

根导出只保留事件/信封类型 `Req` / `Rsp` / `Event`；`powerquant.protocol` 的版本/词表常量、
topic/filter 校验、hello/subscribe 构造器、帧解析与子协议构造，以及 `powerquant.idempotency`
幂等键生成器均为内部实现件（不根导出，测试走内部模块路径）。
topic 形状（0.4.0 硬切）：市场 `{asset}.{kind}:{symbol}[:{period}]`（`tick`/`bar`）；交易/账户
`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`（单段 head、无
asset 前缀，rest 恰 1 段无 period）；通配 `*` 只允许订阅面最后一段整段（`order:*` 等）；
旧形 `{asset}.order:...` 等本地拒收（`ValueError`），`fut.*` 通配不再罩住交易事件。详见
`../../docs/topics.md`。

## 幂等键

`PQClient` 自动生成，形状 `<session>/<yyyymmdd>/<rand6>/<seq:04d>`（北京日期；`/` 洗成 `_`；
`rand6` 为每客户端实例启动时生成的 `[a-z0-9]{6}` 随机因子；prefix = `session`；同实例
seq 单调递增，跨重启/跨进程靠 rand6 防撞键）。生成器为内部实现，不根导出。
服务端幂等注册表镜像持久化在数据目录 `idem_state.json`，桌面端重启自动恢复；文件损坏/
版本未知时 fail-closed（拒绝带幂等键下单并出声）。

## 多源行情与只读监控

使用 `await client.watch_market(["fut.tick:*"], on_tick, channel="md:ctp:default")` 得到
独立的 `MarketWatch`。回调为异步函数，接收单个 `Event`。每次调用创建一个独立 WS 会话，
沿用父客户端的凭证。断线后自动按本路序号恢复。通过 `channel`、`connected`、`last_seq`、
`gap_count` 和 `closed` 监控。不可补发的缺口会记录警告并增加计数，需要按来源重新拉取数据。
`await watch.close()` 只关闭这一路，`await client.close()` 关闭全部。
`await client.get_trader_status()` 与 `await client.get_risk_status()` 查询网关和风控状态。

`discover()` 中的账户可携带 `account_id`、`status` 和 `trading_rules`。当规则可用时，
检查 `order_types`、`offset_required`、`quantity_unit` 和 `simulation`。旧服务端缺少规则时应显示未知，
不要假设该账户是模拟账户。行情句柄的 `connected` 仅反映 SDK 与桌面端的会话连通性。
只读凭证和通配主题不会自动让上游订阅新合约，使用前需确认合约已由操作员订阅。

只读监控（审计中 `monitor.snapshot()` / `monitor.watch()` 的落地形态）由现有平铺方法组合完成：
快照取 `get_accounts()` / `get_positions()` / `get_orders()`（均传显式 `account`）与
`get_trader_status()` / `get_risk_status()`，随后用 `connect(..., filter={"account": [...]})`
接收带 `seq` 的增量事件；缺口按既有 `gap.advice` 规则补发，无法补发或 `resync(account=...)` 重取快照。
`MarketWatch` 仅面向行情主题，不提供账户快照，其 `connected` 不代表行情数据新鲜度（新鲜度看
`discover()` 通道的 `last_data_ts` 与事件内 `ts`）。`get_trader_status()` 返回含 `gateways[]`
的对象，`get_risk_status()` 返回含 `kill_latched`、`kill_reason` 等的对象，二者均走 REST
`POST /api/v1/cmd`（`Read` 权限档），查询本身不下单。

## 公开符号（`__all__`）

`Account`、`AccountInstrument`、`AccountView`、`AssetClass`、`Bar`、`CallPut`、
`ChannelRequiredError`、`ClientConfig`、`CommandError`、`Direction`、`DiscoverAccount`、`DiscoverChannel`、
`DiscoverPermissions`、`DiscoverResult`、`Event`、`GateDenied`、`HedgeFlag`、`InconsistentStateError`、
`Instrument`、`MarketWatch`、`MdPermissionPolicy`、`MdPermissionPolicyView`、`MdPermissionSummary`、`Offset`、`Order`、`OrderMirror`、`OrderStatus`、`OrderType`、
`PQClient`、`PQError`、`Period`、`PlaceOrderError`、`PlaceOrderInconsistentError`、`PlaceReceipt`、
`Position`、`PositionDetail`、`PositionRow`、`PositionSnapshot`、`ProtocolError`、`Req`、
`ResyncResult`、`RetryContext`、`RowCommission`、`RowMargin`、`Rsp`、`SecurityListPage`、
`SecurityRow`、`SnapshotSource`、`Strategy`、`SubscriptionLimitError`、`SyncInconsistentError`、`Tick`、`Trade`、
`TradingRules`、`UnknownOutcome`、`UnsupportedFeature`。

## 行情权限与错误 details（R10）

- **登录门（默认锁）**：桌面默认要求平台登录，未登录仅放行七项白名单（`auth_login` / `auth_logout` /
  `auth_status` / `auth_platform_login` / `api_version` / `get_md_channels` / `get_channel_caps` 等，
  以桌面 `LOGIN_WHITELIST` 为准）。门内业务命令回 `unauthorized` `[need_login]`（行情类另带
  `scope:"market_data"`），WS 以关闭码 `1008` + reason `need_login` 断开；SDK 将其归类为
  `GateDenied` 并停止自动重连，交调用方提示登录（重启桌面不会恢复登录，须重新授权）。
- **错误码 `subscription_limit`**：订阅符号容量上限，不是时间限流（无 `retry_after*`）。
  `details` 键：`account`、`op`、`limit_type`、`limit`、`used`（`qps`/`daily` 命中时）、
  `used_symbols`/`requested_new_symbols`/`policy_version`（订阅符号上限命中时）、`day`。SDK 映射
  `SubscriptionLimitError`，不自动重放。
- **`get_md_permission_policy` 13 键**：`policy`（5 键策略对象，**不得为 `null`**）与 `pending`（同形 5 键对象或 `null`：
  `policy_version`、`qps_per_sec`、`daily_limit`、`subscription_symbol_limit`、`effective_at_ms`）、`source`（仅
  `server`/`cache`/`default`）、`policy_version`、
  `qps_per_sec`、`day`、`day_used`、`day_limit`、`subscription_symbol_limit`、`used_symbols`（数组）、
  `last_fetch_ms`、`last_fetch_ok`、`last_reject_reason`（后三项可空）。`policy` 容忍旧 `qps_burst` 与未知扩展键
  （SDK 原样保留、不报错）；该查询本身不设 `md:api` 门，`forbidden`/`scope_denied` 由真实行情命令（如
  `ensure_md_subscribed`/`get_bars`）触发，details `{reason:"scope_denied",scope:"md:api",channel,op}`。
  无可用策略时服务端回
  `unreachable`，`details` 固定 `{scope:"market_data",reason:"policy_unavailable",op:"get_md_permission_policy"}`，
  SDK 不映射为 `UnsupportedFeature`，原样 `CommandError` 透传 `details`。
- **`get_bars` 与 forming**：桌面默认不返回未收盘 forming bar（`include_forming=false`）；SDK 不暴露该参数。
  回源 `meta` 除基础键外，部分回源可能带 `remote_error`/`note`；`meta.loading=true` 且零根时服务端回
  `timeout`，无数据回 `empty`，上游故障回 `unreachable`（`details.reason="upstream_error"`）。
- **通道名**：输入兼容旧长三段（如 `md:stock1:default`）与短三段，输出规范短三段（`md:stock-local1:default` 等）；
  客户端不做名称归一，原样透传服务端接受值。

