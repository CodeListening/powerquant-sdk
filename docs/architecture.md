# 架构（Architecture）

> 本文是公开仓的架构正本：六张架构图（源文件在 [`images/`](images/)）+ 生命周期 / 幂等 / 断线恢复三章文字。
> 行为语义以契约为准：机器正本 [`docs/strategy-api/`](strategy-api/README.md)，人类可读稿 [`docs/contract.md`](contract.md)。
> 图源为 Mermaid（`docs/images/*.mmd`）；GitHub 网页可直接渲染下方代码块，Gitee 暂不渲染 Mermaid（导出 SVG 后替换，见各图注明）。

## 1. 系统全景与开闭源边界（图 1）

```mermaid
%% 源文件：images/01-system-overview.mmd
flowchart LR
  subgraph PC["你的机器"]
    S["你的策略进程<br/>powerquant SDK（开源 · 本仓）"]
    D["PowerQuant 桌面端<br/>（闭源 · 免费下载）"]
  end
  B["期货公司柜台（CTP）"]
  M["行情源"]
  S -- "REST + WebSocket<br/>127.0.0.1:9600" --> D
  D <--> B
  D <--> M
  classDef oss fill:#e6f4ea,stroke:#2da44e,color:#1a7f37,stroke-width:2px;
  classDef closed fill:#f6f8fa,stroke:#8c959f,color:#57606a;
  class S oss;
  class D,B,M closed;
```

- 策略进程与桌面端跑在同一台机器，走本机回环地址 `127.0.0.1:9600` 接入（鉴权恒开）。
- 桌面端负责连接期货公司柜台与行情源；SDK 只跟桌面端说话，不直接接触柜台与行情源。
- **边界口径：SDK 是桌面端的接入方。** 本仓只说「怎么接」，不说「服务端怎么实现」——桌面端与行情服务端不开源。

### 通道分工（一句话）

> **「发起的走 REST，服务器推的走 WS。」**

| 面 | 承载 | 机器正本 |
|---|---|---|
| REST | 18 条 GET 路由（17 Read + `/api/v1/tokens` Admin，含 `/api/v1/discover`）+ `POST /api/v1/cmd` 全部命令（信封 `{v:1, req_id, cmd, params}` → 同一应答信封） | [`openapi.yaml`](strategy-api/openapi.yaml) |
| WS | 上行只许 `hello` / `subscribe` / `unsubscribe` / `ping` 四命令；下行 = 事件推送 + 这四命令的应答 + 心跳 | [`asyncapi.yaml`](strategy-api/asyncapi.yaml) |

在 WS 连接上发送四命令之外的任何命令（含未知命令名）会收到 `ok=false`、`error.code = malformed`、`error.message` 以 `[ws_command_removed]` 起头的拒绝信封，命令**不被执行**——命令请改走 `POST /api/v1/cmd`。

## 2. SDK 组件图（图 2）

```mermaid
%% 源文件：images/02-sdk-components.mmd
flowchart TB
  subgraph PY["python/（Python ≥ 3.10）"]
    direction TB
    P1["client — 连接 / 订阅 / REST 命令 / 重连监督"]
    P2["strategy — 策略基类与生命周期托管"]
    P3["protocol — 信封与参数构造（单一落点）"]
    P4["idempotency — 幂等键生成器"]
    P5["errors — 错误层次"]
  end
  subgraph TS["ts/（浏览器 / Node ≥ 18）"]
    direction TB
    T1["client — 同构客户端"]
    T2["strategy — 同构策略基类"]
    T3["protocol — 同构协议构造"]
    T4["idempotency — 同构幂等键"]
    T5["errors — 同构错误层次"]
  end
  C["docs/strategy-api/<br/>契约正本（机器可读）<br/>openapi.yaml · asyncapi.yaml · schema/ · README.md"]
  K["docs/contract.md<br/>交易契约（人类可读稿 · 策略面）"]
  D["PowerQuant 桌面端（闭源）"]
  PY -- "测试读 schema/ 校验样例帧（同源受检）" --> C
  TS -- "同一词表与常量（同源受检）" --> C
  C --- K
  PY -- "REST + WS" --> D
  TS -- "REST + WS" --> D
  classDef oss fill:#e6f4ea,stroke:#2da44e,color:#1a7f37;
  classDef closed fill:#f6f8fa,stroke:#8c959f,color:#57606a;
  class PY,TS,C,K oss;
  class D closed;
```

