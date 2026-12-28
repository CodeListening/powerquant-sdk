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

> **W-5 BREAKING（0.6.0 待发段）**：`kline()` 与 `quote()` 已删除；历史/快照改走显式实例
> `PQClient.get_bars(symbol, period="D1", *, channel=None, limit=None, begin_date=None, end_date=None)`
> 与 `PQClient.get_snapshots(symbols, *, channel=None)`（`channel` 必填三段 gateway id；`get_bars` 不再接受 `source`；零历史行服务端回 `empty`，SDK 抛 `CommandError(code="empty")`；最新 final bar 取同实例 `limit=1` 尾行）。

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
| `get_bars(symbol, period="D1", *, channel=None, limit=None, begin_date=None, end_date=None)` | 历史 K 线（显式实例 `channel` 必填三段 gateway id，缺能力直接报错不回退；`source` 参数已退役）；`limit` 正整数、`begin_date`/`end_date` 非负 epoch 毫秒半开 `[begin, end)`；零历史行服务端回 `empty`（`CommandError`）；最新 final bar 取同实例 `limit=1` 尾行 |
| `get_snapshots(symbols, *, channel=None)` | 行情快照（显式实例 `channel` 必填三段 gateway id；应答 `snapshots` 行数组；全缺席回 `empty`） |
| `ensure_md_subscribed(symbols, *, channel=None, source=None)` | A股行情订阅落盘（封装 `md_subscribe`；忠实直发、不预检 caps）；`channel` 恒必填三段 gateway id（缺失本地抛 `ChannelRequiredError`），`source` 为 `auto`/`local`/`official` |
| `get_detail(symbol, kind="tick", *, channel=None, begin_ts=None, end_ts=None, limit=None)` | 明细历史（QTICK `get_detail`，先行 `kind="tick"`；`channel` 必填；原样透传 `ticks`/`decoded`）；半开区间 `[begin_ts, end_ts)`，`begin_ts`/`end_ts`/`limit` 非负整数（`limit` 缺省/0=1000、上限 10000 由服务端 clamp）；非 tick kind → `UnsupportedFeature`（`details.supported_kinds`）、无数据 `empty`（`details.reason="no_data"`）、未连接 `unreachable` 均按既有错误透传 |
| `get_instruments(*, channel=None, market=None, kind=None, q=None, limit=None, offset=None) -> SecurityListPage` | 证券码表分页查询（wire 命令仍 `get_security_list`；`channel` 必填；`securities` 行类型为 `SecurityRow` 而非 `Instrument`；外层六键与行必填缺失抛 `ProtocolError`；过滤后空表 `securities: []` 合法） |
| `get_f10(symbol, *, channel=None, section=None)` | F10 基础资料（`channel` 必填；`section` 缺省只回目录，给了回栏目正文） |
| `get_finance(symbol, *, channel=None)` / `get_xdxr(symbol, *, channel=None)` | 财务 / 除权除息查询（`channel` 必填） |
| （低层 `sync_init` / `sync_confirm` 已内部化） | 公开 `sync_init`/`sync_confirm` 已删；`place_order` / `retry_place_order` 内部自动完成签票、续期与原子快照校准 |
| `get_channel_caps(*, channel=None)` | 能力发现（忠实直通：每次直取服务端应答、无缓存、不做字段解释/过滤/合成；参数只认 `channel`，旧 `gateway` 参数已删；无参列举全部、不套默认 channel；显式 `channel=""`/空白本地拒；行 `id` 为三段 gateway id） |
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
| `GateDenied(code, message, *, details=None, suggestion=None)` | REST 401/403（`CommandError` 子类） | 修凭证/权限，非重试问题 |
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

## 公开符号（`__all__`）

`Account`、`AccountInstrument`、`AccountView`、`AssetClass`、`Bar`、`CallPut`、
`ChannelRequiredError`、`ClientConfig`、`CommandError`、`Direction`、`DiscoverAccount`、`DiscoverChannel`、
`DiscoverPermissions`、`DiscoverResult`、`Event`、`GateDenied`、`HedgeFlag`、`InconsistentStateError`、
`Instrument`、`Offset`、`Order`、`OrderMirror`、`OrderStatus`、`OrderType`、
`PQClient`、`PQError`、`Period`、`PlaceOrderError`、`PlaceOrderInconsistentError`、`PlaceReceipt`、
`Position`、`PositionDetail`、`PositionRow`、`PositionSnapshot`、`ProtocolError`、`Req`、
`ResyncResult`、`RetryContext`、`RowCommission`、`RowMargin`、`Rsp`、`SecurityListPage`、
`SecurityRow`、`SnapshotSource`、`Strategy`、`SyncInconsistentError`、`Tick`、`Trade`、
`UnknownOutcome`、`UnsupportedFeature`。
