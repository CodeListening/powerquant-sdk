# Strategy API v2.0 —— 机器可读规范与词典

> 状态：**v2.0**（2026-12-20，SDK 0.2.0 决策包 §7 终审批准：**WS 命令面整体移除，
> REST-first**；未公开无过渡期义务）。v1.0 冻结件 = 2026-12-14 `feat/strategy-api-v1`
> 落地件。上游正本 = `docs/reviews/sdk-020-decision-pack-20261220.md` §7；消费方 =
> 服务端（`server/src/ws.rs` / `http.rs` / `cli.rs`）、Python SDK（`sdk/public/python/`）、
> TS SDK（WP-C）、第一方界面与 CLI；契约向量（`fixtures/contract/strategy-api-cases.json`，
> 双侧测试共读）。
>
> **命令 / topic / 字段只在两处定义**：本目录（机器可读）与
> `docs/交易契约.md`（人类可读，同波同版本，不互相冲突）；`总体方案 §8`
> 只留指针。改形状必须同波改：服务端 + SDK + 本目录 + 交易契约 +
> fixtures 契约向量（三方同步律）。

## v2.0 一页规则（通道分工）

> **「发起的走 REST，服务器推的走 WS。」** 客户端发起的一切命令与查询（含下单、
> 撤单、各类查询、管理面与探活 `ping`）走 `POST /api/v1/cmd` 与 GET；WS 连接
> **只**承载会话四命令 `hello` / `subscribe` / `unsubscribe` / `ping` 与事件推送
> （含断线补发、心跳）。完整判定规则见 `docs/接口通道分工.md`。
> 计数分母（规格 §5.1，真源 `authz.rs` 的 `COMMAND_TABLE` / `GET_ROUTE_TABLE` / `LOGIN_WHITELIST`
> 与 `ws.rs` 的 `WS_COMMANDS`，四个分母不可混用；R10 契约向量实测冻结）：
> 分类全集 **86** = Read **42** / Trade **9** / Admin **35**（含 WS 会话四命令）；
> REST 命令可达 **83** 条（含 `ping`，全部经 `POST /api/v1/cmd`）；WS 会话命令 **4** 条
> （`hello` / `subscribe` / `unsubscribe` / `ping`）；`/api/v1` GET **16** 条（15 Read + `/api/v1/tokens` Admin，含
> `/api/v1/discover`；W-5 删旧 `/api/v1/kline`、`/api/v1/latest_bar` −2），另免鉴权 `/health` **1** 条、`/ws` 升级 **1** 条。

| 面 | 承载 | 机器正本 |
|---|---|---|
| REST | 16 条 GET 路由 + `POST /api/v1/cmd` 全部命令（信封 `{v:1, req_id, cmd, params}` → 同一 `Rsp`） | `openapi.yaml` |
| WS | 上行只许 `hello` / `subscribe` / `unsubscribe` / `ping`；下行 = `Event` + 这四命令的 `Rsp` + 心跳帧 | `asyncapi.yaml` |

- **WS 上收到四命令之外的任何 cmd**（含未知命令名）→ `Rsp{ok:false}`，`error.code =
  malformed`、`error.message` 以 `[ws_command_removed]` 起头、`error.suggestion`
  指向 `POST /api/v1/cmd`；命令**不被分派**（无副作用）。信封 `cmd` / `req_id`
  原样回显。鉴权恒开：缺/坏凭证得 `unauthorized`、权限不足（如只读凭证触写
  命令）得 `forbidden`，均先于白名单判定。消费方判别：`code == "malformed" && message.startsWith("[ws_command_removed]")`。
- **信封版本 `v` 仍为 1**：v2.0 改变的是命令的传输归属，信封形状（Req / Rsp /
  Event）与错误码词表零改动。
- **身份与归因（token id）**：身份 = 凭证行 id（`token_create{id,...}`，创建后不可改）；
  `hello` 不声明身份（参数仅可选 `manifest`；`md_source` 已退役）。订单/调用
  `source = strategy:<token-id>`；旧形态 `strategy:<id>@<hash8>` 自 W-10 起拒收
  （解析/装载一律 malformed/fail-closed，存量历史须先经离线迁移），新写入永不生成旧形态。
  正本：`docs/凭证身份与订阅修改方案.md`（§1 身份模型）。

## 登录门与权限口径（MD-W2 / R10）

- **统一登录门（默认锁）**：PowerQuant 账号未登录时，除七条登录白名单
  （`get_auth_status` / `get_auth_mp_status` / `auth_qr_start` / `auth_qr_poll` /
  `auth_mp_qr_start` / `auth_mp_qr_poll` / `auth_logout`）外的全部命令（含 WS 会话命令）
  一律回 `unauthorized`：message `[need_login] 请先登录 PowerQuant`，details
  `{reason:"need_login"}`（行情命令另带 `scope:"market_data"`），REST HTTP **401**。
  无游客兜底；**P8 裁决（2026-12-30）**：所有新 Engine 一律匿名起步（桌面/无头/新旧版本密文全覆盖，只认本实例新扫码），同实例断网可重验，回退旧版无保护；短时离线（网络故障/5xx/429）先锁业务、保留密文并周期复验（不等于凭证被拒），仅上游明确拒绝（401/403）才按失效须重新扫码，外票重启须重新授权。
- **过门次序（真源 `authz.rs` / `ws.rs`）**：先按分类表验身份（缺 Token / Token 无效或
  已撤销回 `unauthorized`「Token 无效或已撤销」，message **不含** `[need_login]`，details 缺席，
  REST HTTP **401**）→ 权限档（已认证但不足回 `forbidden` HTTP **403**；七登录白名单只豁免
  登录门、不豁免原权限档）→ 平台登录门（锁定态非七白名单回 `401 [need_login]`，在通用限流前）→
  通用 QPS/日配额 → WS 白名单四命令 → `md:api` scope。全部 GET 路由按 `GET_ROUTE_TABLE`
  分档，账户域 GET 按授权域裁剪：越权账户/未授权账户域拒绝回 **403** `forbidden`。
- **行情 scope `md:api`**：已登录但未授权或撤销 `md:api` 时行情访问回 `forbidden`：
  message `[scope_denied]` 起头，details `{reason:"scope_denied",scope:"md:api",channel?,op}`，
  REST HTTP **403**；登录/已登录态恢复自动连接行情通道，跳过停用、自动连接关与 Manual 调度通道，pq 另验 `md:api` 权益；登出/登录失效断开全部行情通道含手动连接。