两套 SDK 模块同构：`client`（连接、订阅、REST 命令、重连监督）、`strategy`（生命周期托管）、`protocol`（信封与参数构造的单一落点）、`idempotency`（幂等键生成器）、`errors`（错误层次）。协议常量与词表（信封版本、错误码、周期、topic 资产/类别）两语言一致，都指向同一份契约正本；Python 测试直接读 `docs/strategy-api/schema/` 校验 SDK 构造的样例帧——**契约与 SDK 实现同源受检**。

## 3. 连接生命周期（图 3）

```mermaid
%% 源文件：images/03-connection-lifecycle.mmd
sequenceDiagram
  autonumber
  participant S as 你的策略
  participant SDK as powerquant SDK
  participant D as PowerQuant 桌面端
  S->>SDK: run(ws_url, token)
  SDK->>D: WS 握手（子协议 pq.v1, pq-token.base64url(token)）
  SDK->>D: hello（空参数；不声明身份、无选源字段）
  D-->>SDK: hello 应答（connected_ms）
  SDK->>D: subscribe（topics + 显式 channel + session 续传基线 + filter 可选）
  D-->>SDK: subscribe 应答（gap 判定：无缺口 / replay / full_resync）
  SDK->>D: REST 快照校准（accounts / positions / orders 三路）
  D-->>SDK: 三路全成 → consistent = true
  SDK->>S: on_start()（一致态就绪，允许下单）
  loop 事件泵（直到 stop()）
    D-->>SDK: 事件帧（tick / bar / order / trade / position / account）
    SDK->>S: on_tick / on_bar / on_order / on_trade / on_position / on_account
  end
  S->>SDK: stop()
  SDK->>S: on_stop() → 关闭连接（异常 / Ctrl-C 同样收尾）
```

**启动顺序是「先建流、后快照、成功才一致」**：

1. `run()` 起托管运行：WS 握手（子协议携带凭证，URL 不出现 token）→ `hello`（空参数，**不声明身份**——身份由凭证承载；选源字段 `md_source` 已退役）；
2. `subscribe`：topics + 显式 `channel`（三段 gateway id；含行情 topic 时必填）+ `session`（续传基线）+ 可选 `filter`（订阅过滤）；
3. REST 快照校准：accounts / positions / orders 三路全部成功才置 `consistent = true`；任一路失败保持不一致态，`on_resync` 载荷带 `partial / failed / errors` 出声，启动阶段不会抢跑 `on_start`；
4. 进入事件泵：行情与回报事件经回调投递（回调不会因不一致态暂停；**下单**由守卫拦截）；
5. `stop()` 优雅收尾：异常 / Ctrl-C 同样保证 `on_stop` + 关闭连接，并失败所有在途请求（不悬挂）。

**登录门与权限闸（R10）**：桌面端默认锁平台登录。WS 握手在锁定态以 HTTP 401 JSON 信封拒绝（details `reason:"need_login"`），已建连接在登录失效/撤权时由服务端单次发送关闭码 `1008 need_login`；SDK 对 401/403/1008 抛 `GateDenied`（保留 `reason`）并停止自动重连；Python 已知握手 401/403 优先于探活失败（探活只补信息），握手状态不可读时探活 401/403 归闸、都非闸门才退避重连（TS 浏览器拿不到握手状态，不宣称识别所有握手失败）；手动订阅被拒保留原已确认集合、重连只重发已确认集合；被拒命令（含 `subscription_limit` 订阅上限）不自动重放。`get_md_permission_policy()` 查询行情权限策略与用量（13 键严格 DTO：`policy` 非 `null`、`pending` 可空、`source` 三值；查询本身不设 `md:api` 门，`scope_denied` 由行情命令触发）。

回调清单、参数与错误层次见 Python [`python/README.md`](../python/README.md)（API 参考 `python/docs/api.md`、生命周期 `python/docs/guide.md`）；TypeScript 同构方法见 [`ts/README.md`](../ts/README.md)。

## 4. 幂等下单与分歧窗口（图 4）

