# 交易契约（Strategy API v2.0 · 人类可读稿）

> 状态：**v2.0**（策略 API 公开契约）。
> **机器正本 = `docs/strategy-api/`**（OpenAPI / AsyncAPI / JSON Schema / 词典）；
> 本文是同版本的人类可读稿，**不双重定义**——字段语义与版本政策以
> `docs/strategy-api/README.md` 为准，本文给接入口径与示例。

## 0. v2.0 一句话

> **客户端发起的走 REST，服务器推送的走 WS。** WS 连接只承载会话四命令
> `hello` / `subscribe` / `unsubscribe` / `ping` 与事件流；**其余一切命令（下单、
> 撤单、查询、行情通道、账户、凭证、风控、设置、插件、通知）一律
> `POST http://127.0.0.1:9600/api/v1/cmd`**，信封与 v1 同形
> `{v:1, req_id, cmd, params}`。在 WS 上发送这些命令会收到拒绝信封
> `error.code = malformed`、`error.message` 以 `[ws_command_removed]` 起头，
> 命令不被执行。

## 1. 接入总览

外部策略 / AI / 脚本经两条通道进**同一命令内核**（无旁路，每张订单必经引擎风控）：

| 通道 | 入口 | 承载 | 鉴权取凭 |
|---|---|---|---|
| REST | `http://127.0.0.1:9600/api/v1/*` | 18 条 GET 路由（17 Read + `/api/v1/tokens` Admin，含 `/api/v1/discover`）+ `POST /api/v1/cmd` 全部命令（命令正本） | `Authorization: Bearer <token>`（恒验） |
| WebSocket | `ws://127.0.0.1:9600/ws` | 仅 `hello` / `subscribe` / `unsubscribe` / `ping` + 事件推送 / 断线补发 / 心跳 | 握手子协议 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（服务端升级前验签；`?token=` 已删除） |

- 鉴权恒开（无 `api.auth_required` 开关，`127.0.0.1` 不例外）：无/坏凭证
  **401**（`unauthorized`）、权限不足 **403**（`forbidden`）、其余错误恒
  HTTP 200 看信封 `ok`；免鉴权面仅 `/health` 与 SPA 静态。非 loopback 绑定须
  显式关闭 `api.loopback_only`（默认开=仅 loopback；关闭后允许局域网/远程/公网
  明文直连，鉴权恒开为唯一门槛；远程部署须使用 TLS / 受控代理，避免凭证明文传输）。
- 外部策略 / AI / 脚本使用 API 服务页创建的命名 Token。

## 2. 身份（token id）

```
token_id     凭证行 id         ma-cross          （创建后不可改；admin/default 为保留值）
permission   权限档            trade             （readonly ⊂ trade ⊂ admin）
session      事件续传基线的键   ma-cross/i-01     （subscribe 声明；建议 <token-id>/<实例>）
```

`hello` 不声明身份：参数仅 `{manifest?}`（`md_source` 已退役：未知键 fail-closed
`malformed`；应答仅 `{connected_ms}`；设置键 `market_data.md_source_default` 一并删除）。

接入手序（推荐；① ② 走 WS 连接，③ 起全部走 REST）：

