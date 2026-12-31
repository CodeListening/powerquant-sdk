# 版本与兼容政策（Versioning）

> 本文说明：SDK 版本怎么读、契约怎么演进、升级时依赖什么保证。
> 变更明细见根 [`CHANGELOG.md`](../CHANGELOG.md) 与各包 CHANGELOG（`python/` / `ts/`）。

## 1. SDK 版本（SemVer）

- 两套 SDK 按语义化版本（SemVer）：`MAJOR.MINOR.PATCH`；`0.x` 阶段破坏性变更允许出现在 MINOR 上（CHANGELOG 标注 BREAKING）。
- 当前两套 SDK **同版本发布**（`v0.5.0`）；版本分叉后改用 `python-vX.Y.Z` / `ts-vX.Y.Z` 前缀 tag。
- 发布渠道：GitHub Releases（主）+ Gitee Releases（镜像，同 tag 同资产）；PyPI / npm 上架暂缓，未来上架时包名均为 `powerquant`。

## 2. 契约版本（策略 API）

策略 API 契约正本在 [`docs/strategy-api/`](strategy-api/README.md)（OpenAPI / AsyncAPI / JSON Schema / 词典），人类可读稿 [`docs/contract.md`](contract.md) 同版本不冲突。两条版本线要分清：

- **信封版本 `v`**（线缆上的 `{v:1, ...}`）：**additive-only，恒为 1**。新增可选参数、新增命令、新增 topic、新增错误码、事件 data 内新增键——旧消费方不受影响即可合入。
- **破坏性升级 `v:2`**：改既有字段含义、删键、改词表、改状态语义——须升级信封版本并保留 v1 过渡期（版本不匹配 fail-closed 拒收）。
- 契约文档自身的版本号（如 `Strategy API v2.0`）**不是信封版本号**：它记录契约文档的修订，线缆信封可以仍是 `v:1`。

### 错误码是词表，不是枚举

错误码 additive-only：上游新增错误码时，旧版 SDK 会落到 `unknown` 兜底而不炸——消费方代码应把 `unknown` 当「未知错误」处理并升级 SDK，而不是对未知码抛未处理异常。`unsupported`（目标通道/当前桌面端无该能力）由 SDK 抛 `UnsupportedFeature`（Python）/ `UnsupportedFeatureError`（TS）（`CommandError` 子类）；版本错配降级见下。

**版本错配与错误分类（W-7 更新）**：目标通道无能力回 `code="unsupported"` → SDK 抛 `UnsupportedFeature`；`discover()` 固定走 `GET /api/v1/discover`（缺必填键/错型抛本地 `ProtocolError`），未知命令 `malformed` 原样透传 `CommandError`（不再把老 server 未知命令自动包装成 `UnsupportedFeature`）。历史说明：旧版 SDK 调 `stock-local1/stock-local2` 新命令、`get_detail`、旧 `discover_channels`、低层 `sync_init`/`sync_confirm`/`get_snapshots` / `discover_channels` 时，老桌面端回 `malformed`「未知命令」或 `unsupported`，SDK 一律显式抛 `UnsupportedFeature`（Python）/ `UnsupportedFeatureError`（TS）并提示升级桌面端，绝不返回空列表冒充成功；既有期货命令与 topic 语义不变。`ensure_md_subscribed` 忠实直发 `md_subscribe`（不预检 caps）；`get_channel_caps` 忠实直通、无客户端缓存（0.5.0 的进程内缓存与连接态失效已移除）；`discover()` 仅透传服务端裁剪后的 `accounts`/`permissions`（SDK 不二次过滤），缺 additive 字段时不抛。