- **用量与限额**：`rate_limited`（`limit_type` ∈ `qps`/`daily`/`quota_ledger`）先判日配额
  （`daily`/`quota_ledger`）再判滑窗 QPS，均带 `scope:"market_data"`（账本 `quota_ledger` 必带
  `scope`）；`quota_ledger` 的 `reason:"quota_ledger_unavailable"` 不带 `used`。并发刷新忙
  忙拒仅强制 pq 刷新 `instruments_pq_refresh` 回 `{reason:"refresh_inflight",op}`（无 scope/limit_type/retry），
  通用 `instruments_refresh` 无 busy 承诺。订阅品种数上限超限 `subscription_limit`（容量上限，非时间限流，不带
  `retry_after*`）。权限策略由服务端下发并约 30s 内跨设备生效，多设备合计可超限属已知限制（P0-01）。
  日配额按北京自然日、账本 `accounts/<账户哈希>/md_quota.json` 落盘重启不清零；账本损坏/缺失
  按 fail-closed 回 `quota_ledger`。
- **旧全局订阅隔离**：升级不迁移、不删除旧全局 `md_subscriptions` 段；账户维度订阅落
  `accounts/<账户哈希>/md_subscriptions.json`，与旧全局订阅隔离，升级后提示按账号重选订阅。
- **存量交易能力冻结**：登录门只限制未登录访问，不宣称物理禁用存量交易能力。
- **WS 会话**：登录态失效时连接以 Close 1008 `need_login` 关闭（SDK 停止自动重连并重新扫码）。
  WS 的 `subscribe` 携显式 `filter.account: []` 须在授权域展开前回 `malformed`（不展开为全量）。

### 登出撤销失败与恢复（P8 裁决，2026-12-30）

- **启动**：所有新 Engine 一律匿名起步（桌面、无头、新旧版本密文全覆盖，只认本实例新扫码）；
  同实例断网可重验；回退旧版无保护。
- **登出三败**（清密文 + 主/备墓碑全失败）：本地先退出；`POST /api/v1/cmd` 的 `auth_logout`
  恒回 HTTP **200** + `ok:false` + `error.code="inconsistent"`，固定 `message`
  「本机已退出，撤销未确认。请修复数据目录写入权限或释放空间后重试登出，再重新扫码。」，
  `suggestion`「仍失败请联系管理员，勿回退旧版。」；**无 `data` / `details`，不自动重试**。
  401/403 探活保持原匿名响应；外部票据撤销失败独立报「外部票据撤销未确认，请管理员核查并重签」，
  不声称已留墓碑、不覆盖三败。UI 本地先匿名，取码/轮询/离线均保留告警
  （`revokeError`），仅服务端核实清空成功或新扫码登录成功才清除；未知异常仅提示「结果未知」，
  不虚称成功或已撤销。
- **诊断可见性**：`get_auth_status.snapshot` 仅 privileged（LocalSession、admin 含有效 admin 外票）
  见固定 `revoke_error`；其余（含外票）`revoke_error:null`，匿名后外票仍 401；
  `get_auth_status.snapshot` 不新增 `status`/`diagnostics`/`readiness`/`health` 字段；
  `/api/v1/status`、`diagnostics`、`readiness`、`/health` 不加字段、不改健康；
  重启无法判断历史三败，仅进程内告警。
- **三败审计**：`audit_log` 与 tracing 仅 `auth.sealed_revoke` +
  `source=logout|upstream|cleanup`、`outcome=cleared|primary|fallback|unconfirmed`，
  去 path 与原始异常；审计失败不改命令结果。禁票、密文、指纹、Cookie、账号、路径、URL、原错
  进入任何投影（不泄凭据/路径原文）。
- **恢复**：人工停全部实例 → 数据目录仅将 `settings.json` 的 `auth.session_key_sealed` 置空
  （保留其余键）→ 复读确认 → 才可清对应 `auth_revoked.marker` / `auth_revoked.fallback.marker`
  （普通文件）→ 再启扫码；禁递归删、禁删 `tokens*`、禁整删配置；目录冲突交管理员；无新 CLI；
  新扫码不代表远端旧会话已注销。

## 文件导航

| 文件 | 内容 |
|---|---|
| `openapi.yaml` | REST 面（OpenAPI 3.1）：`/api/v1/*` 路径、参数、响应、错误码、401/403 语义；`/api/v1/cmd` 为**命令正本** |
| `asyncapi.yaml` | WS 面（AsyncAPI 2.6）：`/ws` 会话四命令、事件推送、topic 词表、重连与补发语义、`ws_command_removed` 错误形 |
| `schema/envelope.req.json` | 请求信封 `{v, req_id, cmd, params}` |
| `schema/envelope.rsp.json` | 应答信封 `{v, type:"rsp", req_id, cmd, ok, data|error}` |
| `schema/envelope.event.json` | 事件信封 `{v, type:"event", topic, ts, seq, data[, replay]}` |
| `schema/hello.params.json` | `hello` 参数（仅可选 `manifest` 插件面；不声明身份；`md_source` 已退役 fail-closed） |
| `schema/subscribe.params.json` | `subscribe` 参数（topics / filter / session / last_seq / channel） |
| `schema/place_order.params.json` | `place_order` 参数（`offset` 期货必填/股票可省；可选 `client_order_id`、必填 `sync_ticket` 字符串（`ticket_id`）） |
| `schema/place_order.rsp.json` | `place_order` 受理应答（order_ref / state / deduped / source） |
| `schema/sync_init.params.json` | `sync_init` 参数（session / transport: rest\|ws） |
| `schema/sync_confirm.params.json` | `sync_confirm` 参数（session / applied_seq / mode: snapshot_only） |
| `schema/sync_confirm.rsp.json` | `sync_confirm` 成功应答（sync_ticket / consistent / renewed） |
| `schema/order.json` | 订单行 / `order:<合约>` 事件 payload（model Order serde） |

> **topic 词表（12-23 硬切）**：市场 `{asset}.{kind}:{symbol}[:{period}]`（kind=`tick|bar`）；
> 交易/账户 `order:{symbol}` / `trade:{symbol}` / `position:{account}` / `account:{account}`
> （单段 head、无 asset 前缀，rest 恰 1 段无 period；通配 `order:*` 等）。旧形
> `{asset}.order:...` 拒收；`fut.*` 通配不再罩住交易事件。

schema 校验消费方：Python SDK 测试（`sdk/public/python` pytest 读本目录校验样例帧）；
契约向量双向镜像：`crates/server/src/ws/tests.rs::strategy_api_contract_cases`（真分发：会话命令经 WS
连接路径、其余命令经 REST 命令核）+ `ui/tests/strategyApi.spec.ts`（形状/词表镜像）。

## 股票行情查询面（S4 6 条 Read 命令臂 + QTICK `get_detail`）

全部命令 `channel` 恒必填、无缺省路由（缺 / 空 → `malformed`，details 带候选；`channel` 唯一口径为三段 gateway id `md:<type>:<label>`，
裸 label / 两段 / 旧别名（`official`、`ctp-default` 等）一律 `malformed`「通道不存在」，无隐式兜底）；`get_channel_caps` 例外（`channel?`
可选，缺省列全部 `market_data` 网关；旧 `gateway` 参数 fail-closed）。通道未挂对应能力 → `unsupported`。
`domains` 词表：`market_data` / `history` / `universe` / `company_info` / `finance`。