```jsonc
// ① WS：hello（插件会话入口；不声明身份，应答不回显身份字段）
→ {"v":1,"req_id":"r1","cmd":"hello","params":{}}
← {"v":1,"type":"rsp","req_id":"r1","cmd":"hello","ok":true,"data":{"connected_ms":1765500000000}}

// ② WS：订阅（带 session+last_seq 断线续传；filter 可选，pre-seq；词表以代码为准）
//    topics 含行情 topic（tick/bar/市场通配或 *）时 channel 必填（三段 gateway id，无默认路由，
//    缺/空 → malformed）；纯交易/账户 topic（order/trade/position/account）可省略 channel
→ {"v":1,"req_id":"r2","cmd":"subscribe","params":{
     "topics":["fut.tick:rb2705.SHFE","order:*","trade:*","position:*","account:*"],
     "channel":"md:ctp:default",
     "filter":{"account":["acct1"]},"session":"ma-cross/i-01","last_seq":120}}
← {"v":1,"type":"rsp","req_id":"r2","cmd":"subscribe","ok":true,"data":{"topics":[...],"gap":null,"md_expansion":{
     "applied":true,"reason":null,"source":"strategy:ma-cross",
     "requested":["rb2705.SHFE"],"accepted":["rb2705.SHFE"],"rejected":[],
     "expanded_symbols":["rb2705.SHFE"],"added":1,"existing":0,"limit":5000,"note":null},...}}
// md_expansion 语义见 §3 第 11 条（非行情 topic / 通配 pattern 时为 null；只读凭证不扩张并出 note）

// ③ REST：下单（幂等键必带——断线重放安全；sync_ticket 为 sync_init → sync_confirm 所得
//    ticket_id 字符串，W-8 起不收 {ticket_id} 对象；SDK 内部自动签票并以字符串上送）。策略归因 = token id：
//    token 由 admin 在 API 服务页/管理面预建（token_create 为 admin 级，例：{id:"ma-cross", permission:"trade"}）
POST http://127.0.0.1:9600/api/v1/cmd
Authorization: Bearer <token>
→ {"v":1,"req_id":"r3","cmd":"place_order","params":{
     "account":"acct1","inst":"rb2705.SHFE","direction":"buy","offset":"open",
     "order_type":"gfd","price":3200.0,"volume":1,"client_order_id":"ma-cross/20261214/0001",
     "sync_ticket":"sdk-...:0:...（ticket_id 字符串）"}}
← HTTP 200 {"v":1,"type":"rsp","req_id":"r3","cmd":"place_order","ok":true,"data":{
     "accepted":true,"order_ref":"acct1/20261214/000001",
     "client_order_id":"ma-cross/20261214/0001","state":"accepted",
     "source":"strategy:ma-cross"}}
```

在 WS 连接上发 `place_order` 等命令会得到（命令不执行）：

```jsonc
← {"v":1,"type":"rsp","req_id":"r3","cmd":"place_order","ok":false,"error":{
     "code":"malformed","message":"[ws_command_removed] WS 连接面不承载命令 \"place_order\"",
     "suggestion":"命令请走 POST /api/v1/cmd（信封同形 {v:1, req_id, cmd, params}）；WS 只保留 hello / subscribe / unsubscribe / ping"}}
```

## 3. 关键语义（SDK 与调用方都必须遵守）

1. **受理 ≠ 成交**：`place_order` 应答 `ok=true` 只表示已受理；终态以
   `order:<合约>` / `trade:<合约>` 事件与查询为准。
2. **幂等键**：`client_order_id` 按（账户+键）幂等——断线重放同键只产生一笔
   柜台单（应答 `deduped=true` 出声）；不同策略身份撞同键 → 拒（`malformed`
   + 撞键文案）。重试**恒用同一个键**。服务端幂等注册表镜像持久化在数据目录
   （`idem_state.json`），重启后自动恢复；文件损坏/版本未知时 fail-closed
   （拒绝带幂等键下单并出声，不静默放行）。
3. **分歧窗口**：应答错误码 `timeout` / `unreachable` = 成败未知非终态——
   禁止自动补发第二笔；先 `get_order_by_client_id` 对账再决定重试（同键重试
   不会产生第二笔柜台单）。
4. **断线纪律**：`gap.advice="replay"` → 按原 seq 收补发帧（`replay=true`），
   补完再恢复交易判断；`gap.advice="full_resync"` → REST 快照重新校准，
   **状态一致前禁止下单**；未知 session 按新会话出声处理。
5. **可信归因（token id）**：订单/调用 `source = strategy:<token-id>`（`default`
   行即 `strategy:default`），由服务端按握手验签的凭证派生。旧形态
   `strategy:<id>@<hash8>` 自 W-10 起拒收（解析/装载 fail-closed，存量须先离线迁移
   `ops/w10_migrate.py`），新写入永不生成旧形态；已用于下单的 token id 持久占用
   （`tokens.json` 根级 `used_ids`），撤销/删除后均不可复用。
   `hello` 不声明身份（仅可选 `manifest`），不决定订单 `source`。W-9 起
   `place_order` 请求拒绝任意 `source` 字段（含 `null`、空串、等于本人、冒名、
   非字符串），一律 `malformed`（`details` 带 `account`/`op`/`reason`），在票据门、
   幂等、风控、柜台之前拒收，零副作用；无改绑、无 `strategy.source_self_report`
   审计与应答 `source_self_report` 字段，无兼容别名。
6. **持仓模型**：v1 公开两种 `position_model`——柜台查询快照 `"broker"`、成交派生净额模型
   `"netting"`（快照优先，无快照时走派生）；今昨仓拆分非稳定契约。