```mermaid
%% 源文件：images/04-idempotent-order.mmd
sequenceDiagram
  autonumber
  participant S as 你的策略
  participant SDK as powerquant SDK
  participant D as 桌面端命令核（风控必经）
  participant B as 期货公司柜台
  S->>SDK: place_order(client_order_id=...)
  SDK->>SDK: 一致性守卫（consistent=false 直接拒 InconsistentStateError）
  SDK->>D: POST /api/v1/cmd place_order（幂等键必带，Bearer 鉴权）
  D->>D: 风控全闸（每张订单必经，无旁路）
  alt 风控拒
    D-->>SDK: ok=false，code=risk_rejected，message 以 [gate] 起头
    SDK-->>S: 抛 PlaceOrderError（按 code 分流，不解析文案）
  else 受理
    D->>B: 发单
    B-->>D: 柜台受理
    D-->>SDK: ok=true（order_ref / state=accepted / deduped? / source）
    SDK-->>S: PlaceReceipt（受理 ≠ 成交，终态看 on_order / on_trade）
  else 回执超时 / 通道关闭（分歧窗口）
    SDK->>D: get_order_by_client_id（按幂等键对账，用真实下单账户）
    alt 已受理
      D-->>SDK: 查到原单
      SDK-->>S: reconciled = true（同一笔单，无需补发）
    else 仍未知
      D-->>SDK: 查不到 / 对账超时
      SDK-->>S: 抛 UnknownOutcome（绝不自动补发第二笔）
    end
  end
  Note over S,B: 同键重试恒安全：服务端幂等注册表按（账户 + 键）去重、拒重复提交，deduped=true 出声
```

**三条铁律（契约语义，SDK 已执法）：**

1. **受理 ≠ 成交**：`place_order` 应答 `ok=true` 只表示已受理（过了风控进柜台）；终态以订单/成交事件与查询为准。
2. **幂等键**：`client_order_id` 按（账户 + 键）幂等——断线重放同键只产生一笔柜台单；不同身份撞同键被拒。SDK 自动生成键 `<session>/<日期>/<随机因子>/<序号>`（随机因子跨进程重启防撞键）；重试**恒用同一个键**（`retry_place_order(receipt.context)` 仅接受含原账户/原键/原参数的 `RetryContext`，禁止覆盖改单与换键）。服务端幂等注册表镜像持久化在数据目录（`idem_state.json`），重启后自动恢复；文件损坏/版本未知时 fail-closed（拒绝带幂等键下单并出声，不静默放行）。
3. **分歧窗口**：应答错误码 `timeout` / `unreachable`（或本地请求超时、传输异常）= 成败未知非终态。SDK 自动按幂等键查询对账（用真实下单账户）：确认受理 → `reconciled=True`；仍未知 → 抛 `UnknownOutcome` 由策略决策——**任何情况下都不自动补发第二笔**，禁止换键补发。