**R10 additive（0.5.0 开发段，信封仍 v1）**：新增只读命令 `get_md_permission_policy`（13 键应答：`policy` 非 `null`、`pending` 可 `null` 或同形、`source` 仅 `server`/`cache`/`default`、容忍 `qps_burst` 与未知扩展；`md_permission` 6 键摘要单独验）、错误码 `subscription_limit`（SDK 抛 `SubscriptionLimitError`）、`GateDenied.reason`、`get_bars` 默认不返回 forming（`include_forming=false`，SDK 不暴露该参数）。查询本身不设 `md:api` 门，`forbidden`/`scope_denied` 由真实行情命令（`md_subscribe`/`get_bars` 等）触发。兼容矩阵：
- **旧客户端（已发布 0.5.0）对新桌面端**：未知错误码 `subscription_limit` 仍以通用 `CommandError`（`code="subscription_limit"` 原样）失败，绝不当作成功；新增应答键（`meta.loading`/`meta.partial`/`meta.remote_error`/`meta.note`、`md_permission` 摘要、HQ additive 省略标志）被忽略不报错；旧客户端不会自动调用 `get_md_permission_policy`。**本机无已发布 0.5.0 旧包可实跑，此格按源码与契约推演，标注「未确认」**（新增单测用旧形应答/旧形信封模拟）。
- **新 SDK 对旧桌面端**：`get_md_permission_policy` 若旧桌面端不认识，回 `malformed`「未知命令」，SDK 原样透传 `CommandError`（不映射 `UnsupportedFeature`），不入重放循环——双端测试覆盖（含 TS `parseFrame` 入口）；旧桌面端缺策略/缺新 meta 键时不伪造缺失键；旧桌面端无平台登录门、空授权 `discover()` 原样保留（`permissions` 空可见范围不抛）；信封 `v` 非 1 按协议错误拒绝且命令不得重发；未知错误码仍以通用 `CommandError` 原样透传 `details`。
- **通道名**：旧长三段（如 `md:stock1:default`）与内部两段输入仍兼容，输出统一规范短三段；客户端不做名称归一，原样透传服务端接受值（`get_bars` 长 id 如 `md:stock-local1:default` 原样回显）。
- **登录门（桌面默认锁）**：未登录时业务命令回 `unauthorized [need_login]`（WS 1008 `need_login`），权限域拒回 `forbidden`/`scope_denied`；SDK 归类 `GateDenied`（保留 `reason`）、停止自动重连、不循环扫码、不自动重放被拒命令。Python 已知 WS 握手 401/403 时即使 REST 探活失败/超时也归闸（已知拒绝优先），TS 浏览器拿不到握手状态、只在探活 401/403 时归闸（不宣称识别所有握手失败）。桌面端重启不恢复登录。
- **手动订阅拒绝**：`subscribe()` 请求被拒（`subscription_limit`/`forbidden` 等）保留原已确认 `topics`/`filter`/`channel`，重连只重发已确认集合；被拒集合累计只发送一次，不重放。
- **连接**：`connect()` 空 `topics` 只建 WS（`hello`）不发空 `subscribe`，双端一致（TS 对齐 Python）。
- **实跑边界**：双端均有本机 mock 模拟旧桌面端五格（旧 meta / 未知命令 malformed / 未知码兜底 / 信封 `v=2` 拒绝且不重发 / 空授权 `discover()` 原样）+ 旧客户端→新桌面按契约推演测试；**未下载运行真实旧版本包，跨版本实跑未确认**。

**channel 必填（三段唯一；变更明细见 CHANGELOG 待发段）**：`ensure_md_subscribed` / `get_detail` / `get_instruments` / `get_f10` / `get_finance` / `get_xdxr` / `get_bars` / `get_snapshots` 与 REST `/api/v1/quote` / `/api/v1/latest_tick` 的 `params.channel` 恒必填，唯一口径为三段 gateway id `md:<type>:<label>`（内置 `md:ctp:default` / `md:pq:default` / `md:stock-local1:default` / `md:stock-local2:default`）；SDK 只认显式参数，缺失/空白本地抛 `ChannelRequiredError`（不发请求）；不再有 `default_channel` / `defaultChannel` 默认通道配置，也不做本地裸名补齐。`ChannelRequiredError`（两端均 `PQError` 子类、非 `CommandError`）与 `UnsupportedFeature` / `UnsupportedFeatureError`（目标通道无能力，`CommandError` 子类）继承链分离；裸 label / 两段 / 旧别名由服务端回 `malformed`「通道不存在」、SDK 以 `CommandError` 透出。`get_channel_caps()` 无参列举全部、不套默认，显式空/空白本地拒，只认 `channel` 参数（行 `id` 为三段）；`subscribe(topics, channel=...)` / `Strategy.channel` 在 `topics` 含行情 topic 时必须显式给 `channel`（真源条件必填），纯交易 topic 可省略。`hello.md_source` 选源已退役（hello 参数仅可选 `manifest`）。迁移：把省略 `channel`、配置默认 channel 或传裸 label / 两段 / 旧别名的调用改为显式三段 gateway id（`discover()` 的 `channels[].id`）。

