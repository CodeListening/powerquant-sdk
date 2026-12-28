# 策略编写范式（guide）

> 配套 API 参考：`docs/api.md`；契约语义：仓库 `docs/strategy-api/README.md`。

## 1. 生命周期

0.2.0 通道分工：命令（下单/撤单/查询）默认走 REST；WS 只保留事件流与 hello /
subscribe / unsubscribe / ping。启动校准顺序为**先建流、后快照、成功才一致**：

```
run() → WS 连接（子协议 pq.v1, pq-token.<base64url(token)>）→ hello（空参数）
      → subscribe（topics + 显式 channel / session 基线 / 可选 filter / gap 判定）
      → 无缺口/续传完 → REST 快照校准（accounts/positions/orders 三路全成）
      → consistent=True → on_start()（一致态就绪，允许下单）
      → on_tick / on_bar / on_order / on_trade / on_position / on_account   …
      → （断线）→ 自动重连 → hello → subscribe(session+last_seq)
              → gap=replay：不一致态 → 吞补发帧 → 恢复（启动未校准则补做快照）
              → gap=full_resync/未知 advice：不一致态 → REST 快照 → on_resync → 三路全成才恢复
      → stop() → on_stop() → 关闭（异常/Ctrl-C 同样收尾）
```

- **快照校准失败**（任一查询失败）→ 保持 `consistent=False`（`place_order` 被守卫
  拦截），`on_resync` 载荷带 `partial=True`、`failed=[...]`、`errors={...}` 出声；
  启动阶段 `Strategy.run` 不会抢跑 `on_start`，等重连校准恢复一致后再调。
- 事件回调本身不会因不一致态暂停；下单以守卫为准（策略内也可看 `self.consistent`）。

回调约定：

| 回调 | 触发 | data 形状 |
|---|---|---|
| `on_start` | 首次一致态就绪 | — |
| `on_stop` | `stop()` 后、关闭前（异常/Ctrl-C 也保证） | — |
| `on_tick` / `on_bar` | 行情事件 | Tick / Bar 行（`symbol/ts/last/volume/...`）；`on_bar` 每 tick 触发（含运行中帧），SDK **原样透传**不做合并/改写（`extra.src` 等不改写）；周期合成与状态语义见 `docs/02-Bar合成与订阅规则.md` §4 |
| `on_order` | `order:*` | Order 行（`status/source/client_order_id/...`） |
| `on_trade` | `trade:*` | Trade 行 |
| `on_position` | `position:*` | `{account, positions:[...]}`（净额模型） |
| `on_account` | `account:*` | 资金读数 |
| `on_resync` | full_resync / 启动校准 | `{reason, accounts, positions, orders, ts_client, partial, failed, errors}` |
| `on_consistency` | 一致性态翻转 | `bool`（仅在值变化时通知） |

回调异常不拖垮事件泵（记录含回调标识与异常的日志继续；`Strategy` 层保留原兜底）；一致性守卫类错误原样上抛由策略决策。

## 2. 下单范式（幂等 + 一致性 + 风控）

```python
receipt = await self.client.place_order(
    account="你的账户名",            # 必填：桌面端在册账户名
    inst="rb2705.SHFE",        # canonical 形态（品种月份在前）
    direction="buy", offset="open",   # offset 显式必填（无默认 open 本地补齐）
    order_type="gfd",          # gfd/fak/fok/market
    price=3200.0, volume=1,    # 市价单：order_type="market", price=None（线缆 0.0）
    client_order_id=None,      # 缺省自动生成；断线重放场景显式传入同一键
)
```

- **受理 ≠ 成交**：`receipt.state == "accepted"` 只表示过了风控进柜台；
  终态在 `on_order`（`status ∈ {filled, cancelled, rejected, risk_rejected}` 为终态）。
- **幂等键**：自动生成 `<session>/<yyyymmdd>/<rand6>/<seq:04d>`（rand6 见 api.md
  「幂等键」）；`receipt.context` 为原单重试上下文（原账户 / 原 `client_order_id` /
  原订单参数）。