风控语义：拒单错误码恒为 `risk_rejected`，message 形如 `[gate名] 原因`（如 `[order_volume] 手数超限`）——按码分流处理，不要解析文案。常见 gate 见 [`troubleshooting.md`](troubleshooting.md#risk_rejected风控拒单)。

## 5. 断线恢复（图 5）

```mermaid
%% 源文件：images/05-reconnect-recovery.mmd
stateDiagram-v2
  direction LR
  [*] --> connecting
  connecting: 连接中（WS 握手 → hello → subscribe）
  consistent: 一致（consistent = true，可下单）
  replaying: 补发中（gap.advice = replay）
  resyncing: 重同步中（gap.advice = full_resync）
  inconsistent: 不一致（consistent = false，守卫拒单）
  disconnected: 断线（退避重连）
  connecting --> consistent: 订阅无缺口 + REST 三路快照全成
  connecting --> inconsistent: 启动校准失败
  consistent --> disconnected: 连接丢失 / 入站静默超 ping_timeout
  disconnected --> replaying: 重连成功且缺口在补发窗口（gap.advice = replay）
  disconnected --> resyncing: 缺口超窗（gap.advice = full_resync）
  replaying --> consistent: replay 帧按原 seq 吞完（gap.replayed 出补发数）
  resyncing --> consistent: REST 三路快照全成 + on_resync 校准完成
  resyncing --> inconsistent: 任一路失败（partial / failed / errors 出声）
  inconsistent --> resyncing: 退避重试
  consistent --> [*]: stop()
```

断线纪律的核心：**不一致态的唯一出路是把状态补齐，而不是绕过守卫。**

- **`gap.advice = "replay"`**（缺口在补发窗口内，固定 4096 帧）：服务端按原 seq 补发 `replay=true` 帧，`gap.replayed` 给出补发数；客户端处于不一致态，**吞完补发帧才恢复交易判断**。
- **`gap.advice = "full_resync"`**（缺口超窗）：以 REST 快照重新校准（SDK 执法三路：accounts / positions / orders；词典口径的人工按键对账另含 quote 行情快照），`on_resync` 回调让策略对齐内部状态（如持仓镜像）；**三路全成才恢复**，任一路失败保持不一致态并在载荷 `partial / failed / errors` 出声——不要把空表当真值。
- 两种 advice 期间 `consistent == false`，`place_order` 被本地守卫直接拒（`InconsistentStateError`）；策略也可以读 `self.consistent` / `on_consistency` 主动感知。
- **未知 session**：重连时服务端不认识 `session` 则按新会话处理（seq 基线从 0 起）——SDK 出声处理，不静默继承旧基线。
- 心跳与判死：服务端心跳帧自动忽略并刷新静默计时；入站帧静默超过 `ping_timeout` 判死重连（缺省 30s，`0` 关闭）。
- 补发/重同步期间再次断线：回到断线态按退避重连（图 5 为清晰省略了这条边，由监督循环统一处理）。

## 6. 开源边界（图 6）

```mermaid
%% 源文件：images/06-open-source-boundary.mmd
flowchart TB
  subgraph OSS["本仓开源（MIT）"]
    A1["python/ — Python SDK"]
    A2["ts/ — TypeScript SDK"]
    A3["docs/strategy-api/ — 契约正本（机器可读）"]
    A4["docs/ — 文档、架构图与契约人类可读稿"]
    A5["python/examples/ + tests/、ts/examples/ + tests/ — 示例与测试"]
  end
  subgraph CLOSED["不开源（闭源产品，免费使用）"]
    B1["PowerQuant 桌面端（本机服务：REST + WebSocket）"]
    B2["行情服务端"]
  end
  OSS -- "策略接入（127.0.0.1:9600）" --> CLOSED
  style OSS fill:#e6f4ea,stroke:#2da44e
  style CLOSED fill:#f6f8fa,stroke:#8c959f
  classDef oss fill:#e6f4ea,stroke:#2da44e,color:#1a7f37;
  classDef closed fill:#f6f8fa,stroke:#8c959f,color:#57606a;
  class A1,A2,A3,A4,A5 oss;
  class B1,B2 closed;
```

| 本仓**有** | 本仓**没有** |
|---|---|
| Python SDK（`python/`） | 桌面端实现（闭源产品，免费下载） |
| TypeScript SDK（`ts/`） | 行情服务端 |
| 策略 API 契约正本（`docs/strategy-api/`：OpenAPI / AsyncAPI / JSON Schema / 词典） | 服务端源码与实现细节 |
| 交易契约人类可读稿（`docs/contract.md`，策略面） | 管理面命令（凭证/风控/设置/行情通道/账户/插件等管理写命令） |
| 文档、架构图、示例、测试 | 内部规划、审查与决定材料 |

## 7. 契约与文档地图

- **契约单源**：机器可读契约只有 [`docs/strategy-api/`](strategy-api/README.md) 一份；`docs/contract.md` 是同版本人类可读稿，不双重定义。改形状必须服务端 + 两套 SDK + 契约文档同波改（三方同步律），版本政策见 [`versioning.md`](versioning.md)。
- **事件词表**：topic 形状、资产/类别/周期词表、通配与过滤规则见 [`topics.md`](topics.md)。
- **历史/快照读面与行情路由**：`get_bars` / `get_snapshots` 按显式三段 `channel` 选实例（旧 `kline`/`latest_bar`/`quote` 与 `source` 参数已删；历史零行回 `empty`）与 bar `extra.src` 核验语义见 [`topics.md`](topics.md) 与 Python 文档《行情订阅策略》。
- **错误与排查**：错误码表与场景处置见 [`troubleshooting.md`](troubleshooting.md)。