7. **时间单位**：一律 epoch 毫秒。
8. **组合合约**：`SP/SPC/SPD/IPS` 组合价差可为负或零（只校验有限性，最终
   合法性交柜台裁定）；风控开启组合价格带时，两腿行情须时间对齐且新鲜，
   腿行情不可用即 fail-closed 拒单。
9. **行情路由（显式 channel 三段唯一；hello 选源已退役）**：`hello` 不再接受
   `md_source`（未知键 fail-closed `malformed`；设置键 `market_data.md_source_default`
   已删除）。WS `subscribe` 含行情 topic（`tick`/`bar`/市场通配及全量 `*`）时必须
   显式带 `channel`（三段 gateway id `md:<type>:<label>`，如 `md:ctp:default`），
   无默认路由：缺/空 → `malformed`（`details` 带 `channel`/`op`/`candidates`）；
   纯交易 topic（`order`/`trade`/`position`/`account`）可省略。`channel` 唯一口径为
   三段 ID：裸 label / 两段 / 旧别名（`official`、`ctp-default` 等）一律 `malformed`
   「通道不存在」，不做歧义猜测或隐式兜底。每根经行情通道发出的 bar 在 `extra.src`
   additive 带来源标记（`local` / `seed` / `server`）供策略核验；非行情帧
   （订单/成交/持仓/账户/控制）不受通道过滤约束。W-5 起历史/快照读面统一走显式实例
   `POST /api/v1/cmd` 的 `get_bars` / `get_snapshots`（旧 REST `/api/v1/kline`、
   `/api/v1/latest_bar` 及 SDK `kline()`/`quote()` 已删；`get_bars` 的 `source` 参数
   退役，显式传含 `auto` 回 `malformed`）；历史零行回 `empty`，最新 final bar 取同实例
   `limit=1` 尾行；`meta.source`（`memory|server|mixed`）按来源标注而非存储位置。
   历史回源 `get_bars` 每根 bar 的 `extra` additive 可带 `server_id`（写入该 bar 的
   行情服务实例主键）与 `upstream_src`（上游来源原始值），未知不带键；与 `extra.src`
   互不覆盖——策略可见可核验，SDK 不解析。
10. **订阅过滤（filter，pre-seq）**：`subscribe.filter{account?,asset?,kind?}` 为
    会话级配置（字符串数组）：字段内 OR、字段间 AND；省略字段 = 不约束，空数组 =
    `malformed`，未知键 fail-closed。过滤在 seq 分配前执行（被滤帧不耗 seq、不入
    补发窗）；帧无 account 维度（如 tick）时该维度放行；`kind` 对交易/账户 topic
    取单段 head，`asset` 对交易/账户 topic 不命中（交易类无 asset 维度）。filter 变更必须重订阅
    （新 subscribe 携带新 filter），切换清补发窗并触发 `full_resync`，客户端以
    REST 快照校准。
11. **快照元数据（additive；规格 §3.2 三层，真源 `crates/model/src/trade.rs`）**：全部
    additive 字段 `#[serde(default, skip_serializing_if="Option::is_none")]`——
    **缺席 = 未知，显式 `0` = 已知零**，不构造 `Some(0)` 冒充真零。三层不可混同：
    - ①**模型行** `crates/model` 的 `Account` / `Position`（Hub 事件与存量快照载荷）：
      `Account.stale`（`bool`）**仅模型行有值**，additive `as_of` / `source`
      （`broker` / `computed` / `mixed`）/ `session_epoch`；`Position` 无 `source`、
      行内不加元数据键。`as_of` = 本机接收时刻（`apply_account_at` 注入、`>0` 才写，
      不得以 `refreshed_at` 或 HTTP 生成时间代替）；无接收证据旧行 `as_of=None`
      （不出键）且 `stale=true`。柜台账户快照读数的 `position_model` 为 `"broker"`，
      成交派生读数/行保持 `"netting"`。
    - ②**查询 DTO** `AccountView`（`account` 成交派生帧、`get_accounts` / `/api/v1/funds`
      行）**没有 `stale` 键**（模型行有 ≠ DTO 行有），带 additive `as_of` / `source`
      （`broker` / `computed` / `mixed`）；持仓查询（`get_positions` /
      `GET /api/v1/positions`）`data` 顶层带 `as_of`（相关账户最大值，未知省略）、
      `source`（单一值或 `mixed`）、`stale`（`bool` 恒出：任一相关账户网关状态非
      `connected` 即 `true`；断线不清空快照）。`PositionSnapshot.stale` 事件帧恒
      `false`，查询应答按网关状态现算；`complete` 为内部质量位，不独立出 wire 键。
    - ③**会话元信息** `session_epoch` 仅 `sync_init` 与带 `session` 的 `get_accounts`
      在应答出口注入 `AccountView`（会话时钟递增），模型 `Account` 与 Hub 事件保持缺席、
      REST `/api/v1/funds` 侧保持 `None`。交易应答另有快照头
      `meta{watermark_seq,session_epoch,as_of_ms}`，与行级元信息分开；多账户不给全局-single 结论。
    - `Position` 行级 additive：`sellable_qty`（CTP 方向汇总 `volume−平仓冻结`、paper
      按在挂平仓冻结、T2 `enable_amount` clamp `[0,volume]`；engine 聚合组内全有值才求和、
      派生行恒 `None`）、`cost_price`（仅 T2 股票段 `>0` 有限值填充）、
      `locked_qty` / `lock_reason`（无真实上游来源，全生产方恒 `None` 登记）；
      缺席不出键。完整口径见 `docs/strategy-api/README.md`。
