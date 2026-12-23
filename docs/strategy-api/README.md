# Strategy API v2.0 —— 机器可读规范与词典

> 状态：**v2.0**（WS 命令面整体移除，REST-first）。
>
> **契约正本 = 本目录**（机器可读 OpenAPI / AsyncAPI / JSON Schema / 词典）；
> 人类可读稿 = `docs/contract.md`（同版本，不互相冲突）。
> 改形状必须同波改：服务端 + SDK + 本目录 + `docs/contract.md` + 双侧测试（三方同步律）。

## v2.0 一页规则（通道分工）

> **「发起的走 REST，服务器推的走 WS。」** 客户端发起的一切命令与查询（含下单、
> 撤单、各类查询、管理面与探活 `ping`，共 68 条命令臂〔含 WS 会话四命令〕，其中
> REST 可达 65 条含 `ping`）走 `POST /api/v1/cmd` 与 17 条 GET；WS 连接
> **只**承载会话四命令 `hello` / `subscribe` / `unsubscribe` / `ping` 与事件推送
> （含断线补发、心跳）。完整判定规则见 `docs/strategy-api/README.md`。

| 面 | 承载 | 机器正本 |
|---|---|---|
| REST | 17 条 GET 快照查询 + `POST /api/v1/cmd` 全部命令（信封 `{v:1, req_id, cmd, params}` → 同一 `Rsp`） | `openapi.yaml` |
| WS | 上行只许 `hello` / `subscribe` / `unsubscribe` / `ping`；下行 = `Event` + 这四命令的 `Rsp` + 心跳帧 | `asyncapi.yaml` |

- **WS 上收到四命令之外的任何 cmd**（含未知命令名）→ `Rsp{ok:false}`，`error.code =
  malformed`、`error.message` 以 `[ws_command_removed]` 起头、`error.suggestion`
  指向 `POST /api/v1/cmd`；命令**不被分派**（无副作用）。信封 `cmd` / `req_id`
  原样回显。鉴权恒开：缺/坏凭证得 `unauthorized`、权限不足（如只读凭证触写
  命令）得 `forbidden`，均先于白名单判定。消费方判别：`code == "malformed" && message.startsWith("[ws_command_removed]")`。
- **信封版本 `v` 仍为 1**：v2.0 改变的是命令的传输归属，信封形状（Req / Rsp /
  Event）与错误码词表零改动。
- **身份与归因（token id）**：身份 = 凭证行 id（`token_create{id,...}`，创建后不可改）；
  `hello` 不声明身份（参数仅 `md_source` / `manifest`）。订单/调用
  `source = strategy:<token-id>`；旧形态 `strategy:<id>@<hash8>` 只读兼容（取 `@` 前段），
  新写入永不生成旧形态。

## 文件导航

| 文件 | 内容 |
|---|---|
| `openapi.yaml` | REST 面（OpenAPI 3.1）：`/api/v1/*` 路径、参数、响应、错误码、401/403 语义；`/api/v1/cmd` 为**命令正本** |
| `asyncapi.yaml` | WS 面（AsyncAPI 2.6）：`/ws` 会话四命令、事件推送、topic 词表、重连与补发语义、`ws_command_removed` 错误形 |
| `schema/envelope.req.json` | 请求信封 `{v, req_id, cmd, params}` |
| `schema/envelope.rsp.json` | 应答信封 `{v, type:"rsp", req_id, cmd, ok, data|error}` |
| `schema/envelope.event.json` | 事件信封 `{v, type:"event", topic, ts, seq, data[, replay]}` |
| `schema/hello.params.json` | `hello` 参数（`md_source` / `manifest` 插件面；不声明身份） |
| `schema/subscribe.params.json` | `subscribe` 参数（topics / filter / session / last_seq / channel） |
| `schema/place_order.params.json` | `place_order` 参数（含 `client_order_id`） |
| `schema/place_order.rsp.json` | `place_order` 受理应答（order_ref / state / deduped / source） |
| `schema/order.json` | 订单行 / `order:<合约>` 事件 payload |

> **topic 词表（12-23 硬切）**：市场 `{asset}.{kind}:{symbol}[:{period}]`（kind=`tick|bar`）；
> 交易/账户 `order:{symbol}` / `trade:{symbol}` / `position:{account}` / `account:{account}`
> （单段 head、无 asset 前缀，rest 恰 1 段无 period；通配 `order:*` 等）。旧形
> `{asset}.order:...` 拒收；`fut.*` 通配不再罩住交易事件。

schema 校验消费方：Python SDK 测试（`python/` pytest 读本目录校验样例帧）；
服务端与 SDK 双侧测试共享同一契约词表与样例帧。

### 交易会话静默（控制面 additive，桌面 push_direct 既有面）

服务端交易网关状态变化经控制面 `hq.channel:<id>` 事件直投全部在线 WS 连接
（desktop `crates/engine/src/engine.rs` `note_status` → `hub.push_direct`：
`seq=0`、`replay=true`，不计入会话补发窗、不推进消费方 expected、不受订阅词表
过滤）：`Event.data.code` = `channel_stopped` / `channel_resumed`（伴生 `channel` /
`status` / `error`）。信封 v1、WS 与 REST 命令词表、topic 词表均零改动；SDK
**不需订阅**该 topic。