| 命令 | params | 能力（domains） | 应答 data |
|---|---|---|---|
| `get_security_list` | `{channel, market?: "SH"\|"SZ"\|"BJ", kind?: "stock"\|"index"\|"fund", q?, limit?, offset?}` | `universe` | `{channel,gateway,data_date,total,offset,limit,securities:[{symbol,name,exchange,kind,price_tick,lot_size,alias_of?}],note?}`；只读本地码表缓存（零网络），码表未加载 → `unreachable`（`[unavailable]`）；合法零行（筛选无命中）保留空数组并带 `note` |
| `get_f10` | `{symbol, channel, section?}` | `company_info` | 缺 `section` 为目录 `{channel,gateway,symbol,sections:[{name,file,size}],note?}`（零目录带 `note`）；带 `section` 为 `{channel,gateway,symbol,section,text[,note]}`；正文命中用词词表置空并附 `note`；栏目不存在/空 → `empty`（details 带 `channel/op/symbol/reason`，reason=`no_data` 或 `not_in_universe`） |
| `get_finance` | `{symbol, channel}` | `finance` | `{channel,gateway,symbol,finance}`（磁盘缓存同日有效，跨日刷新；负缓存 60s） |
| `get_xdxr` | `{symbol, channel}` | `finance` | `{channel,gateway,symbol,count,records,note?}`（全史一次抓全、24h 有效；负缓存 60s）；合法零行（无除权除息记录）保留空 `records` 并带 `note` |
| `get_bars` | `{symbol, period, channel, limit?, begin_date?, end_date?}`（`channel` 必填三段 gateway id，显式选实例、缺能力直接报错、不回退；`source` 参数已退役）| 来源链 | 有根成功：`{symbol,period,actual_begin_ts,actual_end_ts,ts_convention,bars,meta}`，`meta` 精确键集 `source/actual_begin_ts/actual_end_ts/gaps/remote/loading/partial`（`meta.remote` 为规范短三段；部分回源失败另带 `remote_error{code,message}` 与 `note:"回源失败：缺口如实保留"`）；历史口只取 final、`limit` 取最近 N 根、不附 forming（桌面默认 `include_forming=false`；无 `limit` 本地叠 forming 属独立展示路径）；零根三态：在途 `timeout`（`details` 含 `reason:"loading"`、`loading:true`、`partial:true`、`note`）、已证空 `empty`（`reason:"no_data"`）、源失败 `unreachable`（`reason:"upstream_error"`、`upstream_code`、`upstream_error`、`note`），`details` 另含短三段 `channel`/`op`/`symbol`/`period`/`begin_date`/`end_date`/`limit`；`source`（含 `auto`）显式传入拒 `malformed`；最新 final bar 取同实例查询尾行（`limit=1`）；bar 仅来自原生历史（`HistorySource`）或通道原生推送（现无），不做 tick 合成 |
| `get_channel_caps` | `{channel?}` | — | `{channels:[{id,channel,type,assets,domains,commands,tick_mode,connected,notice}]}`（`id` 为三段 gateway id `md:<type>:<label>`）；缺省列全部 `market_data` 网关；`commands` 映射 `market_data→md_subscribe` / `history→get_bars` / `universe→get_security_list` / `company_info→get_f10` / `finance→get_finance,get_xdxr` |
| `get_detail` | `{channel, kind:"tick", symbol, begin_ts?, end_ts?, limit?}` | `history`（仅 qmt 登记） | `{channel,kind,symbol,begin_ts,end_ts,limit,count,ticks:[…],decoded:{snapshots,unknown,malformed}}`；半开区间 `[begin_ts, end_ts)`，limit 缺省 1000 上限 10000；非 tick kind 回 `unsupported`（details 带 `supported_kinds:["tick"]`）；区间无 tick 回 `empty`（`reason=no_data`）；未连接回 `unreachable` |

- `get_security_list` 的 `securities[]` 行是证券列表旁路 `SecurityRowOut`（其
  `lot_size` 取码表 `volunit`），**未进 canonical `Instrument`**：规格 §3.1 中 canonical
  `Instrument` 的 additive `lot_size` / `board` 当前无股票生产行（合约表无股票行），
  恒 `None` 缺席；`board` 无真实上游来源，禁止猜板块或写死。旁路 `lot_size` 与
  canonical `lot_size` 不同源，不宣称同形。
- 直观错误约定：参数词表外/必需键缺 → `malformed`；目标通道无该能力 →
  `unsupported`（服务端 message 为纯业务文案并点名规范短三段通道，`suggestion` 指向
  `get_channel_caps`；SDK `CommandError` 拼 `[{code}]` 后恰有一个词头，不再手写重复前缀）；
  通道未连接/数据未就绪 → `unreachable`（同样纯文案）。
- **订阅回执逐标的（SUBS-FIELDS additive）**：`md_subscribe` 成功应答在既有汇总键
  （`added` / `expanded_symbols` / `derived_legs` / `channels` / `route`）之外新增
  `symbols[]`，按请求符号序逐项给出 `{symbol, ok, effective_channel, fields, seed_status}`：
  `effective_channel` 为解析到的三段通道 `md:<type>:<label>`；`fields` 为该通道该标的
  实际产出的 Tick 字段名清单；`seed_status` ∈ `seeded`（本订阅期 CTP M1 种子任务已尝试）/
  `pending`（CTP 且可用 `pq:` 历史源可得）/ `empty`（CTP 无可用种子源）/ `unsupported`
  （非 CTP 无该机制）。同一批部分符号校验失败时不再整单失败：成功项正常落盘下发并带三字段，
  失败项为 `{symbol, ok:false, reason, error}`（`error` 沿用 `{code,message}` 错误对象形状，
  `reason` ∈ `invalid_symbol` / `index_not_allowed`），失败项不落盘不下发；全部符号失败时
  仍回整单 `malformed`。WS `subscribe` 的 `md_expansion` 同步新增 `symbols[]`（同类逐项条目，
  失败 `reason` ∈ `invalid_symbol` / `index_not_allowed` / `limit_exceeded` / `readonly`）。

### 行情权限查询与合约表刷新（R10）