12. **组合盈亏归因（additive）**：`PositionRow` 仅柜台快照 `"broker"` 组合行
    增两字段（均 `Option`，缺省省略键）：`float_profit_computed`（数值）与
    `pnl_source`（字符串 token：`"computed_legs"` / `"unavailable"`）。非组合行与
    `"netting"` 派生行两键均省略。口径：买组合 = 腿1 多/腿2 空、卖组合相反，
    `sign × (标记价差 − 入场价差) × 手数 × 第一腿乘数`；入场基准只取两腿
    `avg_price`（结算成本，0/缺 → `unavailable`，不退 `open_avg_price`），标记价
    只取两腿 `settlement_price`（缺 → `unavailable`，不退 `pre_settlement_price`），
    乘数按第一腿合约元数据取（跨品种两腿乘数皆在且不等 → `unavailable`），
    共享腿按 `comb_position` 容量校验不通过 → `unavailable`；任一环节缺失记
    `unavailable` 且不伪造 0。**`float_profit_computed` 仅作归因展示，
    绝不进入任何账户合计/汇总求和路径**（账户 `position_profit` 仍只取柜台快照
    或单腿派生）。
13. **策略订阅自动扩张行情订阅（additive）**：WS `subscribe` 成功后，
    对词表内具体行情 topic（`{asset}.tick:<symbol>` / `{asset}.bar:<symbol>[:<period>]`，
    含 `combo.tick:` / `combo.bar:` 组合，`symbol` 非 `*` 通配）自动把合约加入
    `md_subscriptions` 并向当前已连接通道下发；非行情 topic（`order/trade/position/account:*`）、
    通配 pattern 与畸形/非 canonical 合约静默跳过扩张段、不报错（订阅本身行为不变）；
    历史行情查询不触发。
    - 归属：自动扩张请求合约行 `source = "strategy:<token-id>"`（外部 token 取握手
      验签 token id，与订单归因同源）；本地会话按连接登记 token 或声明 session，
      缺失时用会话标识。组合自动腿沿用既有 `source = "combo:<组合>"` +
      `derived_from=[组合]`；既有手动/插件/纸面/组合条目 `source` 不被自动扩张改写，
      手动/插件直订可顶替策略自动归属。
    - 权限：`subscribe` 本身仍为 Read；**readonly 凭证不扩张**，应答 `md_expansion`
      为 `{applied:false, reason:"readonly", note:"只读凭证不扩行情订阅，请操作员预订阅", ...}`
      并落审计（不静默）；Trade/Admin 照常扩张。
    - 上限：每策略会话自动扩张集合（请求合约 + 组合两腿）上限 = 设置
      `market_data.subscribe_limit`（缺省 5000；设为 0 时仍回落 5000 兜底，绝不无限）。
      超限按请求合约成组拒绝新增（组合整组拒绝），既有扩张保留；应答 `rejected`
      非空、`note` 点名上限，并落审计。
    - 引用计数与回收：进程内按 WS 连接持有会话引用（同会话重复 subscribe 同合约
      只计一份）；`unsubscribe` 剩余 topic 集、`subscribe` 整体替换或连接断连时回收
      不再声明的自动扩张条目：有其他活跃策略会话仍声明则保留并把 `strategy:` 归属
      重挂存活方，无活跃声明才删除并运行期退订；手动预订阅/插件/纸面条目与其共用
      合约不被误删。
    - 应答段：`subscribe.data.md_expansion` 恒存在（无行情 topic 且无既有扩张时为
      `null`），对象字段 `{applied, reason, source, requested, accepted, rejected,
      expanded_symbols, added, existing, limit, note}`；`added/existing` 为本次
      `accepted` 请求合约中在集合里「新增 / 已有」的个数，`expanded_symbols` 含
      组合自动腿；失败（读写订阅集异常）`applied:false, reason:"error", note:<原因>`
      且不影响 `subscribe` 本身成功。`unsubscribe` 应答形状不变（回收不出现在应答）。