- `channel_stopped` → 策略进入静默：仅回心跳（服务端 `Rsp{req_id:"-",cmd:"ping"}`
  与 WS 保活照常），停下单与交易查询（本地快速失败，沿用卡 D 专用码
  `trading_session_offline`：下单 `PlaceOrderError` / 查询 `CommandError`），
  保留内部状态、不抛错不退出。
- `channel_resumed` → 按现行 resync 惯例校准（accounts / positions / orders 三路
  REST 快照，reason=`channel_resumed`）；校准完成前沿用同一 `trading_session_offline`
  快速失败，校准成功自动恢复交易，失败保持静默/不一致态待下次 resumed。

## 版本政策

- **additive 直接进 v1 信封**：新增可选参数、新增命令、新增 topic、新增错误码、
  事件 data 内新增键——旧消费方不受影响即可合入（`v` 恒 1）。
- **破坏性升级 `v:2`**：改既有字段含义、删键、改词表、改状态语义——须新信封
  版本并保留 v1 过渡期（`v` 不匹配 fail-closed 拒收）。
- **v2.0 是文档版本号，不是信封版本号**：WS 命令面移除只改传输归属，信封仍
  `v:1`（见上「v2.0 一页规则」）。公开后的破坏性变更按 `v:2` 执行并保留弃用窗口。
- 错误码 `unknown` 恒兜底末位；上游新增码不炸旧消费方。

## 字段词典

### 时间单位

- 一律 **epoch 毫秒**（`ts` / `created_ms` / `connected_ms` / `last_seen_ms` /
  `accepted_ms`）。K 线 bar 的 `ts` 桶语义以契约约定为准（kline 应答内 `ts_convention` 键显式出声）。
- 事件 `ts` 语义：行情/回报事件 = **数据源时刻**（交易所 / 网关回报原样）；
  非数据事件（策略会话类）= 本机接收时刻。两种语义不混用同一 topic。

### 订单状态机（canonical）

`signal → risk_pass → submitted → reported → filled|cancelled|rejected`；
`risk_rejected` 恒终态；`unknown`（网关 token 越词表）保持非终态并出告警。
非法迁移拒收（状态机校验）。终态集 =
`filled` / `cancelled` / `rejected` / `risk_rejected`。
**策略侧状态词汇**：`accepted`（已受理）/ `rejected`（已拒绝）/
`unknown`（结果未知，需对账）/ `filled`（已成交）/ 终态沿用上方 canonical token。

### 受理 vs 完成

`place_order` 的 `Rsp.ok=true` **只表示已受理**（网关回执 Ok），≠ 成交；
终态以 `order:<合约>` / `trade:<合约>` 事件与
`get_order_by_client_id` / `get_orders` 查询为准。
**分歧窗口**：应答 `error.code = timeout`（回执超时）/ `unreachable`（回执
通道关闭）= 成败未知非终态——**禁止自动补发第二笔**；带 `client_order_id`
时按键查询后决定重试（同键重试不会产生第二笔柜台单）。

### 持仓口径

`position_model` 两口径：柜台查询快照 `"broker"`（持仓快照优先）与成交派生
净额模型 `"netting"`（无快照时使用）；今仓/昨仓拆分（`today_position` 等键）
非稳定契约，真实口径补齐前不得依赖。
快照元数据 additive：`AccountView` / `PositionSnapshot` 带 `as_of`（本机收到
柜台快照的 epoch 毫秒；未知省略键）与 `source`（`broker` / `computed`；
多账户持仓查询应答顶层可出 `mixed`）；`PositionSnapshot` 与 `get_positions` /
`/api/v1/positions` 应答顶层带 `stale`（该账户网关状态非 `connected` 即
`true`；多账户聚合为任一 `true`；事件帧恒 `false`）；`AccountView` 不带
`stale`，`PositionRow` 行内不加元数据键。

### bar `extra` 键（策略可见；SDK 只透传不解析）

bar 帧（`fut.bar:<symbol>:<period>` 事件与历史查询 bar）的 `extra` 为 additive 键表：

| 键 | 含义 |
|---|---|
| `src` | 来源类：`local`（本地聚合/本地合成）/ `seed`（种子合并根）/ `server`（服务器根/服务器 forming） |
| `tick_cnt` / `complete` / `first_tick_ts` / `last_tick_ts` | 完整性元数据（final / forming / 种子帧） |
| `forming` / `as_of_ts` / `last_cum_volume` / `last_cum_amount` | forming 标记、快照时刻、跨源去重累计量锚点 |
| `server_id` / `upstream_src` | additive：历史回源 bar 在 `extra` 可带 `server_id`（写入该 bar 的行情服务实例主键）与 `upstream_src`（上游来源原始值）；未知不带键；与 `extra.src` 不相撞、绝不覆盖。策略可见可核验，SDK 不解析 |