| 命令 | 档位 | params | 应答 / 错误 |
|---|---|---|---|
| `get_md_permission_policy` | Read | 严格 `{}`（非对象/未知键拒 `malformed`） | 有效策略 13 键：`policy`（恒为 5 键 `policy_version/qps_per_sec/daily_limit/subscription_symbol_limit/effective_at_ms`，成功不为 `null`）、`policy_version`、`qps_per_sec`、`day`（北京日 `YYYY-MM-DD`）、`day_used`、`day_limit`、`subscription_symbol_limit`、`used_symbols`、`last_fetch_ms`、`last_fetch_ok`、`last_reject_reason`、`source`、`pending`；无可用策略回 `unreachable`，details 精确 `{scope:"market_data",reason:"policy_unavailable",op:"get_md_permission_policy"}`；`used_symbols` 按原授权域（原签发 owner）投影可见且未暂停的**生效**订阅品种去重数（特权身份看全量并集；策略不可用且保留订阅意愿时计数为 0，不数盘上意愿行），与 `get_md_status`、`GET /api/v1/status` 三面同值 |
| `get_md_status` | Read | — | `md_permission` 摘要 6 键 `{policy_version,qps_per_sec,day_limit,day_used,subscription_symbol_limit,used_symbols}`（无策略时四个限额键为 0 哨兵，`day_used` 仍取账号账本真实用量，`used_symbols` 取生效用量：策略不可用且保留意愿时为 0，非一律六零）；`used_symbols` 同上述原授权域投影去重口径，`day_used` 为账号级账本且三面一致；`GET /api/v1/status` 只读调用同一投影，不写订阅/配额状态 |
| `instruments_refresh` | Admin | 严格 `{}`（拒客户端指定来源；非对象/未知键 `malformed`） | 成功 `{report,status,instruments_pq}`；链首日限闸 details 带 `op:"instruments_refresh"`、`kind:"instruments"`、无 `channel`；无并发 busy 特例 |
| `instruments_pq_refresh` | Admin | 严格 `{}` | 强制走 pq 会话面分页取表绕来源链；并发中 `{reason:"refresh_inflight",op:"instruments_pq_refresh"}` |

其他命令档位：`diagnostics_export`（Admin，含审计尾部）、`get_announcements`（Read）、
`feedback_submit`（Trade，写语义）。

### 空值与错误语义（规格 §6，三类空须可区分）

| 类 | 情形 | 回码/形状 | details / 标注 |
|---|---|---|---|
| ① 上游无行情数据 / 数据域为空 | 有该能力但区间无 tick / 快照全缺席 / 栏目不存在 / 码表外符号 / 未知订单或幂等键 | `ok=false`，`code=empty` | `details` 必含 `channel`（或 `account`）/ `op` / 关键参数（`symbol`/`symbols`/`begin_ts`/`end_ts`/`order_id`/`client_order_id` 等）/ `reason`（枚举 `no_data`｜`not_in_universe`；快照另带 `missing_symbols`）；`get_f10`/`get_finance`/`get_xdxr` 经能力层统一 `channel/op/symbol/reason` |
| ② 通道无此能力 / 不支持的周期·类型·kind | 通道 ops 不含该操作；`get_detail` 非 tick kind；`get_bars` 非支持周期；`subscribe_tick`/`get_snapshots` 无能力 | `ok=false`，`code=unsupported` | `details` 必含 `channel` / `op` / 请求参数回显（如 `symbol`/`period`/`kind`/`symbols`、`get_bars` 另含 `begin_date`/`end_date`/`limit`、`get_detail` 另含 `supported_kinds` 与 `begin_ts`/`end_ts`）/ `supported_ops` / `unsupported_ops` / `doc_ref`（`resources/channel_ops_doc.json#<op>`）；`get_bars` 周期不支持另带 `reason` 说明 |
| ③ 合法零行列表（账户域：当日无记录） | `get_orders` 当日无委托、`get_trades` 当日无成交、`get_positions` 当日无持仓、`get_position_details` 无明细、`get_xdxr` 无记录、`get_security_list`/`get_f10` 零行、`get_accounts`/资金无记录 | `ok=true` 保留空数组/空表 | 必须带显式注记：顶层 `note`（其余列表；`get_positions`/`get_position_details` 已有 `note` 字段并追加零行说明），不得无声冒充成功空页；`get_orders`/`get_trades`/`get_accounts` 带 `session` 时注记落 `meta.note` |

> W-5 空页语义：历史查询（`get_bars`）零行改回 ① `empty`（不再 `ok=true` + `bars:[]` + `meta.note`）；账户域列表零行仍为正常空表 + 注记。旧 GET `/api/v1/kline`、`/api/v1/latest_bar` 已退役（路由不存在，显式 `source=auto` 不可达）；`get_bars` 的 `source` 参数已退役并拒 `malformed`。
- topic 示例（asset 词表已含 `stock` / `idx` / `fund`）：`stock.tick:600519.SH`、
  `idx.bar:000300.SH:D1`、`fund.tick:510300.SH`；历史 K 线统一走 `get_bars`。
- **bar 来源口径（全通道不合成）**：期货与股票同口径——bar 只来自原生历史
  （`get_bars` / `HistorySource`）或通道原生推送（现无）；服务端不做 tick→bar
  合成，forming bar 由策略端自行聚合（`extra.src=local` 仅指既有本地聚合根，
  不代表新增合成承诺）。
- **统一能力注册模型**：接口定义者是契约层——行情共同面 = engine `Gateway` trait
  （单一 trait，ctp / pq / `StockMdGateway` / `StockLocal2Gateway` 均为实现类，
  交易插槽缺省实现）；查询面 = 能力 trait 族（engine `HistorySource`；server
  `UniverseSource` / `CompanyInfoSource` / `FinanceSource`），channel 通过注册
  能力对象声明能力，不往 `Gateway` 塞方法；调用面 = 本表命令形状 + topic 词表。
  `channel = (type, label)`，装配时绑定一个 Gateway 实现 + 若干能力对象（server
  能力注册表键 = gateway id `type:label`；history 另登记 engine 历史源注册表）。
  新 channel 上线清单：① 实现 `Gateway`（行情面；交易源另覆写交易插槽）；
  ② 按支持域实现能力 trait 适配器；③ `md_registry` 工厂一臂 + 类型静态声明一臂
  （`assets` / `domains` / `tick_mode` / `notice`，`channel_type_caps`）；④ 能力
  注册表登记（键 = gateway id；无历史源则不注册，查询该域回 `unsupported`）。