- **幂等与重试**：同 `client_order_id` 重试（`client.retry_place_order(receipt.context)`）
  不会产生第二笔柜台单；不同策略身份撞同键会被服务端拒。服务端幂等
  注册表镜像持久化在数据目录 `idem_state.json`，桌面端重启自动恢复；文件损坏/版本
  未知时 fail-closed（拒绝带幂等键下单并出声），不要换新键绕过。重试只接受本客户端
  SDK 签发且未改写的 `RetryContext` 冻结快照（改回执/复制/重建/改键/换账户/改价均被拒，
  零请求）；显式重试强制走完整签票流程（有效 WS 连接下也不复用旧票），普通新单仍复用有效票。
  显式 `client_order_id` 须为 1~128 UTF-8 字节且不含任何空白（含 U+0085；空串/全空白/首尾空白/超长在首次签票前拒；
  schema 写 128 字符，服务端 Rust 按字节限，以字节为准）；仅省略时自动生成，自动键同样过此校验（含空白/超长 session 前缀清洗/截断并追加 8 位哈希）。
- **分歧窗口**：服务端 `timeout/unreachable` 或本地请求超时/传输异常（含发单后回包截断/
  读体超时、应答缺必要字段或回显键/对账行身份错配）均自动按键对账（使用真实下单账户）；
  对账查到 `rejected`/`risk_rejected` 按确定拒绝抛 `PlaceOrderError`（不引导重试），
  同键重放 `deduped=true` 且 `state=unknown` 仍抛未知、`state=rejected` 按拒绝抛；仍未知抛
  `UnknownOutcome`（携带同一 `exc.context` 与 `client_order_id`），捕获后先
  `await self.client.get_order_by_client_id(exc.context.account, exc.client_order_id)` 复核，
  再用 `await self.client.retry_place_order(exc.context)` 同键同参重试。**永不换新键补发**；
  未决期间策略应冻结原意图（保留原账户/原键/原参数），不得由后续信号生成新键。
- **风控拒**：`PlaceOrderError.code == "risk_rejected"`，`message` =
  `[gate名] 原因`（如 `[order_volume] 手数超限`）——按码分流，不要解析文案；确定拒绝不重试。
- **权限拒**：REST 401/403 抛 `GateDenied`（`unauthorized` / `forbidden`，如只读凭证
  触写）；`PlaceOrderError` 仅订单命令失败。二者都是 `CommandError` 子类。
- **单一入口**：`place_order` 是唯一订单入口（无 `futures_order` / `stock_order` 糖衣）：
  `offset` 显式必填，`None` 表示 wire 不发 `offset` 键（股票由服务端按 direction 派生并
  过滤显式 offset），期货须显式传词表值（`open`/`close`/`close_today`/`close_yesterday`）；
  `volume` 单位期货=手、股票=股；票据由 SDK 内部自动签票/续票，无公开 `sync_ticket` 入参。
  Strategy 不转发下单/重试命令，一律走 `self.client`。
- **平仓**：客户端不再提供 `close_position` / `flatten_all`；持仓规则与执行真源在服务端，
  平仓单由策略用 `place_order` 显式传方向、`offset` 与手数。

## 3. 一致性纪律（SDK 已执法）

`strategy.consistent == False`（缺口补发中 / 重同步中 / 快照校准失败）时调用
`place_order` 直接抛 `InconsistentStateError`。策略需要做的只有两件事：

1. 在 `on_resync(snapshot)` 里用 REST 快照对齐自己的内部状态（如持仓镜像）；
   载荷 `partial/failed/errors` 非空说明校准未完成，不应把空表当真值；
2. 不要试图绕过守卫直接发 `request("place_order", ...)`。

## 4. 身份与凭证

- **身份 = token id**：订单 `source` 恒为 `strategy:<token-id>`（由服务端握手验签
  得到的 token 决定，客户端不能伪报）；`default` token 归因 `strategy:default`。
- 0.4.0（BREAKING）起交易/账户事件 topic 为**单段 head、无 asset 前缀**：
  `order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`
  （通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `{asset}.order:...`
  等拒收，`fut.*` 通配不再罩住交易事件。市场行情 topic 形状不变
  （`fut.tick:<symbol>` / `fut.bar:<symbol>:<period>`）。
- `strategy_id` / `instance_id` 已退役；策略类只保留 `session`（断线续传基线，
  缺省自动生成）与可选 `filter`（订阅过滤）。
- `hello` 不再声明身份，只带可选 `manifest`（插件面）；`md_source` 已退役（未知键 fail-closed `malformed`）。
- 鉴权恒开（含 loopback）：REST 请求恒带 `Authorization: Bearer <token>`；WS 握手
  报价 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（SDK 自动完成，
  无 `?token=`）。
- token 的创建、轮换、查看明文与撤销均在桌面「API 服务」页（admin 管理面）操作，
  **SDK 不封装 token 管理方法**（W-7 收敛）。每张 token 独立撤销；撤销后 SDK 下一请求
  收到 `unauthorized`（REST 401）/ WS 拒绝升级。