14. **topic 词表（12-23 硬切，无双发无别名）**：市场 topic 保持
    `{asset}.{kind}:{symbol}[:{period}]`（asset 七值词表、kind=`tick|bar`、combo 单空格豁免、
    自动扩张行情订阅语义不变）；交易/账户四类改**单段 head、无 asset 前缀**：
    `order:{symbol}` / `trade:{symbol}` / `position:{account}` / `account:{account}`
    （通配订阅形 `order:*` / `trade:*` / `position:*` / `account:*`，`*` 仍仅订阅面、
    仅最后一段整段）；交易类 rest 段必须恰 1 段（无 period，`order:{symbol}:{period}` 拒收）。
    旧形 `{asset}.order:...` 等一律拒收（错误文案点明交易类须无 asset 前缀）；**已知语义变化：
    `fut.*` 通配不再罩住交易事件**。组合合约单空格豁免同时适用于市场形 `combo.*` 与交易形
    `order`/`trade` 的 canonical 组合符号（`order:SPD AP610&AP611.CZCE` 合法）。

15. **平台登录门（默认锁）与身份/权限闸（MD-W2 / R10）**：桌面端默认要求平台登录；未登录时仅七项白名单命令可达
    （`auth_login` / `auth_logout` / `auth_status` / `auth_platform_login` / `api_version` / `get_md_channels` /
    `get_channel_caps`，精确以桌面 `LOGIN_WHITELIST` 为准，不豁免原权限档），其余命令回 `unauthorized`
    （message `[need_login] 请先登录 PowerQuant`，行情读面另带 `details.scope="market_data"`）。WS 握手在锁定态
    以 HTTP 401 JSON 信封拒绝（details `reason:"need_login"`）；已建连接在登录失效/权限撤销时由服务端单次发送关闭码
    `1008`（reason `need_login`）。`forbidden` / `details.reason="scope_denied"` 属权限/权益闸。SDK 行为：401/403 与
    WS 1008 → `GateDenied` / `GateDeniedError`（`reason` 属性取 `details.reason`，`details`/`suggestion` 原样保留）；
    WS 握手 401/403 被拒（已知拒绝优先）或握手状态不可读时用 `GET /api/v1/status` 探活补信息——探活回 401/403 归类闸门，
    探活失败/超时/非闸门状态不遮蔽已知的握手 401/403；两者都非闸门才按普通断线退避重连（TS 浏览器拿不到握手状态，
    只在探活回 401/403 时归闸，不宣称识别所有握手失败）；
    命中闸门（含 1008）或订阅/命令被拒（`malformed` / `subscription_limit` / `forbidden` / `unauthorized`）后
    停止自动重连、不循环扫码、不自动重放被拒命令。手动 `subscribe` 只提交已确认的意图——请求被拒时保留原
    `topics`/`filter`/`channel` 与连接态，重连只重发上次已确认集合（不重发被拒集合）。`connect()` 空 `topics`
    只建 WS（`hello`）不发空 `subscribe`（双端一致）。桌面端重启不恢复平台登录，须重新授权。