- **能力发现（`get_channel_caps` 定版行）**：`{gateway, channel, type, assets[],
  domains[], commands[], tick_mode, connected, notice}`。`assets` / `domains` /
  `tick_mode` / `notice` 均为类型级静态事实（代码真源
  `md_registry::channel_type_caps`，不合成、不推断）：

  | type | assets（现状核对） | domains | tick_mode | notice |
  |---|---|---|---|---|
  | `ctp` | `["futures"]`（订阅集合 = 合约表在交易期货与组合，期权不订） | `["market_data"]` | `push` | `null` |
  | `pq` | `["futures","index"]`（期货 + 三只 CFFEX 标的指数；非 CFFEX 指数拒） | `["market_data","history"]`（`PqHistory` 已注册；CTP 未注册 history） | `push` | `null` |
  | `stock-local1` | `["stocks","index","fund"]`（引擎「股票类」判定 = SH/SZ/BJ 6 位代码 class ∈ {Stocks, Index, Fund}，不含三只 CFFEX 指数） | 五域全 | `poll` | 第三方行情合规文案 |
  | `stock-local2` | `["stocks","index","fund"]`（SH/SZ 股票·指数·基金；BJ 网关拒收，文案指向 `stock-local1`） | `["market_data"]`（无历史 / 宇宙 / 资料域：不注册历史源与能力对象，四查询域显式指定它回 `unsupported`） | `push` | 第三方行情合规文案（与 `stock-local1` 同文案） |
  | 其他/未登记 | `[]` | `[]`（可被运行期注册表补全） | `null` | `null` |

  - 期货两例对位：`pq:official` 具备 `market_data` + `history`（`PqHistory` 对位
    `StockMdHistory`）；`ctp:*` 仅 `market_data`，`get_bars` 按符号选源时 CTP 不参与，
    对 ctp 发 `get_bars` 域查询回 `unsupported`。
  - 股票两例对位：`stock-local1:default` 五域全（`StockMdHistory` + 三个 server
    能力适配器）；`stock-local2:default`（Q-S3 装配，内置行 `auto_connect=false`、
    `enabled=true`，用户手动连）首期仅 `market_data`（`tick_mode=push`），
    四个查询域显式指定它回 `unsupported`。
  - 策略/SDK 查询口径：按需要的域 + 资产过滤 caps 得可用 channel 列表，取其中一个
    `(type, label)` 发起调用；切换供数方仅改 `channel` 参数，命令签名与字段不变
    （字段差异按既有差异矩阵：期货 OI/结算价、股票 L2 无 OHLC 等，不做引擎归一）。
    SDK 的 caps 直通/过滤属纯客户端便捷方法，不新增线命令。
- 能力自描述：`get_md_channel_types` 对已登记类型另带可选键 `assets` / `domains` /
  `tick_mode`（`stock-local1` / `stock-local2` 另有 `notice`）；`get_channel_caps` 为运行期实例级能力清单。

## 发现面（`discover_channels` / `GET /api/v1/discover`）

`GET /api/v1/discover`（`http.rs:539`）与 `POST /api/v1/cmd` 的 `discover_channels`
同一数据源（`registry.rs::discover_channels_json`），属 Read 档；`channels[]` 行与
`count` 语义不变。缺/坏凭证 **401** + 信封 `unauthorized`，权限不足 **403** + 信封
`forbidden`；业务错误恒 HTTP 200 查 `error.code`。additive 输出：

- `accounts[]`：`{id, type, label, enabled, ops[], ops_count}`，服务端按已验身份裁剪：
  `readonly` 档恒空表（不见交易面）；`trade` 档为启用账户与票面授权账户的交集；`admin` 档
  （含本地会话）全量含停用账户。`ops` 词表 = `place_order` / `cancel_order` / `get_orders` /
  `get_order` / `get_order_by_client_id` / `get_trades` / `get_positions` /
  `get_position_details` / `get_accounts` / `get_account_instruments`，按当前档位经 authz
  分类表过滤（`place_order`/`cancel_order` 属 trade 以上）。
- `permissions`：`{permission, local_session, visible_scopes[], accounts_visible}`；
  `visible_scopes`：`readonly→["market_data"]`、`trade→+["accounts","trading"]`、
  `admin→+["admin"]`。SDK 可在本地先行拦截，终判仍在服务端命令鉴权。

## 版本政策

- **additive 直接进 v1 信封**：新增可选参数、新增命令、新增 topic、新增错误码、
  事件 data 内新增键——旧消费方不受影响即可合入（`v` 恒 1）。
- **破坏性升级 `v:2`**：改既有字段含义、删键、改词表、改状态语义——须新信封
  版本并保留 v1 过渡期（`v` 不匹配 fail-closed 拒收）。
- **v2.0 是文档版本号，不是信封版本号**：WS 命令面移除只改传输归属，信封仍
  `v:1`（见上「v2.0 一页规则」）。策略 API 未对外公开，故不设过渡期。
- 错误码 `unknown` 恒兜底末位；上游新增码不炸旧消费方。

## 字段词典

### 时间单位

- 一律 **epoch 毫秒**（`ts` / `created_ms` / `connected_ms` / `last_seen_ms` /
  `accepted_ms`）。K 线 bar 的 `ts` 桶语义见 `model::time::BAR_TS_CONVENTION`
  （`get_bars` 应答内 `ts_convention` 键显式出声）。
- 事件 `ts` 语义：行情/回报事件 = **数据源时刻**（交易所 / 网关回报原样）；
  非数据事件（策略会话类）= 本机接收时刻。两种语义不混用同一 topic。

### 订单状态机（canonical，model 冻结）

`signal → risk_pass → submitted → reported → filled|cancelled|rejected`；
`risk_rejected` 恒终态；`unknown`（网关 token 越词表）保持非终态并出告警。
非法迁移拒收（`OrderStatus::transition`）。终态集 =
`filled` / `cancelled` / `rejected` / `risk_rejected`。
**策略侧状态词汇（M3-09 冻结）**：`accepted`（已受理）/ `rejected`（已拒绝）/
`unknown`（结果未知，需对账）/ `filled`（已成交）/ 终态沿用上方 canonical token。

### 受理 vs 完成

`place_order` 的 `Rsp.ok=true` **只表示已受理**（网关回执 Ok），≠ 成交；
终态以 `order:<合约>` / `trade:<合约>` 事件与
`get_order_by_client_id` / `get_orders` 查询为准。
**分歧窗口**：应答 `error.code = timeout`（回执超时）/ `unreachable`（回执
通道关闭）= 成败未知非终态——**禁止自动补发第二笔**；带 `client_order_id`
时按键查询后决定重试（同键重试不会产生第二笔柜台单）。

### 下单参数（账户资产分支）

wire 字段：`account`（必填）`inst` `direction`(buy/sell) `offset?` `order_type`
`price` `volume` `client_order_id?` `sync_ticket`（必填）。字段名以 schema 为准
（规格 §3/§9 的 `side`/`type` 为模型别名，wire 仍用 `direction`/`order_type`）。

- `offset`：**期货类账户**（ctp/paper 等）必填，缺失回 `malformed`（`details`
  带 `expected_fields:["offset"]`）；**股票类账户**（t2sdk）可省略，网关翻译层按
  `direction` 派生（buy→open、sell→close）并过滤显式值（不报错、不透传；显式值
  仍按词表校验）。
- `order_type`：词表 gfd/fak/fok/market；账户通道不支持的类型由网关前置拒 →
  `unsupported`（`details` 带 `supported_order_types`；t2sdk 股票现货仅 gfd，
  ctp/paper 四类型全支持）。
- `client_order_id`：可选；省略 = 不启用幂等（每次直接发柜台）。建议携带（按
  账户+键幂等，断线重放同键只一笔）。
