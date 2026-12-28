# 事件 Topic 词表（Topics）

> 策略经 WS 事件流收到六类事件。本文给 topic 形状、词表、通配与过滤规则；
> 机器正本见 [`strategy-api/asyncapi.yaml`](strategy-api/asyncapi.yaml)（词表段）与
> [`strategy-api/README.md`](strategy-api/README.md)（词典）。语义以契约为准。

## 1. Topic 形状

```
{asset}.{kind}:{symbol}[:{period}]   （市场：tick / bar）
{kind}:{symbol|account}               （交易/账户：order / trade / position / account，无 asset 前缀）
```

- 市场 topic 有 `asset` 资产段与 `kind` 类别段；交易/账户 topic 为**单段 head、无 asset 前缀**，rest 恰 1 段（无 period）。
- 旧形带 asset 前缀（`{asset}.order:...` 等）一律拒收；**`fut.*` 通配不再罩住交易事件**。
- **通配只允许「整段」出现**：末段整段（`fut.tick:*` / `fut.bar:au2612.SHFE:*` / `order:*`）、head 整段形（市场 `fut.*` 收整个资产族）与全收 `*`（对已发现的主题计引用、不发现新主题）均合法；**段内部分通配（如 `au2612*`）与中间段通配（如 `fut.*:x`）一律拒收**。

## 2. kind 词表（6 类）

| kind | topic 例 | payload 概要 |
|---|---|---|
| `tick` | `fut.tick:rb2705.SHFE` | 行情 tick（`symbol/ts/last/volume/amount/open_interest/五档/pre_settle/open/high/low`…）；`ts` 为数据源时刻 |
| `bar` | `fut.bar:au2612.SHFE:M1` | K 线（final bar；forming 桶是否透出与订阅方式有关，见下「Bar 与周期」）；`extra` 带完整性标记与来源 |
| `order` | `order:rb2705.SHFE` | 订单行全量快照（`status/source/client_order_id/...`，`client_order_id` 回显）；`source` 服务端归因 |
| `trade` | `trade:rb2705.SHFE` | 成交回报 |
| `position` | `position:<account>` | 持仓更新（**净额模型**；今昨仓拆分非稳定契约） |
| `account` | `account:<account>` | 账户资金更新（静态权益 + 派生盈亏/占用/可用） |

## 3. asset 词表（7 类）

`fut`（期货）/ `stock`（股票）/ `idx`（指数）/ `fund`（基金）/ `opt`（期权）/ `cont`（连续合约）/ `combo`（组合合约）

注意：**交易/账户四类事件为单段 head、无 asset 前缀**（`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`），与资产类别无关；asset 词表仅用于市场 `fut.tick/fut.bar` 等 topic。

## 4. 订阅通配示例

| 你想要 | 订阅 |
|---|---|
| 某合约 tick | `fut.tick:rb2705.SHFE` |
| 全部合约 tick | `fut.tick:*` |
| 某合约 M1 K 线 | `fut.bar:rb2705.SHFE:M1` |
| A股行情 tick（股票/指数/基金，topic 与通道无关） | `stock.tick:600519.SH` / `idx.tick:000001.SH` / `fund.tick:510300.SH` |
| 某合约订单/成交 | `order:rb2705.SHFE` + `trade:rb2705.SHFE` |
| 组合合约订单/成交 | `order:SPD AP610&AP611.CZCE` + `trade:SPD AP610&AP611.CZCE`（组合符号含单个 ASCII 空格） |
| 全部订单/成交/持仓/资金 | `order:*` / `trade:*` / `position:*` / `account:*` |
| 典型交易策略全家桶 | `fut.tick:<合约>` + `order:*` + `trade:*` + `position:*` + `account:*`（含行情 topic 须显式带 `channel`，见下） |

缺省 `Strategy.topics` = `order:*` / `trade:*` / `position:*` / `account:*`，已覆盖组合；若按具体合约订阅，组合合约须用组合符号（含单个 ASCII 空格），不要用任一腿代替。

**subscribe 的 channel 条件必填（真源 `schema/subscribe.params.json`）**：`topics` 含行情 topic（`tick` / `bar` / 市场通配或全量 `*`）时 `channel` 必填（三段 gateway id `md:<type>:<label>`，如 `md:ctp:default` / `md:stock-local1:default`），**无默认路由**，缺/空 → `malformed`（`details` 带 `channel`/`op`/`candidates`）整单拒收；裸 label / 两段 / 旧别名（`official`、`ctp-default` 等）一律 `malformed`「通道不存在」，无隐式兜底。纯交易/账户 topic（`order` / `trade` / `position` / `account`）可省略 `channel`。SDK 的 `subscribe(topics, channel=...)` / `Strategy.channel` 对含行情 topic 的订阅只认显式 `channel`，缺失/空白本地拒 `ChannelRequiredError`、不发帧（无默认通道配置）。