- 订阅过滤 `filter = {"account": [...], "asset": [...], "kind": [...]}`：字段内 OR、
  字段间 AND；pre-seq（被滤帧不耗 seq、不入补发窗）；切换 filter 必须重订阅
  （`subscribe(topics, filter=...)`），触发 `full_resync` 校准。

## 5. 行情路由与历史查询 `source`

策略类属性 `channel`（三段 gateway id，如 `"md:ctp:default"`；`topics` 含行情 topic
时必填，缺失/空白本地抛 `ChannelRequiredError`、不发帧；`hello.md_source` 选源已退役）：

```python
class CtpTickStrategy(Strategy):
    channel = "md:ctp:default"    # 行情的唯一路由口径（三段 gateway id）
```

- 行情路由唯一口径 = 显式三段 `channel`：裸 label / 两段 / 旧别名（`official`、
  `ctp-default` 等）由服务端拒为 `malformed`「通道不存在」，无隐式兜底；纯交易 topic
  可省略 `channel`。
- bar 的 `extra.src`（`local`/`seed`/`server`）仍如实标注来源类，供核验。
- 非行情帧不受通道过滤约束。

W-5 起历史/快照读面统一走显式实例（旧 `kline()` / `quote()` 与 `source` 参数已删）：
`self.client.get_bars(symbol, period="D1", *, channel="md:pq:default", limit=None, begin_date=None, end_date=None)`
（`channel` 必填三段 gateway id；`limit` 正整数、`begin_date`/`end_date` 为 epoch 毫秒半开 `[begin, end)`；
零历史行服务端回 `empty`，SDK 抛 `CommandError(code="empty")`；最新 final bar 取同实例 `limit=1` 尾行）
与 `self.client.get_snapshots(symbols, *, channel=...)`（应答 `snapshots`）。
`meta.source`（`memory`/`server`/`mixed`）语义不变。详见 `docs/01-行情订阅策略.md` §7。

## 6. A股行情查询与能力发现（S4）

统一门面 `PQClient` 新增九方法（含 QTICK `get_detail`、发现面 `discover`），均走 `POST /api/v1/cmd`、原样返回应答 `data` 的 dict（`discover()` 为 dict 直透 + 属性访问）；公开面为平铺方法，无 `pq.market` / `pq.trading` 嵌套门面（桌面规格 §9 嵌套门面**非当前承诺**）：
`ensure_md_subscribed(symbols, *, channel=None, source=None)`、`get_bars(symbol,
period="D1", *, channel=None, limit=None, begin_date=None, end_date=None)`、
`get_snapshots(symbols, *, channel=None)`、
`get_detail(symbol, kind="tick", *, channel=None, begin_ts=None, end_ts=None, limit=None)`、
`get_instruments(*, channel=None, market=None, kind=None, q=None, limit=None,
offset=None)`、`get_f10(symbol, *, channel=None, section=None)`、`get_finance(symbol,
*, channel=None)`、`get_xdxr(symbol, *, channel=None)`、`get_channel_caps(*,
channel=None)`。旧 `kline(...)` / `quote(...)` 已删除。

除 `get_channel_caps` 外各方法的 `channel` 恒必填：只认显式参数，缺失/空白本地抛
`ChannelRequiredError`（不发请求；不再有 `default_channel` 默认通道配置）；
`channel` 唯一口径为三段 gateway id `md:<type>:<label>`（内置
`md:stock-local1:default` / `md:stock-local2:default`，裸 label / 两段 / 旧别名由
服务端回 `malformed`「通道不存在」、SDK 以 `CommandError` 透出）。切换供数方只改
`channel` 参数、方法签名不变。

```python
cfg = ClientConfig(ws_url="ws://127.0.0.1:9600/ws")
client = PQClient(cfg)
await client.get_finance("600519.SH", channel="md:stock-local1:default")  # 显式三段 id
```