16. **行情权限策略、用量与订阅上限（R10 additive）**：`get_md_permission_policy`（严格空 `params`；成功应答
    13 键：`policy` 为 5 键策略对象（**不得为 `null`**）、`pending` 为同形 5 键对象或 `null`
    （`policy_version`/`qps_per_sec`/`daily_limit`/`subscription_symbol_limit`/`effective_at_ms`）；
    `source` 仅 `server`/`cache`/`default` 三值（`policy` 容忍旧字段 `qps_burst` 与未知扩展，SDK 原样保留）；
    `day` 字符串，其余键为整数或可空状态；三 DTO 缺必填键/错型/`policy=null`/`source` 越界 SDK 抛 `ProtocolError`
    不静默补 0；`get_md_status`/`md_status` 的 `md_permission` 单独 6 键摘要；无可用策略回 `unreachable` +
    `details{scope:"market_data",reason:"policy_unavailable",op:"get_md_permission_policy"}`，不映射
    `UnsupportedFeature`；策略查询本身**不设 `md:api` 门**（旧桌面端不认识命令回 `malformed`「未知命令」原样透传，
    更早桌面端无该门时也不因未授权 `md:api` 拒查）。`md:api` 权限闸由真实行情命令（`md_subscribe`、`get_bars` 等）
    触发：已登录但未授权/撤销回 `forbidden`，`details={reason:"scope_denied",scope:"md:api",channel,op}`
    （`op` 为触发命令名），SDK 抛 `GateDenied`（`reason=="scope_denied"`，`details`/`suggestion` 原样保留）。
    `get_md_status`/`md_status` 的 `md_permission` 为 6 键摘要（`policy_version`/`qps_per_sec`/`day_limit`/`day_used`/
    `subscription_symbol_limit`/`used_symbols`，无策略时六键全 0）。新增错误码 `subscription_limit`：
    订阅符号容量上限（非时间限流，无 `retry_after*`/`kind`），`details` 键 `scope`/`policy_version`/`limit_type`/
    `limit`/`used_symbols`/`requested_new_symbols`/`channel?`/`op?`；SDK 抛 `SubscriptionLimitError`
    （附 `limit_type`/`limit`/`used_symbols`/`requested_new_symbols`/`policy_version` 属性），不自动重放。
    行情用量另有 `rate_limited`（qps/daily，带 `retry_after_ms` 等）独立区分。
17. **历史 `get_bars` 只取 final（R10）**：桌面端默认 `include_forming=false`，不返回未收盘 forming bar；
    SDK 不暴露该参数，只取 final。`meta` 基础键 `source`/`actual_begin_ts`/`actual_end_ts`/`gaps`/`remote`/
    `loading`/`partial`，部分回源可另带 `remote_error`/`note`；零根三态：`meta.loading=true` → `timeout`、
    无数据 → `empty`、上游故障 → `unreachable`（`details.reason="upstream_error"`）。行情服务端（HQ）对
    `get_bars` 的 additive 省略标志（`forming_omitted` / `actual_page_limit` / `truncated`，非游标、桌面不强制解码）
    由桌面透传，SDK 原样保留不做字段解释；旧长通道名输入兼容由服务端处理，输出统一规范短三段。

## 4. 命令词表速览（全部经 REST `POST /api/v1/cmd`）


| 族 | 命令 | 备注 |
|---|---|---|
| 会话（仅 WS） | `hello` / `subscribe` / `unsubscribe` / `ping` | 唯有这四条走 WS 连接（会话与订阅锚在连接上）；`ping` 两面皆可用 |
| 交易 | `place_order` / `cancel_order` / `get_orders` / `get_order` / `get_order_by_client_id` / `get_positions` / `get_trades` / `get_accounts` | 下单撤单必经风控全闸；`cancel_order`/`get_order` 必填 `{account, order_id}` 且校验归属（跨账户撤单 `malformed` 同未知在挂文案、查询 `empty`） |
| A股行情 / 能力发现 | `md_subscribe`（既有，S4 经统一门面 `ensure_md_subscribed` 封装）/ `get_bars` / `get_detail` / `get_instruments` / `get_f10` / `get_finance` / `get_xdxr` / `get_channel_caps` / 发现面由 SDK `discover()` 走 `GET /api/v1/discover`（wire `discover_channels` 命令保留给桌面/UI） | 只读命令（`md_subscribe` 为 Trade）；`channel` 唯一口径为三段 gateway id `md:<type>:<label>`（股票族必填；裸/两段/旧别名 malformed「通道不存在」）；形状详见 SPEC §6.3 / §6.4；`get_detail` 为 QTICK 明细面（先行 `kind="tick"`）；`discover_channels` 应答 additive `accounts[]`/`permissions` 由服务端按 token 档位裁剪 |
| 行情权限与用量（R10） | `get_md_permission_policy` / `get_md_status`（`md_permission` 6 键摘要） | Read；`get_md_permission_policy` 严格空 `params`、13 键应答（`MdPermissionPolicyView`），缺键/错型 `ProtocolError`；无可用策略 `unreachable` + `details.reason="policy_unavailable"`；`subscription_limit` 为订阅符号容量上限（非时间限流，映射 `SubscriptionLimitError`） |