- **SDK 口径（W-6）**：双包只暴露单一 `place_order` / `placeOrder`（无 `futures_order` /
  `stock_order` 糖衣与 `close_position` / `flatten_all` 客户端工具）；`offset` 显式必填、
  无默认 `"open"` 本地补齐（`None`/`null` 表示 wire 不发键，由服务端按股票账户派生）；
  票据为内部状态，SDK 自动签票/续票，无公开 `sync_ticket` 入参；公开一处
  `retry_place_order` / `retryPlaceOrder`，仅接受含原账户、原键与原订单参数的
  `RetryContext`（`receipt.context`；未知结果异常携带同一 `context`），禁止仅键/覆盖参数
  重试；按键复核 `get_order_by_client_id` 仍显式传 `account`。Strategy 只调用自身
  `client`，不转发下单/重试命令。

### 撤单 / 按号查询归属（W-7）

- `cancel_order` / `get_order` 的 `params` 恒为 `{account, order_id}` 两键必填（缺/空白回 `malformed` + `details{account,op,reason,order_id,expected_fields}`，HTTP 200）。
- `cancel_order` 只撤该 `account` 名下在挂单：跨账户与撤未知在挂单同回 `malformed`（同一「无此在挂订单…」文案，`details{account,op,reason,order_id}`，0 存在性泄漏、不触网关撤单）。
- `get_order` 只在指定 `account` 名下查单：跨账户与未知订单统一 `empty`（与 `get_order_by_client_id` 跨账户 `empty` 一致）。
- SDK 双包同步：账户域读/撤/按号查全部本地强制显式非空 `account`（`get_account_instruments` 另强制 `channel` 且返回 `instruments` 行数组）；`discover()` 固定走 `GET /api/v1/discover`，缺必填/错型抛 SDK 本地 `ProtocolError`（非 wire 错误码）；SDK 删公开 `request/rest_get/rest_cmd`、token 管理与 `get_strategies` 封装。

### 双侧一致性协议（sync ticket，下单门）

`place_order` 必填 `sync_ticket`，先由服务端签发、再由服务端同一函数校验；`cancel_order`
（撤单 = 降风险操作）豁免本门，无票即可撤销。ticket 只防「状态未校准时误下单」的事故防护，
不作安全边界（安全边界恒为 token 鉴权 + 每单风控）。

- **REST-only 流程**：`POST /api/v1/cmd` 发 `sync_init{session, transport?:"rest"}` →
  回 `watermark_seq` / `epoch` / `snapshot{orders,trades,positions,accounts}` / `counts` /
  `topic_tracking` / `resync_hint`；随后 `sync_confirm{session, applied_seq: watermark_seq,
  mode:"snapshot_only"}` 签票。`snapshot_only` 要求快照与 confirm 之间 hub 水位未推进
  （`clock.last_seq == watermark_seq == applied_seq`）；期间有交易类事件则回
  `inconsistent{seq_gap}`，须重拉快照。
- **WS 同步流程**：`subscribe{topics, session, last_seq?}` 建留存态与补发窗，客户端按
  `get_orders`/`get_positions`/`get_trades`/`get_accounts`（带 `session` 时应答带
  `meta{watermark_seq,session_epoch,as_of_ms}`）校准并将事件连续应用至
  `applied_seq >= watermark_seq`，再 `sync_confirm{session, applied_seq}`（省略 `mode`）
  签票；周期 confirm 续期（未过期时 `ticket_id` 不变、`renewed=true`）。
  断线或 full_resync → 旧票作废，回到重同步。
- **票据形状**：`sync_confirm` 成功回 `data.sync_ticket{ticket_id, session, watermark_seq,
  epoch, expires_at, expires_at_ms}`（票据对象）；`place_order.sync_ticket` **只收字符串
  `ticket_id`**（去空白非空；W-8 起 `{ticket_id}` 对象/数字/null/空白一律按缺票 `ticket_missing` 拒）。
- **有票 / 失效**：票据校验先于来源绑定、幂等、风控与柜台；无票（`ticket_missing`）/
  未知或作废（`ticket_invalid`，含服务重启、WS 断线）/ 过期（`ticket_expired`，TTL 300s）/
  epoch 变（`epoch_changed`）/ 水位缺口（`seq_gap`）一律回 `inconsistent`，
  `details` 带 `account` / `op:"place_order"` / `reason` / `client_order_id` /
  `query_cmd:"get_order_by_client_id"`，不占幂等键、不扣风控预留、不发柜台。

### 持仓口径

`position_model` 两口径：柜台查询快照 `"broker"`（持仓快照优先）与成交派生
净额模型 `"netting"`（无快照时使用）；今仓/昨仓拆分（`today_position` 等键）
非稳定契约，真实口径补齐前不得依赖。
快照元数据 additive（规格 §3.2 三层，真源 `crates/model/src/trade.rs`，
全部 `#[serde(default, skip_serializing_if="Option::is_none")]`：缺席=未知、显式 `0`=已知零）：
- ①**模型行**：`crates/model` 的 `Account` / `Position`（Hub 事件与存量快照载荷）；
  `Account.stale`（bool）仅模型载荷有值，`as_of` / `source`（`broker`/`computed`/`mixed`）
  / `session_epoch` 为 additive；`Position` 无 `source`，行内不加元数据键。
  `as_of` = 本机接收时刻（`apply_account_at` 注入、`>0` 才写，不得以 `refreshed_at`
  或 HTTP 生成时间代替），旧行无接收证据 `as_of=None`（不出键）且 `stale=true`。
- ②**查询 DTO**：`AccountView`（`/api/v1/funds`、`get_accounts`/`sync_init` 应答行）
  **没有 `stale` 键**（模型行有 ≠ DTO 行有）；持仓查询（`get_positions` /
  `/api/v1/positions`）顶层带 `as_of` / `source`（单值或 `mixed`）/ `stale`
  （账户网关非 `connected` 即 `true`，多账户任一 `true`）；`PositionSnapshot.stale`
  事件帧恒 `false`。
- ③**会话元信息**：`session_epoch` 仅 `sync_init` 与带 `session` 的 `get_accounts`
  在应答出口注入 `AccountView`（会话时钟递增），模型 `Account` 与 Hub 事件保持缺席，
  REST `/api/v1/funds` 侧保持 `None`；交易应答另有快照头
  `meta{watermark_seq,session_epoch,as_of_ms}`，与行级元信息分开。多账户不给全局-single 结论。
- `Position` 行级 additive：`sellable_qty`（三柜台已填：CTP 按方向汇总 `volume−平仓冻结`、
  paper 按在挂平仓冻结、T2 取 `enable_amount` clamp 到 `[0,volume]`，engine 聚合组内
  全有值才求和、派生行恒 `None`）、`cost_price`（仅 T2 股票段 `>0` 有限值填充）、
  `locked_qty` / `lock_reason`（无真实上游来源，全生产方恒 `None` 登记）；缺席不出键，
  不构造 `Some(0)` 冒充真零。

### bar `extra` 键（策略可见；SDK 只透传不解析）

