# 版本与兼容政策（Versioning）

> 本文说明：SDK 版本怎么读、契约怎么演进、升级时依赖什么保证。
> 变更明细见根 [`CHANGELOG.md`](../CHANGELOG.md) 与各包 CHANGELOG（`python/` / `ts/`）。

## 1. SDK 版本（SemVer）

- 两套 SDK 按语义化版本（SemVer）：`MAJOR.MINOR.PATCH`；`0.x` 阶段破坏性变更允许出现在 MINOR 上（CHANGELOG 标注 BREAKING）。
- 当前两套 SDK **同版本发布**（`v0.4.0`）；版本分叉后改用 `python-vX.Y.Z` / `ts-vX.Y.Z` 前缀 tag。
- 发布渠道：GitHub Releases（主）+ Gitee Releases（镜像，同 tag 同资产）；PyPI / npm 上架暂缓，未来上架时包名均为 `powerquant`。

## 2. 契约版本（策略 API）

策略 API 契约正本在 [`docs/strategy-api/`](strategy-api/README.md)（OpenAPI / AsyncAPI / JSON Schema / 词典），人类可读稿 [`docs/contract.md`](contract.md) 同版本不冲突。两条版本线要分清：

- **信封版本 `v`**（线缆上的 `{v:1, ...}`）：**additive-only，恒为 1**。新增可选参数、新增命令、新增 topic、新增错误码、事件 data 内新增键——旧消费方不受影响即可合入。
- **破坏性升级 `v:2`**：改既有字段含义、删键、改词表、改状态语义——须升级信封版本并保留 v1 过渡期（版本不匹配 fail-closed 拒收）。
- 契约文档自身的版本号（如 `Strategy API v2.0`）**不是信封版本号**：它记录契约文档的修订，线缆信封可以仍是 `v:1`。

### 错误码是词表，不是枚举

错误码 additive-only：上游新增错误码时，旧版 SDK 会落到 `unknown` 兜底而不炸——消费方代码应把 `unknown` 当「未知错误」处理并升级 SDK，而不是对未知码抛未处理异常。

## 3. 弃用窗口

- 弃用别名/旧用法**至少保留 1 个 minor 版本**，并在 CHANGELOG 与文档标注替代写法；
- 涉及资金安全的修复（如幂等、一致性）不设弹性：以契约为准的 fail-closed 行为可能即时收紧，恕不作兼容保留。

## 4. 升级要看什么

1. 根 [`CHANGELOG.md`](../CHANGELOG.md) → 对应包 CHANGELOG 的 BREAKING 段；
2. 涉及契约语义时对照 [`docs/strategy-api/README.md`](strategy-api/README.md)（词典与版本政策）；
3. 跑 SDK 自带测试确认环境（Python：`pytest`；TS：`npm test`）。

**案例（v0.4.0 BREAKING）**：交易/账户四类事件 topic 去 asset 前缀、改为单段 head——`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `{asset}.order:...` 等拒收，`fut.*` 通配不再罩住交易事件。迁移：把 `fut.order:*` / `fut.trade:*` / `fut.position:*` / `fut.account:*` 改为无前缀形态；`fut.order:<symbol>` 等发布/订阅 pattern 一并改。另新增 `delete_token`（`token_delete`，物理删除不留墓碑、id 可复用）。旧代码迁移见各包 CHANGELOG 0.4.0 段。

**历史案例（v0.3.0 BREAKING）**：身份模型从 `strategy_id` / `instance_id` 改为 **token id**——配置删两字段改用 `session`（缺省自动生成，仅作续传基线与幂等键前缀）；`hello` 不再声明身份；WS 鉴权从 `?token=` 改为握手子协议 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（URL token 通道已整体删除）；订单归因 `source = strategy:<token-id>`。迁移见各包 CHANGELOG 0.3.0 段。

## 5. 契约改动的同步纪律（贡献者）

契约是**单源**的：机器可读契约只有 `docs/strategy-api/` 一份。任何形状改动（命令 / topic / 字段 / 错误码）必须**同波**落到：

服务端实现 + 两套 SDK + `docs/strategy-api/` + `docs/contract.md` + 双侧契约测试。

公开仓的社区 PR 若涉及契约改动，由维护者在服务端侧落地后随下一次同步体现——契约改动尤其如此（服务端实现不在本仓）。这也是公开仓测试「读 `docs/strategy-api/schema/` 校验样例帧」设计的原因：契约与 SDK 永远同仓、同版本、同源受检。

## 6. 兼容性承诺一览

| 层 | 承诺 |
|---|---|
| 线缆信封 `v:1` | additive-only；破坏性才升 `v:2` + 过渡期 |
| 错误码 | additive；未知码落 `unknown` 兜底 |
| topic / 命令词表 | 只增不删；删除/改名走弃用窗口 |
| SDK API | SemVer；`0.x` 的 BREAKING 记录在 CHANGELOG |
| 持仓口径 | 承诺**净额模型**；今昨仓拆分非稳定契约，勿依赖 |
| bar `extra` 键 | additive 键表；SDK 只透传不解析；未知键可忽略 |