## 3. 弃用窗口

- 弃用别名/旧用法**至少保留 1 个 minor 版本**，并在 CHANGELOG 与文档标注替代写法；
- 涉及资金安全的修复（如幂等、一致性）不设弹性：以契约为准的 fail-closed 行为可能即时收紧，恕不作兼容保留。

## 4. 升级要看什么

1. 根 [`CHANGELOG.md`](../CHANGELOG.md) → 对应包 CHANGELOG 的 BREAKING 段；
2. 涉及契约语义时对照 [`docs/strategy-api/README.md`](strategy-api/README.md)（词典与版本政策）；
3. 跑 SDK 自带测试确认环境（Python：`pytest`；TS：`npm test`）。

**案例（v0.4.0 BREAKING）**：交易/账户四类事件 topic 去 asset 前缀、改为单段 head——`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `{asset}.order:...` 等拒收，`fut.*` 通配不再罩住交易事件。迁移：把 `fut.order:*` / `fut.trade:*` / `fut.position:*` / `fut.account:*` 改为无前缀形态；`fut.order:<symbol>` 等发布/订阅 pattern 一并改。另新增 `delete_token`（`token_delete`，物理删除不留墓碑；W-10 起仅未用于下单的 id 可复用，已用于下单的 id 持久占用不可复用）。旧代码迁移见各包 CHANGELOG 0.4.0 段。

**案例（W-10 服务端历史归属收敛，破坏性）**：桌面端拒收旧形订单 `source`（`strategy:<id>@<hash8>`），存量历史须先经离线迁移 `ops/w10_migrate.py`；`tokens.json` 根级 `used_ids` 占用集合记录已进入下单流程的 token id，撤销/物理删除后均不可复用，重建按重复 id 拒绝。SDK 不生成旧形 `source`、不调用 token 管理命令（归桌面 admin/REST 管理面），调用代码无需改动；仅在 mock/断言中出现旧形语料的用法已同步改新形。

**历史案例（v0.3.0 BREAKING）**：身份模型从 `strategy_id` / `instance_id` 改为 **token id**——配置删两字段改用 `session`（缺省自动生成，仅作续传基线与幂等键前缀）；`hello` 不再声明身份；WS 鉴权从 `?token=` 改为握手子协议 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（URL token 通道已整体删除）；订单归因 `source = strategy:<token-id>`。迁移见各包 CHANGELOG 0.3.0 段。

## 5. 契约改动的同步纪律（贡献者）

契约是**单源**的：机器可读契约只有 `docs/strategy-api/` 一份。任何形状改动（命令 / topic / 字段 / 错误码）必须**同波**落到：

服务端实现 + 两套 SDK + `docs/strategy-api/` + `docs/contract.md` + 双侧契约测试。

公开仓的社区 PR 若涉及契约改动，由维护者在服务端侧落地后随下一次同步体现——契约改动尤其如此（服务端实现不在本仓）。这也是公开仓测试「读 `docs/strategy-api/schema/` 校验样例帧」设计的原因：契约与 SDK 永远同仓、同版本、同源受检。

## 6. 兼容性承诺一览

| 层 | 承诺 |
|---|---|
| 线缆信封 `v:1` | additive-only；破坏性才升 `v:2` + 过渡期 |
| 错误码 | additive；未知码落 `unknown` 兜底（旧客户端遇新码仍以 `CommandError` 失败，绝不静默成功）；`unsupported` → `UnsupportedFeature`（Python）/ `UnsupportedFeatureError`（TS）；R10 新增 `subscription_limit` → `SubscriptionLimitError` |
| topic / 命令词表 | 只增不删；删除/改名走弃用窗口 |
| SDK API | SemVer；`0.x` 的 BREAKING 记录在 CHANGELOG |
| 持仓口径 | 承诺**净额模型**；今昨仓拆分非稳定契约，勿依赖 |
| bar `extra` 键 | additive 键表；SDK 只透传不解析；未知键可忽略 |
