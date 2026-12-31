# 排错手册（Troubleshooting）

> 错误语义以契约为准：错误码表见 [`strategy-api/README.md`](strategy-api/README.md)；
> 接入口径见 [`contract.md`](contract.md)。本文按「症状 → 原因 → 处置」组织。

## 症状速查

| 症状（SDK 异常 / 应答） | 直接原因 | 去哪节 |
|---|---|---|
| `GateDenied(code="unauthorized")`（REST 401） | token 缺失/无效/已撤销，或平台未登录（`reason="need_login"`） | [401](#401-unauthorized凭证无效) / [登录门](#登录门need_login平台默认锁) |
| `GateDenied(code="forbidden")`（REST 403） | 已认证但权限不足（如 readonly 触写）或行情权限域受限（`reason="scope_denied"`） | [403](#403-forbidden权限不足) / [scope_denied](#scope_denied403-行情权限域受限) |
| WS 关闭码 `1008`（reason `need_login`） | 平台登录失效/权限撤销（桌面端单次关闭） | [登录门](#登录门need_login平台默认锁) |
| `GateDenied(reason="scope_denied")`（403） | 行情数据授权域被拒（权限/权益） | [scope_denied](#scope_denied403-行情权限域受限) |
| `SubscriptionLimitError(code="subscription_limit")` | 订阅符号容量上限（非时间限流） | [subscription_limit](#subscription_limit订阅符号容量上限) |
| `CommandError(code="unreachable", details.reason="policy_unavailable")` | 无可用行情权限策略 | [policy_unavailable](#policy_unavailable无可用行情权限策略) |
| `PlaceOrderError(code="risk_rejected")`，message `[gate] 原因` | 服务端风控拒单 | [风控拒单](#risk_rejected风控拒单) |
| `InconsistentStateError` | 一致态未恢复时下了单 | [不一致态](#inconsistentstateerror不一致态拒单) |
| `UnknownOutcome(cid, detail)` | 分歧窗口且对账仍未知 | [分歧窗口](#unknownoutcome分歧窗口未知结局) |
| subscribe 应答 `gap.advice="full_resync"` | 缺口超出补发窗口 | [断线恢复](#断线恢复replay--full_resync) |
| 错误信封 `[ws_command_removed]` | 在 WS 上发了非会话命令 | [WS 命令被拒](#ws-上发命令被拒ws_command_removed) |
| `CommandError(code="malformed")`（撞键文案） | 不同策略身份撞同一幂等键 | [幂等键撞键](#幂等键撞键malformed) |
| 收不到行情 | 合约 code / 选源 / 订阅问题 | [收不到行情](#收不到行情) |
| `CommandError(code="empty")` | 查询为空（非故障） | [empty](#empty查询为空非故障) |
| `write_mode` / `whitelist` | 服务端只读模式 / 产品白名单闸 | [写模式与白名单](#write_mode--whitelist) |
| Node 下 `WebSocket is not defined` | Node 18/20 无全局 WebSocket | [Node WebSocket](#node-1820-报-websocket-未定义) |
| 浏览器跨域失败 | 服务端未放行 origin（CORS） | [浏览器 CORS](#浏览器-cors) |

## 401 `unauthorized`（凭证无效）

**含义**：鉴权恒开（本机 `127.0.0.1` 也不例外）；没有免鉴权通道。token 缺失、无效或已被撤销。

**处置**：

1. 确认传给 SDK 的是 API 服务页创建的凭证明文（不是 id，也不是名字）；
2. 在服务页确认该 token 未被撤销（撤销立即失效；已建立的 WS 连接保持到断开）；
3. 撤销重建或换发密钥在桌面「API 服务」页操作（需 admin 权限）；W-7 起 SDK 不再封装 `update_token`/`get_token_secret` 等 token 管理方法；
4. SDK 从不把 token 拼进 URL（REST 走 `Authorization: Bearer`，WS 走握手子协议）——如果你在别处手写了带 `?token=` 的 URL，那是已删除的旧通道，必然 401。

## 403 `forbidden`（权限不足）

**含义**：已认证，但该 token 权限档不够（典型：`readonly` token 调了 `place_order`）。

**处置**：在 API 服务页把该 token 权限升到 `trade`（或另建一张 trade token）。注意 403 是**配置问题不是重试问题**——不要循环重试。可运行 `python/examples/readonly_gate.py` 观察这一行为。

**审计**：拒单（含 readonly 触写）落审计，可在桌面端日志页（审计尾部）查看（`get_audit_tail` 只读面，admin 级；条目带 `token_id` / `permission` / `transport` / `code`，不含 Token 明文）。

## 登录门 `need_login`（平台默认锁）

**含义**：桌面端默认要求平台登录。未登录时仅七项白名单（登录/登出/状态等，以桌面 `LOGIN_WHITELIST` 为准）可达，其余命令返回 `unauthorized`（message `[need_login] 请先登录 PowerQuant`，行情读面 details 另带 `scope:"market_data"`）；WS 握手在锁定态直接 401 JSON 信封拒绝（details `reason:"need_login"`），已建连接在登录失效/权限撤销时由服务端以关闭码 `1008`（reason `need_login`）单次断开。

**SDK 行为**：401/403 与 WS `1008` 均抛 `GateDenied` / `GateDeniedError`（`reason` 取 `details.reason`，`details`/`suggestion` 原样保留），并停止自动重连；WS 握手 401/403 已知拒绝优先（REST `GET /api/v1/status` 探活只补信息，探活失败/超时不遮蔽，仍归闸不重连）；握手状态不可读时探活 401/403 才归闸（TS 浏览器拿不到握手状态，不宣称识别所有握手失败），两者都非闸门才按断线退避；不自动重放被拒命令，也不循环重扫登录二维码。手动 `subscribe()` 被拒时保留原已确认订阅集合，重连只重发已确认集合。

**处置**：在桌面端完成平台登录（扫码/授权）后重试或新建客户端；重启桌面端不会恢复登录，须重新授权。403 `scope_denied` 属权限/权益问题，检查 token 授权域/权益，不要循环扫码或重试。

## `scope_denied`（403 行情权限域受限）

**含义**：已登录但当前 token 缺少行情数据域授权（`forbidden`，`details.reason="scope_denied"`）。由真实行情命令（`md_subscribe`/`get_bars` 等 `md:api` 权限闸）触发，`details` 为 `{reason:"scope_denied",scope:"md:api",channel,op}`；`get_md_permission_policy` 查询本身不设 `md:api` 门，不会因此拒查。

**处置**：在桌面端检查 token 授权域/平台权益；属配置/权限问题，SDK 已停止自动重连与自动重放，不要循环扫码或重试。

## `subscription_limit`（订阅符号容量上限）

**含义**：订阅的行情符号数超过当前策略上限（容量上限，**不是**时间限流，无 `retry_after*`/`kind`）。`details` 精确键：`scope`、`policy_version`、`limit_type:"subscription"`、`limit`、`used_symbols`、`requested_new_symbols`、`channel?`、`op?`。SDK 抛 `SubscriptionLimitError`（带 `limit_type`/`limit`/`used_symbols`/`requested_new_symbols`/`policy_version` 属性），不自动重放。

**处置**：先退订不再需要的合约（`unsubscribe` / `md_unsubscribe`）释放名额，或缩小标的集合，或请操作员调整上限后显式重试；不要把本错误当时间限流做循环重试。

## `policy_unavailable`（无可用行情权限策略）

**含义**：`get_md_permission_policy()` 返回 `CommandError(code="unreachable")`，`details` 固定 `{scope:"market_data", reason:"policy_unavailable", op:"get_md_permission_policy"}`——桌面端当前无可用策略（未登录/未下发/本地无策略文件）。该查询本身不设 `md:api` 门；旧桌面端可能回 `malformed`「未知命令」，SDK 原样透传（不冒充 `UnsupportedFeature`），需升级桌面端。

**处置**：先确认桌面端已登录且策略已下发；重试仍失败则检查桌面端设置与日志。不要用零值/猜测值替代策略（SDK 校验严格 DTO：`policy` 不得为 `null`、`pending` 可空或同形、`source` 仅 `server`/`cache`/`default`、容忍 `qps_burst` 与未知扩展；缺键/错型抛 `ProtocolError`，不静默补 0）。

## `risk_rejected`（风控拒单）

**含义**：订单通过了鉴权，但被服务端风控引擎拒（每张订单必经风控，无旁路）。`message` 形如 `[gate名] 原因`，**按码分流，不要解析文案**。

常见 gate（additive；以实际 message 前缀为准）：

| gate 前缀 | 典型原因 |
|---|---|
| `kill_switch` | 风控停手开关已触发（联动撤清在挂单） |
| `order_volume` | 单笔手数超限 |
| `daily_volume` | 日内累计手数超限 |
| `frequency` | 报单频率超限 |
| `position_symbol` / `position_product` | 合约/品种持仓量超限 |
| `order_flow_day` | 日内订单流超限 |
| `self_trade` | 自成交嫌疑 |
| `margin_ratio` / `product_margin_ratio` | 保证金比例超限（估算依据缺失也 fail-closed 拒） |
| `price_band` | 价格超出涨跌停带（组合腿行情不可用同理拒） |
| `funds` | 资金不足（仅资金闸开启时） |
| `list` | 合约不在交易名单（含资产类门） |
| `metadata_missing` | 合约元数据缺失 |

**处置**：按 `code == "risk_rejected"` 捕获 `PlaceOrderError` 后按 `[gate]` 前缀分流；限流/手数类等冷却或调参；`kill_switch` 触发后在桌面端风控页恢复。风控设置属桌面端管理面，不在 SDK 命令面内。

## `InconsistentStateError`（不一致态拒单）

**含义**：`consistent == false`（启动校准未完成 / 补发中 / 重同步中 / 校准失败）时调用了 `place_order`，被 SDK 本地守卫拒绝——**没有发出网络请求**。

**处置**：这是保护不是故障。等 `consistent` 恢复（补发吞完或三路快照校准成功）；在 `on_resync` 里对齐内部状态（载荷 `partial/failed/errors` 非空说明校准未完成，别把空表当真值）。不要试图绕过守卫直接发原始命令。

## `UnknownOutcome`（分歧窗口未知结局）

**含义**：下单应答 `timeout` / `unreachable`（或本地超时、传输异常）= 成败未知。SDK 已自动按幂等键对账过一次，仍查不到结果。

**处置**（SDK 不自动补发，决策权在你）：

1. 先 `client.get_order_by_client_id(exc.context.account, exc.client_order_id)` 人工复核（原账户+原键）；
2. 确认要重试时，用同一上下文 `client.retry_place_order(exc.context)` 同键同参重试——`retryPlaceOrder` / `retry_place_order` 只接受 `RetryContext`，同键重试不会产生第二笔柜台单（`deduped=true` 出声），覆盖参数改单或换键都被本地拒；
3. **永远不要换新键补发**。

## 断线恢复（replay / full_resync）

- `gap.advice="replay"`：缺口在补发窗口（固定 4096 帧）内，服务端按原 seq 补发；SDK 处于不一致态，**吞完补发帧自动恢复**，无需干预。
- `gap.advice="full_resync"`：缺口超窗，SDK 走 REST 三路快照（accounts/positions/orders）校准并回调 `on_resync`；**三路全成才恢复**，任一路失败保持不一致态（载荷出声）。此时检查桌面端连接状态与网络。
- 重连时若日志出现「未知 session / 新会话」字样：说明服务端不认识该 `session`（如桌面端重启清了会话表），SDK 按新会话处理（seq 从 0 起）并出声——这是预期行为，不是丢数据。

## WS 上发命令被拒（`[ws_command_removed]`）

**含义**：契约 v2.0 起 WS 只承载 `hello / subscribe / unsubscribe / ping`；其他命令（含 `place_order`）在 WS 上会被拒绝信封顶回，`error.code=malformed`、message 以 `[ws_command_removed]` 起头，**命令不执行**。

**处置**：命令改走 `POST /api/v1/cmd`（SDK 的 `place_order` / 查询方法默认已走 REST；若你手写了 `request(cmd, transport="ws")`，去掉该参数即可）。

## 幂等键撞键（`malformed`）

**含义**：`client_order_id` 按（账户 + 键）幂等；**不同策略身份**用同一键会被拒（`malformed` + 撞键文案）。

**处置**：每个策略进程用独立 token / session（SDK 自动生成的键含 session 前缀与随机因子，天然不撞）；同键重试只在**同一身份**内做。

## 重启后幂等 fail-closed（`idem_state.json` 损坏/版本未知）

**含义**：服务端幂等注册表镜像在数据目录 `idem_state.json` 持久化，正常重启自动恢复；文件损坏/版本未知时，带幂等键的下单被拒并出声（fail-closed，不静默放行）——这是资金安全保护，不是循环重试可解决的故障。

**处置**：查看桌面端日志确认具体原因，按提示处置（恢复/清理损坏镜像前先确认没有在途未知订单）；不要通过换新键绕过。

## 旧形交易 topic 被拒（0.4.0）

**含义**：0.4.0 起交易/账户 topic 为单段 head（`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`）；旧形 `{asset}.order:...` 等被本地 `ValueError` / 服务端 `malformed` 拒收，`fut.*` 通配也不再罩住交易事件。

**处置**：把 `fut.order:*` / `fut.trade:*` / `fut.position:*` / `fut.account:*` 改为 `order:*` / `trade:*` / `position:*` / `account:*`；市场行情 topic 形状不变（`fut.tick:...` / `fut.bar:...`）。详见 [`topics.md`](topics.md)。

## 收不到行情

按顺序排查：

1. 合约 code 用规范形态（品种月份在前，如 `rb2705.SHFE` / `au2612.SHFE`）；
2. 把 topics 临时改成 `["fut.tick:*"]` 看是否有任意合约推送——有则是 code 写错，没有则是源未连；
3. 检查订阅参数 `channel` 是否为本机已连接通道的三段 gateway id（如 `md:ctp:default`，从 `discover()` 的 `channels[].id` 取）；裸 label / 两段 / 旧别名（`official`、`ctp-default`）会被服务端拒为 `malformed`「通道不存在」；`md_source` 已退役，不要再在 `hello` 里声明；
4. 桌面端行情连接状态在桌面端界面确认（SDK 侧不管理行情通道连接）。

K 线：订阅 `fut.bar:<合约>:<周期>` + `on_bar`，或 `client.get_bars(..., channel="md:...")` 拉历史（显式三段实例；只返回 final bar——桌面默认 `include_forming=false`，SDK 不暴露该参数；零根三态：`meta.loading=true` 回 `timeout`、无数据回 `empty`、上游故障回 `unreachable`（`details.reason="upstream_error"`），见 [`topics.md`](topics.md#5-bar-与周期词表14-档)）。

## `empty`（查询为空，非故障）

`get_order_by_client_id` 查无此键、`get_order` 无此单等返回 `code="empty"`——这是 fail-closed 的正确语义，不是错误；按业务分支处理即可。

## `write_mode` / `whitelist`

- `write_mode`：服务端处于只读/演练模式（桌面端设置），写命令被拒——在桌面端切换写模式；
- `whitelist`：合约不在产品白名单内——在桌面端白名单设置里加入该合约（或改用名单内合约）。

## Node 18/20 报 WebSocket 未定义

Node ≥ 22 与浏览器有全局 `WebSocket`；Node 18/20 需注入工厂（`npm i ws`，类型 `npm i -D @types/ws`）：

```ts
import WebSocket from "ws";
const client = new PQClient({ baseUrl, token: "<token>", session: "s/i-1",
  webSocketFactory: (url, protocols) => new WebSocket(url, protocols) as unknown as globalThis.WebSocket });
```

## 浏览器 CORS

浏览器直连需服务端放行本页 origin（桌面端 API 服务页的 CORS 设置，加入你的页面地址）。`ts/examples/dashboard.html` 的运行说明里有同样提示。跨域与鉴权正交：开了 CORS 仍要带 token（REST Bearer / WS 子协议）。

## 还是不行？

- 带上这些信息提 issue：SDK 语言与版本、最小复现代码、完整错误信封（`ok/code/message/suggestion`），**不要附 token 明文与账户信息**；
- 先自查 [`faq.md`](faq.md) 与 [`architecture.md`](architecture.md)（生命周期/幂等/断线三章解释了大部分「为什么」）。