> 管理面命令（凭证、风控、设置、行情通道、账户、插件/通知等）不随 SDK 公开。

### A股行情查询与能力发现（SPEC §6 口径）

统一门面 `PQClient` 新增九方法（含 QTICK `get_detail`、发现面 `discover`；Python / TS 双包同名同签名，见 `python/docs/api.md`），
一律走 `POST /api/v1/cmd`、返回应答 `data` 的 dict / `Json`（SDK 只透传不解析）。
`ensure_md_subscribed` / `get_detail` / `get_instruments` / `get_f10` / `get_finance` / `get_xdxr`
的 `channel` 恒必填，线上 `params.channel` 恒带三段 gateway id `md:<type>:<label>`
（内置 `md:stock-local1:default` / `md:stock-local2:default`）；解析 = 只认显式参数，
缺失/空白本地抛 `ChannelRequiredError`（两端均 `PQError` 子类、非 `CommandError`，
**不发请求**；不再有默认通道配置，客户端不做本地补齐）。裸 label / 两段 / 旧别名由
服务端回 `malformed`「通道不存在」、SDK 以 `CommandError` 透出。
历史 K 线 `get_bars` 与快照 `get_snapshots` 均走显式 `channel`（必填三段 gateway id：缺能力直接报错、不回退选源）；
旧 REST `kline()` / `quote()` 与 `source` 参数已删除（服务端 `get_bars` 显式 `source` 含 `auto` 拒 `malformed`）；
`get_bars` 零历史行回 `empty`（SDK `CommandError(code="empty")`），最新 final bar 取同实例 `limit=1` 尾行；
`get_bars` 只返回 final bar（桌面默认 `include_forming=false`，SDK 不暴露该参数），零根另有
`timeout`（`meta.loading=true`）/ `unreachable`（`details.reason="upstream_error"`）两态；
股票 bar 的 `extra.hq_bucket = "server"` 与 `meta` 的 `loading`/`partial`/`remote_error`/`note` 为 additive 键。
能力发现 `get_channel_caps` 忠实直通（每次直取服务端应答、无客户端缓存/不解释字段）、
无参列举全部、不套默认 channel，显式 `channel=""`/空白本地拒（参数只认 `channel`）；
MD-S1 契约同步：业务查询/连接/订阅 `channel` 入参兼容规范短三段（`md:stock1..4:default`）、旧长三段与内部两段（`type:label`），
`md_channel_update`/`md_channel_remove` 的 `label` 与 WS `subscribe` 的 `channel` 仍仅三段 `md:...`；
`get_md_channels` 行 `gateway_id`/`id`、`get_md_status` `gateways[].id`、`get_channel_caps`/`discover_channels` 行 `id`、
`get_bars` `meta.remote`、资料/详情命令 `details.channel` 与成功回包 `channel`/`gateway` 均为规范短三段；
能力词表单源：`ops` 快照操作统一复数 `get_snapshots`，`commands` 由 `ops` 单一映射派生
（`subscribe_tick→md_subscribe`、`get_instruments→get_security_list`、其余同名，含 qmt `get_detail`），
`details.doc_ref` 锚点为文档真实词条键。
`discover()`（唯一公开发现入口，走 `GET /api/v1/discover`）返回 `count`/`channels`/`accounts`/`permissions`
（Python `DiscoverResult` = dict 子类 + 属性访问；TS `DiscoverResult` 四键必填类型），
三档可见性由服务端按 token 裁剪（readonly 空表 / trade 仅启用账户 / admin 全量），
SDK 不二次过滤；合法空表不抛，缺必填键/错型抛本地 `ProtocolError`（`code="protocol_error"`，非 wire 码）。
W-7 起 SDK 删公开 `request`/`rest_get`/`rest_cmd`、token 六方法与 `get_strategies`/`getStrategies`；账户域查询/撤单/按号查全部显式必填 `account`（`get_account_instruments` 另必填 `channel` 并返回 `instruments` 行数组；`get_accounts`/`get_funds` 返回 `AccountView` 行数组）；公开 `resync` 必填 `account` 返回 `ResyncResult`。
显式 `channel=""`/空白本地拒 `ChannelRequiredError`。其应答
`{channels:[{id, channel, type, connected, domains, commands}]}`（`id` 为三段 gateway id
`md:<type>:<label>`，行内无 `gateway` 键；两通道并存时出两行，
`stock-local2` 行 additive 带 `tick_mode` / `notice`）；切换通道只改 `channel` 参数，
方法表不变。目标通道无该能力回 `unsupported` → SDK 抛 `UnsupportedFeature` / `UnsupportedFeatureError`；服务端不认识命令回
`malformed`「未知命令」→ SDK 原样透传 `CommandError(code="malformed")`（不冒充能力不支持，绝不返回空列表冒充成功）；
`ChannelRequiredError`（未选 channel，两端 `PQError` 子类）与 `UnsupportedFeature` / `UnsupportedFeatureError`（目标通道无能力，`CommandError` 子类）严格区分。
交易面只保留单一 `place_order` / `retry_place_order`（无 `futures_order` / `stock_order` 糖衣，无客户端 `close_position` / `flatten_all`）；其余 `stock_*` 方法组仅登记路线图。