bar 帧（`fut.bar:<symbol>:<period>` 事件与历史查询 bar）的 `extra` 为 additive 键表：

| 键 | 含义 |
|---|---|
| `src` | 来源类（07A）：`local`（本地聚合根，非 tick 合成）/ `seed`（种子合并根）/ `server`（服务器根/服务器 forming）；全通道不合成 tick→bar，forming bar 由策略端自行聚合 |
| `tick_cnt` / `complete` / `first_tick_ts` / `last_tick_ts` | 完整性元数据（final / forming / 种子帧） |
| `forming` / `as_of_ts` / `last_cum_volume` / `last_cum_amount` | forming 标记、快照时刻、跨源去重累计量锚点 |
| `server_id` / `upstream_src` | M6-10D2D additive：hq 历史 `get_bars` 回源 bar 的写入实例主键与上游来源（hq 存储 `src` 原值：`1`=ctp-linux 自聚合 / `2`=外部补源）；未知不带键；与 `extra.src` 不相撞、绝不覆盖。策略可见可核验，SDK 不解析（07B 口径） |
| `hq_bucket` / `hq_up` / `hq_down` | S4 additive（`stock-local1` 历史直连 bar）：`hq_bucket="server"` 标明服务器侧分桶口径；`hq_up` / `hq_down` 为指数日线的涨/跌家数（股票日线与分钟周期不带键）；未知不带键，SDK 只透传 |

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
| `permission` | 权限三档 `readonly` / `trade` / `admin`（`admin ⊇ trade ⊇ readonly`） | 凭证行；命令分类见 `docs/交易契约.md` §5 |
| `session` | 事件续传与 seq 基线的键 | subscribe 声明（建议 `<token-id>/<实例>`） |

- `hello` 不声明身份：参数仅可选 `{manifest?}`（`md_source` 已退役，未知键 fail-closed malformed）；应答仅 `{connected_ms}`。
- 订单/调用 `source = strategy:<token-id>`（`default` 行即 `strategy:default`）；
  旧形态 `strategy:<id>@<hash8>` 自 W-10 起拒收（须先离线迁移），新写入永不生成。
  W-9 起 `place_order` 请求拒绝任意 `source` 字段（含 `null`/空串/等于本人/冒名/非字符串）
  一律 `malformed`，在票据门、幂等、风控、柜台之前拒收，零副作用；无改绑、无
  `strategy.source_self_report` 审计与应答告警字段。
- 保留行：`admin` = 锁定哨兵（不可用作凭证、不可查看 secret、不可管理/删除）；
  `default` = 受保护行（不可删，可改名/权限/密钥）。
- 正本：`docs/凭证身份与订阅修改方案.md`（§1 身份模型、§2 鉴权、§3 Token 命令）。

### 错误码表（model ErrorCode，serde token）

| token | 语义 | REST 状态码 |
|---|---|---|
| `unreachable` | 下游不可达（fail-closed）；place_order 回执通道关闭 = 分歧窗口 | 200（信封内） |
| `timeout` | 超时（fail-closed）；place_order 回执超时 = 分歧窗口 | 200 |
| `malformed` | 畸形请求 / canonical 校验拒 / 幂等键撞键 / 期货类账户缺 `offset`（`details.expected_fields=["offset"]`）；**WS 上收到非会话命令**（message 前缀 `[ws_command_removed]`，v2.0） | 200 |
| `risk_rejected` | 风控引擎拒（message 恒 `[gate] reason`） | 200 |
| `write_mode` | 写模式闸（read_only/dry_run 户写拒绝） | 200 |
| `whitelist` | 产品白名单闸 | 200 |
| `meta_missing` | 元数据缺失 | 200 |
| `empty` | 三类空①：有该能力但上游无数据（区间无 tick/bar（含 `get_bars` 零历史行）、快照全缺席、栏目不存在/空、码表外符号、未知订单/幂等键）——`details` 必含 `channel`/`op`/关键参数（`symbol`/`symbols`/`get_bars` 另含 `period`/`begin_date`/`end_date`/`limit`/`order_id`/`client_order_id` 等）/ `reason`（`no_data`｜`not_in_universe`；快照另带 `missing_symbols`）。账户域合法零行列表（三类空③，如当日无委托/无成交/无持仓/零记录）不报 `empty`，保留 `ok=true` 空数组 + `note`（或 `meta.note`）显式注记 | 200（信封内） |
| `confirmation_required` | L2 确认门 | 200 |
| `rate_limited` | 限流（鉴权 → 权限档 → 登录门 → 通用限流 → `md:api` scope → 日配额先于滑窗 QPS，均在本软件内判定）：`limit_type` ∈ `qps`/`daily`/`quota_ledger`，`details` 必带 `scope:"market_data"`、`policy_version`、`limit_type`、`op`、`kind`、`channel?`、`retry_after_ms`、`retry_after`（秒）及 `limit`（qps）或 `day`/`day_limit`/`used`（daily；`quota_ledger` 不带 `used` 而带 `reason:"quota_ledger_unavailable"`，仍必带 `scope`）；并发刷新忙仅 `instruments_pq_refresh` 回 `{reason:"refresh_inflight",op}`（无 scope/limit_type/retry）。日配额按数据目录内平台账户 × 北京自然日计数，账本落盘重启不清零、同账户多票共享、跨数据目录独立（区别于通用防刷 QPS/日配额） | 200 |
| `account_invalid` | 路由目标账户不存在 | 200 |
| `trading_session_offline` | 交易会话未连接（账户网关非 `connected`，下单前置快速失败：不占幂等键/不扣风控预留/无 `order.gateway_reject` 审计） | 200 |
| `unauthorized` | 缺 Token / Token 无效或已撤销 | **401** |
| `forbidden` | 已认证但权限不足（readonly 触写） | **403** |
| `unsupported` | 三类空②：目标行情通道未挂所请求能力（股票查询 `get_security_list`/`get_f10`/`get_finance`/`get_xdxr`/`get_bars`，明细 `get_detail` 的非 tick kind / 无能力通道 / 不支持的周期，快照 `get_snapshots`/`/api/v1/quote`/`/api/v1/latest_tick` 的 `get_snapshots`，订阅 `md_subscribe` 的 `subscribe_tick`，均按通道 ops 清单）；或交易账户通道不支持所请求的 `order_type`（`place_order` 前置拒 → `details` 带 `order_type`/`supported_order_types`，如 t2sdk 仅 gfd）；服务端 message 为纯业务文案（不手写 `[unsupported]`/`[unavailable]` 前缀，SDK `CommandError` 的 `str(e)` 统一只带一个 `[{code}] ` 词头；`[need_login]`/`[scope_denied]` 闸门 token 保留），suggestion 指向 `get_channel_caps` 或列支持操作；行情面 details 恒带短三段 `channel`/真实命令名 `op`/请求关键参数回显/`supported_ops`/`unsupported_ops`/`doc_ref`（`get_bars` 回显 `symbol`/`period`/`begin_date`/`end_date`/`limit`，`get_detail` 回显 `symbol`/`kind` 并带 `supported_kinds`，资料/宇宙查询回显 `symbol` 或筛选键，快照/订阅回显 `symbols`/`symbol`） | 200 |
| `inconsistent` | 双侧一致性协议拒绝：`place_order` 无票/失效/过期/epoch 变/水位缺口，或 `sync_confirm` 水位不连续；`details` 带 `account`/`op`/`reason`/`client_order_id`/`query_cmd`（confirm 侧带 `session`），`suggestion` 指重同步；另 `auth_logout` 三败亦回本码（固定文案 + suggestion，**无 `data`/`details`**，见上节） | 200 |
| `subscription_limit` | 订阅品种数超上限（容量上限非时间限流，须先退订释放名额后重试，不可按 `retry_after` 自动重试）；`details` 精确 `{scope,policy_version,limit_type:"subscription",limit,used_symbols,requested_new_symbols,channel?,op?}`，**不带** `retry_after_ms`/`retry_after`/`kind` | 200 |
| `unknown` | 上游新增码兜底 | 200 |