### 断线与补发（`replay` vs `full_resync`）

- `subscribe` 带 `session` + `last_seq` 重连：
  - 缺口在补发窗口内（固定 4096 帧）：`gap.advice="replay"`、按原 seq 补发
    `replay=true` 帧、`gap.replayed` 给出补发数；**补完再恢复交易判断**。
  - 超窗：`gap.advice="full_resync"`、`replay_available=false`——用 REST 快照
    （quote / accounts / positions / orders）重新校准；**状态一致前禁止下单**。
- 未知 session：按新会话处理（seq 基线从 0 起），SDK 必须出声不静默继承。
- `session` 由客户端自定（建议 `<token-id>/<实例>`）；seq 计序归属 session。

### 身份（token id）

| 概念 | 定义 | 归属 |
|---|---|---|
| `token_id` | 凭证行 id（`[a-z0-9][a-z0-9_-]*`，1~64；创建后不可改） | 身份与权限锚；`admin` / `default` 为保留值 |
| `permission` | 权限三档 `readonly` / `trade` / `admin`（`admin ⊇ trade ⊇ readonly`） | 凭证行；管理面命令不随 SDK 公开 |
| `session` | 事件续传与 seq 基线的键 | subscribe 声明（建议 `<token-id>/<实例>`） |

- `hello` 不声明身份：参数仅 `{md_source?, manifest?}`。
- 订单/调用 `source = strategy:<token-id>`（`default` 行即 `strategy:default`）；
  旧形态 `strategy:<id>@<hash8>` 只读兼容（取 `@` 前段），新写入永不生成。
- 保留行：`admin` = 锁定哨兵（不可用作凭证、不可查看 secret、不可管理/删除）；
  `default` = 受保护行（不可删，可改名/权限/密钥）。

### 错误码表（契约错误码词表）

| token | 语义 | REST 状态码 |
|---|---|---|
| `unreachable` | 下游不可达（fail-closed）；place_order 回执通道关闭 = 分歧窗口 | 200（信封内） |
| `timeout` | 超时（fail-closed）；place_order 回执超时 = 分歧窗口 | 200 |
| `malformed` | 畸形请求 / canonical 校验拒 / 幂等键撞键；**WS 上收到非会话命令**（message 前缀 `[ws_command_removed]`，v2.0） | 200 |
| `risk_rejected` | 风控引擎拒（message 恒 `[gate] reason`） | 200 |
| `write_mode` | 写模式闸（read_only/dry_run 户写拒绝） | 200 |
| `whitelist` | 产品白名单闸 | 200 |
| `meta_missing` | 元数据缺失 | 200 |
| `empty` | 查询为空（fail-closed 正确语义非故障） | 200 |
| `confirmation_required` / `rate_limited` | L2 确认门 / 限流（挂账） | 200 |
| `account_invalid` | 路由目标账户不存在 | 200 |
| `unauthorized` | 缺 Token / Token 无效或已撤销 | **401** |
| `forbidden` | 已认证但权限不足（readonly 触写） | **403** |
| `unknown` | 上游新增码兜底 | 200 |

### Token 与鉴权

- 身份 = token `id`（创建后不可改；`name` 仅展示可改）；权限三档
  `readonly` / `trade` / `admin`（`admin ⊇ trade ⊇ readonly`，新建缺省 `readonly`）。
- 命令：`token_create{id,name?,permission?,token?}`、`get_tokens{}`、
  `token_update{id,name?,permission?,token?}`、`token_secret_get{id}`
  （**唯一明文出声面**，admin 级）、`token_revoke{id}`、`token_delete{id}`（物理删除不留墓碑）；旧的明文读取命令已退役。
- 保留行：`admin` = 锁定哨兵（不可用作凭证、不可查看 secret、不可管理/删除）；
  `default` = 受保护行（不可删，可改名/权限/密钥）。`token_revoke` = 撤销并留墓碑
  （墓碑期间 id 不复用）；`token_delete` = 物理删除（不留墓碑、id 可复用）。
- 存储：仅保存哈希、不落明文；密钥明文仅经 `token_secret_get`（admin 级）按权限输出。
- 通道：REST `Authorization: Bearer <token>`；WS 握手子协议
  `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（服务端升级前
  验签，报价须含 `pq.v1` 才选定）。`?token=` 全部通道已删除。
- 鉴权恒开：无旁路开关，`127.0.0.1` 不例外；免鉴权仅 `/health` 与 SPA 静态。
- 多凭证：追加式创建、按 id 独立撤销、互不踢线；权限不足拒 `forbidden`。
- 审计：每次调用带凭证身份进审计；明文恒不落日志/审计/应答（`token_secret_get` 除外）。

### 远程边界

默认仅 `127.0.0.1`。非 loopback 绑定须显式关闭 `api.loopback_only`
（默认开=仅 loopback；关闭后允许局域网/远程/公网明文直连，鉴权恒开为
唯一门槛；公网明文下凭证在链路上明文传输；远程部署须使用 TLS / 受控代理，避免凭证明文传输）。
绑定审计 `api.bind`。