A股行情走「发起的走 REST，服务器推的走 WS」：显式选源用 `ensure_md_subscribed(symbols, channel=...)`（`POST /api/v1/cmd` 的 `md_subscribe`；`channel` 恒必填三段 gateway id，缺失本地抛 `ChannelRequiredError`），事件仍经 WS `subscribe(topics, channel=...)` 收 `stock/idx/fund.tick:<symbol>`（`channel` 同上条件必填；本仓 `TOPIC_ASSETS` 已含 `stock` / `idx` / `fund`，topic 词表零改动）。

## 5. Bar 与周期词表（14 档）

周期词表（canonical，SDK 常量 `PERIODS`）：

```
M1  M2  M3  M4  M5  M10  M15  M30  M45  H1  H2  H3  H4  D1
```

- 远程只提供 M1 级 bar；**订阅更高周期由框架在本地合成**（按墙钟切桶、桶内聚合，D1 按交易日规则对齐）。合成规则、forming/final 两态、完整性标记（`extra.complete` / `first_tick_ts` 等）、会话间断的短桶行为（§3.5）与断线重连（§5），详见 Python 文档 [`python/docs/02-Bar合成与订阅规则.md`](../python/docs/02-Bar合成与订阅规则.md)。
- 历史/快照查询走显式实例：`client.get_bars(symbol, period="D1", channel="md:pq:default", limit=..., begin_date=..., end_date=...)`（`POST /api/v1/cmd` `get_bars`；`channel` 必填三段 gateway id；`limit` 省略 = 不截断，`begin_date`/`end_date` 为 epoch 毫秒半开区间 `[begin, end)`；零历史行回 `empty`）与 `client.get_snapshots(symbols, channel=...)`；旧 `GET /api/v1/kline`、`GET /api/v1/latest_bar` 及 SDK `kline()`/`quote()` 已删除，最新 final bar 取同实例 `limit=1` 尾行。

### bar `extra` 键（策略可见；SDK 只透传不解析）

| 键 | 含义 |
|---|---|
| `src` | 来源类：`local`（本地聚合/合成）/ `seed`（种子合并根）/ `server`（服务器根/服务器 forming） |
| `tick_cnt` / `complete` / `first_tick_ts` / `last_tick_ts` | 完整性元数据（final / forming / 种子帧） |
| `forming` / `as_of_ts` / `last_cum_volume` / `last_cum_amount` | forming 标记、快照时刻、跨源去重累计量锚点 |
| `server_id` / `upstream_src` | additive：历史回源 bar 可带（写入实例主键与上游来源原始值）；未知不带键；与 `extra.src` 互不覆盖。SDK 不解析，仅供核验 |

## 6. 订阅过滤（filter）

`subscribe` 的 `filter` 参数（SDK 也可在 `Strategy.filter` 类属性声明）：

```json
{"account": ["你的账户名"], "kind": ["order", "trade"]}
```

- 三个可选键 `account / asset / kind`，均为字符串数组：**字段内 OR、字段间 AND**；省略字段 = 不约束。
  交易/账户 topic 无 asset 维度（`filter.asset` 对其不命中），`filter.kind` 取单段 head。
- **pre-seq 语义**：过滤在 seq 分配前执行——被滤帧不耗 seq、不进补发窗口。
- 帧无 `account` 维度（如 tick）时该维度放行。
- 空数组、未知键、asset/kind 词表外的值：SDK 本地直接拒（fail-closed，不发请求）。
- **切换 filter 必须重订阅**（新 subscribe 携带新 filter）：切换会清补发窗口并触发 `full_resync`，客户端以 REST 快照重新校准。

## 7. 行情路由与历史/快照读面

- `hello.md_source` 选源偏好已退役（`hello` 参数仅可选 `manifest`，`md_source` 未知键 fail-closed `malformed`；设置键 `market_data.md_source_default` 删除）。行情路由唯一口径 = 显式三段 `channel`（如 `md:ctp:default`），按通道订阅后收到该通道实时的 tick / bar；`extra.src` 仍如实标注来源类（`local` / `seed` / `server`）。
- 历史查询 `get_bars` 与快照 `get_snapshots` 均按显式 `channel` 选实例；旧 `kline`/`latest_bar` 的 `source` 三档语义与 `get_bars` 的 `source` 参数均已退役（显式传拒 `malformed`）；`meta.source`（`memory|server|mixed`）仍标注来源，说明见 [`strategy-api/openapi.yaml`](strategy-api/openapi.yaml) 与 Python 文档《行情订阅策略》§7。

## 8. 时间单位与事件时序

- **时间一律 epoch 毫秒**（`ts` / `created_ms` / `connected_ms` …）。
- 事件 `ts` 语义分两类且不混用同一 topic：行情/回报事件 = **数据源时刻**（交易所/网关回报原样）；策略会话类非数据事件 = 本机接收时刻。
- seq 是**会话内**的连续序号（归属 `session`），断线续传按 `session + last_seq` 对齐；帧顺序以 seq 为准。