#### 错误 `details` 逐键表（MD-W2 / R10 实测固化；additive，无则不带 `details` 键）

> 由 `fixtures/contract/strategy-api-cases.json` 的 `rsp_error_details_samples`（14 条）与
> `strategy_api_contract_cases` 的 `expect_details_keys_exact` 精确键断言固化；`?` = 可选键。

| 码位 / 场景 | details 键（精确） | 要点 |
|---|---|---|
| `unauthorized`（缺/坏凭证） | 无（缺省） | message「Token 无效或已撤销」，不含 `[need_login]` |
| `unauthorized`（锁定态登录门） | `reason:"need_login"`、`scope?:"market_data"` | message `[need_login] 请先登录 PowerQuant`；行情命令带 `scope` |
| `forbidden`（`md:api` scope 拒绝） | `reason:"scope_denied"`、`scope:"md:api"`、`channel?`、`op` | message `[scope_denied]` 起头 |
| `forbidden`（permit_required） | `reason`、`scope` | — |
| `forbidden`（permit_mismatch） | `reason`、`scope`、`op`、`channel`、`kind` | — |
| `unreachable`（策略不可用） | `scope`、`reason:"policy_unavailable"`、`op`、`channel?` | 查询口 `get_md_permission_policy` 不带 `channel`；带渠道操作带 `channel` |
| `policy_changed` / `reservation_expired` | `reason`、`scope`、`op`、`channel?` | 须重新取策略/预留 |
| `second_writer` | `reason`、`scope` | 仅两键 |
| `rate_limited`（`limit_type:"qps"`） | `scope`、`policy_version`、`limit_type`、`limit`、`op`、`kind`、`channel?`、`retry_after_ms`、`retry_after` | 无 `used`/`reason`/`day` |
| `rate_limited`（`limit_type:"daily"`） | `scope`、`policy_version`、`limit_type`、`day`、`day_limit`、`used`、`op`、`kind`、`channel?`、`retry_after_ms`、`retry_after` | 无 `limit`/`reason` |
| `rate_limited`（`limit_type:"quota_ledger"`） | `scope`、`policy_version`、`limit_type`、`reason:"quota_ledger_unavailable"`、`day`、`day_limit`、`op`、`kind`、`channel?`、`retry_after_ms`、`retry_after` | 必带 `scope`，无 `used` |
| `rate_limited`（并发刷新忙） | `reason:"refresh_inflight"`、`op` | 仅两键；仅 `instruments_pq_refresh`（强制 pq 刷新），无 `scope`/`limit_type`/`retry_after*` |
| `subscription_limit` | `scope`、`policy_version`、`limit_type:"subscription"`、`limit`、`used_symbols`、`requested_new_symbols`、`channel?`、`op?` | 无 `kind`/`retry_after_ms`/`retry_after` |
| `empty` | `channel`（或 `account`）、`op`、关键参数、`reason`（`no_data`/`not_in_universe`），快照另带 `missing_symbols` | 三类空① |
| `unsupported` | `channel`、`op`、请求参数回显、`supported_ops`、`unsupported_ops`、`doc_ref` | 三类空② |
| `inconsistent` | 下单侧 `account`、`op`、`reason`、`client_order_id`、`query_cmd`；confirm 侧 `session`、`reason`；`auth_logout` 三败无 `details` | — |

### Token 与鉴权

- 身份 = token `id`（创建后不可改；`name` 仅展示可改）；权限三档
  `readonly` / `trade` / `admin`（`admin ⊇ trade ⊇ readonly`，新建缺省 `readonly`）。
- 命令：`token_create{id,name?,permission?,token?,accounts?}`、`get_tokens{}`、
  `token_update{id,name?,permission?,token?,accounts?}`、`token_secret_get{id}`；
  `accounts?: string[]` 绑定授权交易账户，省略不动、空集清除，禁止默认全开
  （**唯一明文出声面**，admin 级）、`token_revoke{id}`、`token_delete{id}`（物理删除不留墓碑）；`get_token_plain` 已退役。
- 保留行：`admin` = 锁定哨兵（不可用作凭证、不可查看 secret、不可管理/删除）；
  `default` = 受保护行（不可删，可改名/权限/密钥）。`token_revoke` = 撤销并留墓碑
  （墓碑期间 id 不复用）；`token_delete` = 物理删除（不留墓碑；仅从未进入下单流程的 id
  可复用，已用于下单的 id 由根级 `used_ids` 持久占用、撤销/删除后均不可复用，重建按
  重复 id 拒绝）。存量 `tokens.json` 缺失/损坏 `used_ids` 时 fail-closed 拒载。
- 存储：`<数据目录>/tokens.json`（sha256 哈希；零明文）+ DPAPI 备份
  `token_plain.json`（仅 `token_secret_get` 解封出声）。
- 通道：REST `Authorization: Bearer <token>`；WS 握手子协议
  `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（服务端升级前
  验签，报价须含 `pq.v1` 才选定）。`?token=` 全部通道已删除。
- 鉴权恒开：无旁路开关，`127.0.0.1` 不例外；免鉴权仅 `/health` 与 SPA 静态。
  本机会话（LocalSession）为唯一第一方 admin 豁免面（不入 token 表）。
- 多凭证：追加式创建、按 id 独立撤销、互不踢线；权限不足拒 `forbidden`。
- 审计：每次调用带凭证身份进审计；明文恒不落日志/审计/应答（`token_secret_get` 除外）。

### 远程边界（M3-03R）

默认仅 `127.0.0.1`。非 loopback 绑定须显式关闭 `api.loopback_only`
（默认开=仅 loopback；关闭后允许局域网/远程/公网明文直连，鉴权恒开为
唯一门槛；公网明文下凭证在链路上明文传输，风险见开发计划 R16）。
绑定审计 `api.bind`。
