# API 参考（powerquant 0.5.x）

> **0.5.0**：`PQClient.kline` 改 range 查询——`limit`（缺省 100，`None` = 不截断）+
> `begin_date`/`end_date`（epoch 毫秒，半开 `[begin, end)`）；旧 `count` 保留为弃用别名
> （≥1 minor，未显式传 `limit` 时映射为 `limit`，同传抛 `ValueError`）；空结果返回 `ok`
> 空页（`bars: []`，`actual_end_ts: null`），不再抛 `empty`。

> **0.4.0 BREAKING**：交易/账户 topic 去 asset 前缀（`order:<symbol>` / `trade:<symbol>` /
> `position:<account>` / `account:<account>`；通配 `order:*` 等）；旧形 `{asset}.order:...`
> 拒收，`fut.*` 通配不再罩住交易事件；新增 `delete_token(id)`（`token_delete`，admin 级）。

> **0.3.0（历史 BREAKING）**：身份 = token id；`ClientConfig` / `Strategy` 删除
> `strategy_id` / `instance_id`，改 `session`（缺省自动生成）；`hello` 只发
> `md_source`（不声明身份）；WS 鉴权走子协议
> `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（无 `?token=`）；
> REST 恒带 `Authorization: Bearer <token>`；`subscribe` 增加 `filter`。

> 0.2.0 通道分工：**全部命令（下单/撤单/查询/token 管理）默认走 REST**
> （`POST /api/v1/cmd` 或既有 `/api/v1/*` GET 面）；WS 只保留 `hello` /
> `subscribe` / `unsubscribe` / `ping` + 事件接收与补发。

## `powerquant.Strategy`

策略基类。类属性：`session`（续传基线，缺省 `None` = 自动生成）、`filter`
（pre-seq 订阅过滤 `{account?, asset?, kind?}`，缺省 `None` = 不约束）、
`topics`（缺省订单/成交/持仓/资金四族）、`md_source`（缺省 `None` = hello 不带
`md_source` 键，落服务端设置默认；`"auto"` / `"local"` / `"official"` 显式锁定，
`"auto"` 压过设置默认；词表外连接前抛 `ValueError`；空串视同未带）。
不再有 `strategy_id` / `instance_id`；订单归因由 token id 承载
（`source = strategy:<token-id>`）。

| 成员 | 说明 |
|---|---|
| `run(ws_url, rest_base=None, token=None, topics=None, request_timeout=15)` | 托管运行（直到 `stop()`；异常/Ctrl-C 也保证 on_stop + close；启动校准成功才调 on_start）；透传 `session` / `filter` / `md_source` |
| `start_in_task(ws_url, **kw)` | 后台任务运行，返回 Task |
| `stop()` | 优雅停止（回调内调用不自等 5s） |
| `place_order(*, account, inst, direction, offset="open", order_type="gfd", price=None, volume, client_order_id=None) -> PlaceReceipt` | 幂等下单（REST）；`order_type="market"` 可 `price=None`；守卫/风控/分歧语义见 guide §2 |
| `retry(receipt_or_cid, **overrides) -> PlaceReceipt` | 持同键重试（回执无 overrides 还原原单） |
| `consistent` | 事件流一致性（False 期间下单被拒） |
| `client` | 底层 `PQClient`（`on_*` 内可用） |

回调钩子（缺省 no-op）：`on_start / on_stop / on_tick / on_bar / on_order /
on_trade / on_position / on_account / on_resync / on_consistency`。

## `powerquant.PQClient`

| 成员 | 说明 |
|---|---|
| `ClientConfig(ws_url, rest_base=None, token=None, session=None, request_timeout=15.0, max_backoff=15.0, ping_timeout=30.0, md_source=None)` | 构造配置（`session` 缺省自动生成 `pq-<8hex>`；`ping_timeout` 已接线：入站帧静默判死重连，0=关闭；`md_source` 缺省不带） |
| `start(topics, filter=None, *, resync_on_start=True)` | 连接 WS（子协议 `pq.v1, pq-token.<base64url(token)>`）→ hello（只发 `md_source`）→ subscribe（带 `filter`）→ REST 快照校准（成功才 `consistent=True`） |
| `close()` | 停止监督循环、失败全部在途请求（含 REST 在途协程）并关闭 |
| `consistent` / `connected` / `identity` / `session` / `last_seq` / `filter` / `topics` | 状态面（`identity` 为 hello 应答 data，0.3.0 起不回显身份字段） |
| `request(cmd, params=None, *, transport="rest")` | 通用命令；默认 REST；`transport="ws"` 仅 hello/subscribe/unsubscribe/ping 合法，其余本地抛 `CommandError` |
| `subscribe(topics, filter=None)` / `unsubscribe(topics=None)` | 订阅/退订（内部走 WS；整体替换 topics+filter；缺省退订全部当前 topics）。`filter{account?,asset?,kind?}` 字符串数组，字段内 OR、字段间 AND，空数组/未知键/词表外本地 `ValueError`；切换 filter 须重订阅 |
| `place_order(*, account, inst, direction, offset="open", order_type="gfd", price=None, volume, client_order_id=None) -> PlaceReceipt` | 幂等下单（REST POST /api/v1/cmd）；受理回执含原单参数 |
| `retry_place_order(receipt_or_cid, **overrides) -> PlaceReceipt` | 持同键重试；`PlaceReceipt` 还原原单，overrides 覆盖参数 |
| `get_order_by_client_id(account, client_order_id)` | 按键查询（未知键抛 `CommandError(code=empty)`；account 显式传入） |
| `cancel_order(order_id)` / `get_strategies()` | 命令面（REST；`get_strategies` 返回握手验签连接快照 `{token_id,name,session,connected_ms,md_source?}`） |
| `create_token(id, *, name=None, permission=None, token=None)` / `get_tokens()` / `update_token(id, *, name=None, permission=None, token=None)` / `get_token_secret(id)` / `revoke_token(id)` / `delete_token(id)` | Token 管理（**admin 级**，经 `token_create` / `get_tokens` / `token_update` / `token_secret_get` / `token_revoke` / `token_delete`）；`delete_token` 物理删除（不留墓碑、id 可复用）；`get_token_secret` 是唯一明文出声面；`permission ∈ readonly/trade/admin`（新建缺省 readonly）；`get_tokens` 返回行列表（不含 secret） |
| `rest_get(path, params=None)` / `rest_cmd(cmd, params)` | REST 面（恒带 `Authorization: Bearer`；401/403 → `GateDenied`；其余失败 → `CommandError`/`PlaceOrderError`） |
| `get_accounts()` / `get_positions(account=None)` / `get_orders(account=None, status=None, source=None)` / `get_trades(account=None)` / `get_position_details(account=None)` / `get_order(order_id)` / `get_account_instruments(channel="ctp", account=None)` | REST 查询封装（列表形态；`get_order` 无此单抛 `CommandError(code=empty)`） |
| `quote(symbols)` / `kline(symbol, period="M1", limit=100, source=None, *, begin_date=None, end_date=None, count=None)` | 行情查询：`limit` 正整数（缺省 100；`None` 省略键 = 不截断）；`begin_date`/`end_date` 非负 epoch 毫秒、半开 `[begin, end)`（`begin > end` 本地拒）；`count` 为**弃用别名**（≥1 minor；未显式传 `limit` 时映射发送，与 `limit` 同传抛 `ValueError`）；`source`：`auto`/`local`/`official`，缺省不带，词表外 `ValueError`；周期词表见 `PERIODS`；空结果返回 `ok` 空页（`bars: []`，`actual_begin_ts`/`actual_end_ts` 为 `None`），不抛 `empty` |
| `close_position(account, inst, volume=None, *, price=None, order_type=None)` | 平仓助手：查持仓自动定方向/offset/手数；缺省市价单；无持仓抛 `CommandError` |
| `flatten_all()` | **Beta**：平掉当前查询到的全部可平净持仓（逐仓调 `close_position`） |
| `add_event_handler` / `add_resync_handler` / `add_state_handler` | 原始回调面（回调异常记日志不拖垮泵） |

`PlaceReceipt(order_ref, client_order_id, state, source, deduped=False, reconciled=False,
raw=None, account=None, inst=None, direction=None, offset=None, order_type=None,
price=None, volume=None)`。

`on_bar` 收到的 bar 为服务端帧 `data` 原样 dict（`extra` 含 `forming` / `complete` /
`as_of_ts` / `first_tick_ts` / `last_tick_ts` / `seed` / `src` 等，语义见
`docs/02-Bar合成与订阅规则.md` §4）；SDK 不解析、不合并、不改写 `extra.src`。

## 异常

| 异常 | 触发 | 处置 |
|---|---|---|
| `InconsistentStateError` | 不一致态下单 | 等 `consistent` 恢复（补发完/重同步完） |
| `CommandError(code, message, cmd=None)` | 通用命令失败 / REST 非 2xx / 信封 ok=false | 按 `code` 分流 |
| `PlaceOrderError(code, message, client_order_id=None)` | `place_order` 失败（`CommandError` 子类） | 按 `code` 分流：`risk_rejected`/`malformed`/`forbidden`/... |
| `UnknownOutcome(cid, detail)` | 分歧窗口且对账仍未知（含本地超时） | 按键查询 → 同键重试；**禁止换键补发** |
| `GateDenied(code, message)` | REST 401/403（`CommandError` 子类） | 修凭证/权限，非重试问题 |
| `PQError` | 其余 SDK 错误基类 | — |

## 协议面（`powerquant.protocol`）

`Req` / `Rsp` / `Event` / `parse_frame` / `validate_topic`（发布面）/
`validate_pattern`（订阅面）/ `validate_filter`（filter fail-closed 执法）/
`build_hello_params(md_source=None, manifest=None)`（只构造 md_source/manifest）/
`build_subscribe_params(topics, session, *, filter=None, last_seq=None, channel=None)`/
`ws_subprotocols(token)`（`["pq.v1", "pq-token.<base64url(token)>"]`）/
`ENVELOPE_VERSION` / `ERROR_CODES` /
`PERIODS`（canonical 14 档周期：`M1/M2/M3/M4/M5/M10/M15/M30/M45/H1/H2/H3/H4/D1`）/
`TOPIC_ASSETS` / `TOPIC_KINDS`。

topic 形状（0.4.0 硬切）：市场 `{asset}.{kind}:{symbol}[:{period}]`（`tick`/`bar`）；交易/账户
`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`（单段 head、无
asset 前缀，rest 恰 1 段无 period）；通配 `*` 只允许订阅面最后一段整段（`order:*` 等）；
旧形 `{asset}.order:...` 等本地拒收（`ValueError`），`fut.*` 通配不再罩住交易事件。详见
`../../docs/topics.md`。

## 幂等键（`powerquant.idempotency`）

`ClientOrderIdGenerator(session).next_id()` →
`<session>/<yyyymmdd>/<rand6>/<seq:04d>`（北京日期；`/` 洗成 `_`；`rand6` 为每生成器
实例启动时生成的 `[a-z0-9]{6}` 随机因子；`PQClient` 的 prefix = `session`；同实例
seq 单调递增，跨重启/跨进程靠 rand6 防撞键）。服务端幂等注册表镜像持久化在数据目录
`idem_state.json`，桌面端重启自动恢复；文件损坏/版本未知时 fail-closed（拒绝带幂等键
下单并出声）。

## 公开符号（`__all__`）

`ENVELOPE_VERSION`、`ERROR_CODES`、`PERIODS`、`TOPIC_ASSETS`、`TOPIC_KINDS`、
`ClientConfig`、`ClientOrderIdGenerator`、`CommandError`、`Event`、`GateDenied`、
`InconsistentStateError`、`PQClient`、`PQError`、`PlaceOrderError`、`PlaceReceipt`、
`Req`、`Rsp`、`Strategy`、`UnknownOutcome`、`build_hello_params`、
`build_subscribe_params`、`parse_frame`、`validate_filter`、`validate_pattern`、
`validate_topic`、`ws_subprotocols`。
