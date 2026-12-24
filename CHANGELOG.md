# Changelog

两套 SDK 自 `0.3.0` 起同版本发布；详细变更见各包 CHANGELOG：

- Python SDK：[`python/CHANGELOG.md`](python/CHANGELOG.md)
- TypeScript SDK：[`ts/CHANGELOG.md`](ts/CHANGELOG.md)

## 0.5.0

**两包同步升级到 `0.5.0`**：

- **kline 改 range 查询**：`GET /api/v1/kline` 删除 `count`，改 `limit`（正整数；
  省略 = 不截断）+ `begin_date`/`end_date`（epoch ms，半开 `[begin, end)`；负值/
  非整数/`begin > end` 为 malformed）；应答以 `actual_begin_ts`/`actual_end_ts`
  （data 与 meta 双份，空为 null）替代 `count_requested`/`count_returned`/
  `meta.coverage`；空结果改为 `ok=true, bars:[]`，不再抛 `empty`。
- **Python `PQClient.kline`**：`kline(symbol, period="M1", limit=100, source=None, *,
  begin_date=None, end_date=None, count=None)`；缺省仍发 `limit=100`，`limit=None`
  省略键；`count` 为弃用别名（保留 ≥1 个 minor，位置调用语义不变；与显式 `limit`
  同传抛 `ValueError`）。
- **TS `PQClient.kline`**：`kline(symbol, period?, limit?, source?, beginDate?, endDate?)`；
  第 3 位置参语义为 `limit`（缺省 100；`null`/显式 `undefined` 省略键）；
  `beginDate`/`endDate` 映射 wire `begin_date`/`end_date`；违规本地抛 `PQError`。
- **空结果语义**：无 bar 返回 `ok` 空页（`bars: []`，`actual_begin_ts`/
  `actual_end_ts` 为 `null`），不再报错。

## 0.4.0

**两包同步升级到 `0.4.0`（BREAKING；SDK 版本与线缆信封 `v:1` 无关）**：

- **交易/账户 topic 去 asset 前缀（硬切）**：`order:<symbol>` / `trade:<symbol>` /
  `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` /
  `position:*` / `account:*`）；旧形 `{asset}.order:...` 等拒收，`fut.*` 通配不再
  罩住交易事件。
- **Token 管理**：新增 `delete_token` / `deleteToken`（命令 `token_delete`，admin 级，
  物理删除不留墓碑、id 可复用）；与 `token_revoke` / `revokeToken`（撤销留墓碑、
  墓碑期间 id 不复用）区分。
- **文档 / 示例 / 测试**：同步 0.4.0 版本、topic 新形、`deleteToken` 与幂等注册表
  `idem_state.json` 重启恢复 / 损坏 fail-closed 口径；TS 事件分发与无参退订对齐。

## 0.3.0

- 两套 SDK 自 `0.3.0` 起同版本发布（身份 = token id、WS 子协议鉴权等）；详见各包 CHANGELOG。