`get_channel_caps` 忠实直通（每次直取服务端应答、无缓存、不做字段解释/过滤/合成），
无参列举全部、不套默认 channel，显式 `channel=""`/空白本地拒。
`discover()`（唯一公开发现入口，固定走 `GET /api/v1/discover`）返回 `DiscoverResult`
（`dict` 子类，应答 `data` 原样直通 + `.count`/`.channels`/`.accounts`/`.permissions` 属性访问）；
缺必填键或类型错抛本地 `ProtocolError`（不静默零行降级）；`channels`/`accounts`/`permissions`
由服务端按 token 档位裁剪（readonly 账户空表、trade 仅启用账户、admin 全量），SDK 不二次过滤，
合法空表不抛；老桌面端未知命令 `malformed` 原样透传 `CommandError`（仅 `code="unsupported"` 抛 `UnsupportedFeature`）。
`ensure_md_subscribed` 亦忠实直发 `md_subscribe`，不预检 caps，服务端无能力/无通道/
畸形参数按既有错误透传。`subscribe(topics, *, channel=None)` / `connect(..., channel=None)` 的
`channel` 条件必填：含行情 topic（tick/bar/市场通配或 `*`）时须显式传三段 gateway id，
缺失/空白本地拒、不发帧；纯交易/账户 topic 可省略（真源 `subscribe.params.json`）。
`get_bars` 纳入 `channel` 必填（显式选源，缺能力直接报错、不回退）。未选 channel 抛 `ChannelRequiredError`（`PQError` 子类，非 `CommandError`），
与 `UnsupportedFeature`（仅目标通道/服务端回 `code="unsupported"`，`CommandError` 子类）
及 `ProtocolError`（SDK 本地 DTO 形状错）严格区分；`get_bars` 零历史行服务端回 `empty`（`CommandError`），
不再返回成功空页。
交易面只保留单一 `place_order` / `retry_place_order`（无糖衣、无客户端 `close_position` /
`flatten_all`）；其余 `stock_*` 方法组仅登记路线图；详见 `docs/api.md` 与
仓库 `docs/contract.md`「A股行情查询与能力发现」。

### 原生 bar 订阅（服务端/框架合成）

SDK 不做 tick→bar 合成；需要 bar 时直接订阅服务端原生 bar topic，框架按周期合成并推
final/forming 帧，`on_bar` 原样收到服务端帧 `data`（`forming` / `complete` / `src` 等语义见
`docs/02-Bar合成与订阅规则.md` §4）；权威历史用 `get_bars`：

```python
class BarStrategy(Strategy):
    channel = "md:ctp:default"
    topics = ["fut.bar:rb2701.SHFE:M5"]      # 精确主题：forming/final 都推

    async def on_bar(self, bar):
        if bar.get("extra", {}).get("forming"):
            return                               # 运行中快照：只更新本地状态
        if not bar.get("extra", {}).get("complete", True):
            return                               # 半截桶：丢弃
        ...
```

## 7. 示例

| 文件 | 演示 |
|---|---|
| `examples/ma_cross_demo.py` | 最小趋势策略（订阅 tick → 出信号 → 幂等下单 → 跟踪终态） |
| `examples/tick_printer.py` | 只读策略骨架（订阅 tick 打印，不下单） |
| `examples/place_and_cancel.py` | 模拟下单/撤单监控流程（仅日志，不下真单） |
| `examples/two_strategies_demo.py` | 两 token 同账户并存、归因各自独立（`strategy:<token-id>`） |
| `examples/readonly_gate.py` | 只读 token 下单被拒（REST 403 → `GateDenied`） |

### 账户域与连接命名（W-7）

- 连接统一用 `client.connect(...)`（Python 原 `start` 已删，无别名；`Strategy.run` 内部亦调 `connect`）。
- 账户域查询/交易读/撤单全部显式传非空 `account`：`cancel_order(account, order_id)`、
  `get_order(account, order_id)`、`get_order_by_client_id(account, client_order_id)`、
  `get_positions(account)`、`get_position_details(account)`、`get_orders(account, status=None, source=None)`、
  `get_trades(account)`、`get_account_instruments(account, channel)`（另必填 `channel`，返回 `instruments` 行数组）、
  `get_funds(account)` / `get_accounts(account)`（后者返回资金视图 `AccountView` 而非账户配置档案）。
- 服务端对 `cancel_order` / `get_order` 校验订单归属：跨账户撤单回 `malformed`（与「无此在挂订单」同文案，0 存在性泄漏、
  `details` 只回显请求方 `account`），跨账户查询回 `empty`；SDK 本地先拒空白/缺省 `account`（抛 `ValueError`、零网络）。
- 具名校准用 `await client.resync(account, reason="manual")` 返回 `ResyncResult`；回调事件注解已对应
  `Tick` / `Bar` / `Order` / `Trade` / `PositionSnapshot` / `AccountView` 等 canonical `TypedDict`
  （运行时仍为原 dict，`Tick` 五档平铺 `bid_price1` 等不 reshape，`extra` 原样保留）。
