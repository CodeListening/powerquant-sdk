# 策略编写范式（guide）

> 配套 API 参考：`docs/api.md`；契约语义：仓库 `docs/strategy-api/README.md`。

## 1. 生命周期

0.2.0 通道分工：命令（下单/撤单/查询）默认走 REST；WS 只保留事件流与 hello /
subscribe / unsubscribe / ping。启动校准顺序为**先建流、后快照、成功才一致**：

```
run() → WS 连接（子协议 pq.v1, pq-token.<base64url(token)>）→ hello（仅 md_source）
      → subscribe（session 基线 / 可选 filter / gap 判定）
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
receipt = await self.place_order(
    account="你的账户名",            # 必填：桌面端在册账户名
    inst="rb2705.SHFE",        # canonical 形态（品种月份在前）
    direction="buy", offset="open",
    order_type="gfd",          # gfd/fak/fok/market
    price=3200.0, volume=1,    # 市价单：order_type="market", price=None（线缆 0.0）
    client_order_id=None,      # 缺省自动生成；断线重放场景显式传入同一键
)
```

- **受理 ≠ 成交**：`receipt.state == "accepted"` 只表示过了风控进柜台；
  终态在 `on_order`（`status ∈ {filled, cancelled, rejected, risk_rejected}` 为终态）。
- **幂等键**：自动生成 `<session>/<yyyymmdd>/<rand6>/<seq:04d>`（rand6 见 api.md
  「幂等键」）；`receipt` 带原单参数（`account/inst/direction/offset/order_type/
  price/volume`），`self.retry(receipt)` 无 overrides 完整还原原单，只换显式覆盖项。
- **幂等**：同 `client_order_id` 重试（`self.retry(receipt, price=...)` 或带同键
  `place_order`）不会产生第二笔柜台单；不同策略身份撞同键会被服务端拒。服务端幂等
  注册表镜像持久化在数据目录 `idem_state.json`，桌面端重启自动恢复；文件损坏/版本
  未知时 fail-closed（拒绝带幂等键下单并出声），不要换新键绕过。
- **分歧窗口**：服务端 `timeout/unreachable` 或本地请求超时/传输异常均自动按键
  查询对账（使用真实下单账户）；仍未知抛 `UnknownOutcome`，捕获后先
  `await self.client.get_order_by_client_id(account, cid)` 复核，再决定是否
  `self.retry(cid, ...)`。**永不换新键补发**。
- **风控拒**：`PlaceOrderError.code == "risk_rejected"`，`message` =
  `[gate名] 原因`（如 `[order_volume] 手数超限`）——按码分流，不要解析文案。
- **权限拒**：REST 401/403 抛 `GateDenied`（`unauthorized` / `forbidden`，如只读凭证
  触写）；`PlaceOrderError` 仅订单命令失败。二者都是 `CommandError` 子类。
- **平仓助手**：`self.client.close_position(account, inst, volume=None)` 查持仓
  自动定方向/offset/手数（缺省市价单；无持仓抛 `CommandError`）；
  `self.client.flatten_all()` 为 **Beta**。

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
- `hello` 不再声明身份，只携带 `md_source`（插件面另带 `manifest`）。
- 鉴权恒开（含 loopback）：REST 请求恒带 `Authorization: Bearer <token>`；WS 握手
  报价 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（SDK 自动完成，
  无 `?token=`）。
- token 管理命令（`create_token` / `get_tokens` / `update_token` /
  `get_token_secret` / `revoke_token` / `delete_token`）仅 admin 级 token 可调；
  `get_token_secret` 是唯一明文出声面。每张 token 独立撤销；撤销后 SDK 下一请求
  收到 `unauthorized`（REST 401）/ WS 拒绝升级。
- 订阅过滤 `filter = {"account": [...], "asset": [...], "kind": [...]}`：字段内 OR、
  字段间 AND；pre-seq（被滤帧不耗 seq、不入补发窗）；切换 filter 必须重订阅
  （`subscribe(topics, filter=...)`），触发 `full_resync` 校准。

## 5. 行情选源（`md_source`）与历史查询 `source`

策略类属性 `md_source`（缺省 `None` = hello 不带该键 → 落服务端设置默认
`market_data.md_source_default` → 未设则合并流 `auto`）：

```python
class OfficialOnly(Strategy):
    md_source = "official"    # "auto"（显式锁定合并流）/ "local" / "official"
```

- 优先级：显式 `subscribe{channel}` > `hello.md_source`
  （`auto`/`local`/`official` 都算显式）> 服务端设置默认 > 合并流 `auto`；
  显式 `channel` 压过 `md_source`，且 bar 帧不投递（通道过滤只作用 tick）。
- `local` 只收本地聚合源 tick / 根 / forming；`official` 只收远程服务器源 tick / 根 /
  forming，且权威服务器根始终到手（迟到的会定向补投）；`auto` 合并流、同 `ts` 先到者
  一根；`seed` 合并根只进 `auto`。
- 客户端词表校验：非法 `md_source` 在连接前抛 `ValueError`，不发 hello（空串视同
  未带）；hello 应答不回显偏好。bar 的 `extra.src`（`local`/`seed`/`server`）供核验。
- 非行情帧不受选源约束；偏好随会话承继，缺口续传同 §3。

历史查询 `self.client.kline(symbol, period="M1", limit=100, source=None, *, begin_date=None, end_date=None, count=None)`（REST
`/api/v1/kline`；`limit` 缺省 100、`None` 省略键 = 不截断；`begin_date`/`end_date`
为 epoch 毫秒半开区间 `[begin, end)`；旧 `count` 为弃用别名，≥1 minor，与 `limit`
显式同传抛 `ValueError`；`/api/v1/latest_bar` 用 `rest_get` 带同名参数，SDK 无
`latest_bar` 便捷封装）：`source` 缺省不带 = `auto`（本地优先回源链）；`official` = 只查服务器
（不读本地窗，未连接 = 缺口如实 + 提示）；`local` = 只读本地窗与叠加根，不触发回源。
`meta.source`（`memory`/`server`/`mixed`）语义不变；词表外客户端 `ValueError`；
无 bar 返回 `ok` 空页（`bars: []`，`actual_begin_ts`/`actual_end_ts` 为 `None`），不再抛 `empty`。
详见 `docs/01-行情订阅策略.md` §7。

## 6. 示例

| 文件 | 演示 |
|---|---|
| `examples/ma_cross_demo.py` | 最小趋势策略（订阅 tick → 出信号 → 幂等下单 → 跟踪终态） |
| `examples/tick_printer.py` | 只读策略骨架（订阅 tick 打印，不下单） |
| `examples/place_and_cancel.py` | 模拟下单/撤单监控流程（仅日志，不下真单） |
| `examples/two_strategies_demo.py` | 两 token 同账户并存、归因各自独立（`strategy:<token-id>`） |
| `examples/readonly_gate.py` | 只读 token 下单被拒（REST 403 → `GateDenied`） |
