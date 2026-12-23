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
| REST | `http://127.0.0.1:9600/api/v1/*` | 17 条 GET 快照查询 + `POST /api/v1/cmd` 全部命令（命令正本） | `Authorization: Bearer <token>`（恒验） |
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

`hello` 不声明身份：参数仅 `{md_source?, manifest?}`。

接入手序（推荐；① ② 走 WS 连接，③ 起全部走 REST）：

```jsonc
// ① WS：hello（行情选源/插件会话；不声明身份，应答不回显身份字段）
→ {"v":1,"req_id":"r1","cmd":"hello","params":{"md_source":"auto"}}
← {"v":1,"type":"rsp","req_id":"r1","cmd":"hello","ok":true,"data":{"md_source":"auto","connected_ms":1765500000000,...}}

// ② WS：订阅（带 session+last_seq 断线续传；filter 可选，pre-seq；词表以代码为准）
→ {"v":1,"req_id":"r2","cmd":"subscribe","params":{
     "topics":["fut.tick:rb2705.SHFE","order:*","trade:*","position:*","account:*"],
     "filter":{"account":["acct1"]},"session":"ma-cross/i-01","last_seq":120}}
← {"v":1,"type":"rsp","req_id":"r2","cmd":"subscribe","ok":true,"data":{"topics":[...],"gap":null,"md_expansion":{
     "applied":true,"reason":null,"source":"strategy:ma-cross",
     "requested":["rb2705.SHFE"],"accepted":["rb2705.SHFE"],"rejected":[],
     "expanded_symbols":["rb2705.SHFE"],"added":1,"existing":0,"limit":5000,"note":null},...}}
// md_expansion 语义见 §3 第 11 条（非行情 topic / 通配 pattern 时为 null；只读凭证不扩张并出 note）

// ③ REST：下单（幂等键必带——断线重放安全）。策略归因 = token id：
//    token 由 admin 在 API 服务页/管理面预建（token_create 为 admin 级，例：{id:"ma-cross", permission:"trade"}）
POST http://127.0.0.1:9600/api/v1/cmd
Authorization: Bearer <token>
→ {"v":1,"req_id":"r3","cmd":"place_order","params":{
     "account":"acct1","inst":"rb2705.SHFE","direction":"buy","offset":"open",
     "order_type":"gfd","price":3200.0,"volume":1,"client_order_id":"ma-cross/20261214/0001"}}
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
   `strategy:<id>@<hash8>` 只读兼容（解析取 `@` 前段），新写入永不生成旧形态。
   `hello` 不声明身份（仅 `md_source` / `manifest`），不决定订单 `source`。显式传
   `source` 一期兼容（改绑 + 审计 + 应答 `source_self_report` 告警），后续版本拒收。
6. **持仓模型**：v1 公开两种 `position_model`——柜台查询快照 `"broker"`、成交派生净额模型
   `"netting"`（快照优先，无快照时走派生）；今昨仓拆分非稳定契约。
7. **时间单位**：一律 epoch 毫秒。
8. **组合合约**：`SP/SPC/SPD/IPS` 组合价差可为负或零（只校验有限性，最终
   合法性交柜台裁定）；风控开启组合价格带时，两腿行情须时间对齐且新鲜，
   腿行情不可用即 fail-closed 拒单。
9. **行情选源（additive）**：`hello` params 可带 `md_source`（`auto` / `local` / `official`；
   缺省或空串 = 未声明），优先级 = 显式 `subscribe{channel}` > `hello.md_source`
   （`auto`/`local`/`official` 都算显式）> 设置默认（`market_data.md_source_default`，
   缺省 `auto`）> 合并流 `auto`；显式 `md_source:"auto"` 压过设置默认。`local` =
   只收本地行情通道 tick 与本地聚合根/forming；`official` = 只收远程行情通道 tick
   与服务器根/服务器 forming 帧；`seed`（种子合并根）只进 `auto` 合并流；
   合并流 forming 候选非本地级时，本地 forming 候选另行定向补投给 `local` 会话。
   每根经行情通道发出的 bar 在 `extra.src` additive 带来源标记（`local` / `seed` /
   `server`）供策略核验；非行情帧（订单/成交/持仓/账户/控制）不受选源约束。历史
   查询 additive `source`（REST `/api/v1/kline`、`/api/v1/latest_bar` 查询参数）：
   `auto` 缺省本地优先回源链 / `official` 只查服务器（不读本地窗，行情服务未连接
   = 缺口如实 + 提示）/ `local` 只读本地窗、叠加根与本地盘（不触发回源）；
   `meta.source`（`memory|server|mixed`）语义不变，按来源标注而非存储位置；
   `auto` / `local` 不主动向服务器校验已覆盖的桶，要最新值用 `official`。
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
11. **快照元数据（additive）**：`AccountView`（`account` 成交派生帧、
    `get_accounts` / `/api/v1/funds` 行）与 `PositionSnapshot`（`position` 帧）带
    `as_of`（本机收到柜台快照的 epoch 毫秒；未知不出键）与 `source`
    （`broker` 柜台快照 / `computed` 成交派生；模拟盘同走 `broker`）；
    `AccountView` 不带 `stale`，`PositionRow` 行内不加任何元数据键。柜台账户快照
    读数的 `position_model` 为 `"broker"`，成交派生读数/行保持 `"netting"`。
    持仓查询（`get_positions` / `GET /api/v1/positions`）`data` 顶层加
    `as_of`（相关账户最大值，未知省略）、`source`（单一值或 `mixed`）、
    `stale`（`bool` 恒出：任一相关账户网关状态非 `connected` 即 `true`；断线不清空
    快照）。`PositionSnapshot.stale` 事件帧恒 `false`，查询应答按网关状态现算；
    `complete` 为内部质量位，不作为独立 wire 键输出。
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

## 4. 命令词表速览（全部经 REST `POST /api/v1/cmd`）


| 族 | 命令 | 备注 |
|---|---|---|
| 会话（仅 WS） | `hello` / `subscribe` / `unsubscribe` / `ping` | 唯有这四条走 WS 连接（会话与订阅锚在连接上）；`ping` 两面皆可用 |
| 策略查询 | `get_strategies` | 连接快照 `{token_id,name,session,connected_ms,md_source?}`（数据源=握手验签连接注册表） |
| 交易 | `place_order` / `cancel_order` / `get_orders` / `get_order` / `get_order_by_client_id` / `get_positions` / `get_trades` / `get_accounts` | 下单撤单必经风控全闸 |

> 管理面命令（凭证、风控、设置、行情通道、账户、插件/通知等）不随 SDK 公开。

完整参数形状（JSON Schema）：`docs/strategy-api/schema/`；REST 路径：
`docs/strategy-api/openapi.yaml`；WS 通道与消息：`docs/strategy-api/asyncapi.yaml`。

## 6. 错误码

词表（additive-only）：`unreachable / timeout / malformed / risk_rejected /
write_mode / whitelist / meta_missing / empty / confirmation_required /
rate_limited / account_invalid / unauthorized / forbidden`（上游新增码在旧
消费方落 `unknown` 兜底）。语义与 REST 状态码映射见
`docs/strategy-api/README.md` 错误码表。`malformed` 另有一个 v2.0 专用形：
message 以 `[ws_command_removed]` 起头 = 在 WS 连接上发送了非会话命令（未执行，
改走 REST）。

## 7. 版本与演进

- **v2.0（2026-12-20）**：WS 命令面整体移除、REST-first（无过渡期义务）。信封 `v` 仍为 1——变的是命令的传输归属，信封形状与错误码词表零改动。
- additive 直接进 v1 信封（`v:1` 不变）；破坏性升级（改信封形状）才升 `v:2` 并
  保留过渡期。
- 改形状必须同波改：服务端 + SDK + `docs/strategy-api/` + 本文 + 契约测试（三方同步律）。
- 契约测试双侧覆盖：会话命令经 WS 连接路径、其余命令经 REST 命令核；
  WS 白名单由服务端与 SDK 测试共同执法。