完整参数形状（JSON Schema）：`docs/strategy-api/schema/`；REST 路径：
`docs/strategy-api/openapi.yaml`；WS 通道与消息：`docs/strategy-api/asyncapi.yaml`。

## 6. 错误码

词表（additive-only，与机器正本 `docs/strategy-api/schema/envelope.rsp.json` 同步）：
`unreachable / timeout / malformed / risk_rejected / write_mode / whitelist /
meta_missing / empty / confirmation_required / rate_limited / account_invalid /
trading_session_offline / unauthorized / forbidden / unsupported / inconsistent / subscription_limit`
（上游新增码在旧消费方落 `unknown` 兜底；旧 0.5.0 客户端收到 `subscription_limit` 仍以通用 `CommandError`
失败，不会当成功）。语义与 REST 状态码映射见 `docs/strategy-api/README.md` 错误码表；其中：
- `subscription_limit` = 订阅符号容量上限（REST 200；非时间限流，无 `retry_after*`/`kind`；details 见 §3.16；
  SDK 抛 `SubscriptionLimitError`，不自动重放）；
- `unauthorized` / `forbidden` 另含平台登录门与权限域闸：`unauthorized` message
  `[need_login] 请先登录 PowerQuant`（details `{reason:"need_login"}`，行情读面另带 `scope:"market_data"`；
  WS 握手 401 或已建连接关闭码 `1008 need_login`），`forbidden` details `{reason:"scope_denied"}`（由行情命令
  `md:api` 权限闸触发，策略查询本身不设该门）；
  SDK 均映射 `GateDenied` / `GateDeniedError`（保留 `reason`）并停止自动重连、不自动重放；
- `trading_session_offline` = 交易会话未连接（账户网关非 `connected`；下单前置快速失败，
  不占幂等键/不扣风控预留/无 `order.gateway_reject` 审计；REST 200），SDK 静默/校准中
  也以本码本地拒单；
- `inconsistent` = 双侧一致性协议拒绝（`place_order` 无票/非字符串或对象票/失效/过期/epoch 变/水位缺口，
  或 `sync_confirm` 水位不连续；`details` 带 `account`/`op`/`reason`/`client_order_id`/
  `query_cmd`，confirm 侧带 `session`；`suggestion` 指重同步；REST 200）；
- `unsupported` = 目标通道或当前桌面端不支持该能力（REST 200，服务端 message 为纯文案，
  不手写 `[unsupported]`/`[unavailable]` 前缀；SDK `CommandError` 拼 `[{code}]` 后 `str(e)` 恰含一个词头），
  SDK 抛 `UnsupportedFeature`（Python）/ `UnsupportedFeatureError`（TS）；
  `[need_login]`/`[scope_denied]` 业务闸门 token 保留不动；
- `malformed` 另有 v2.0 专用形：message 以 `[ws_command_removed]` 起头 = 在 WS 连接上
  发送了非会话命令（未执行，改走 REST）。

## 7. 版本与演进

- **v2.0（2026-12-20）**：WS 命令面整体移除、REST-first（无过渡期义务）。信封 `v` 仍为 1——变的是命令的传输归属，信封形状与错误码词表零改动。
- additive 直接进 v1 信封（`v:1` 不变）；破坏性升级（改信封形状）才升 `v:2` 并
  保留过渡期。
- 改形状必须同波改：服务端 + SDK + `docs/strategy-api/` + 本文 + 契约测试（三方同步律）。
- 契约测试双侧覆盖：会话命令经 WS 连接路径、其余命令经 REST 命令核；
  WS 白名单由服务端与 SDK 测试共同执法。
