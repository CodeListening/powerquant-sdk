# Changelog

两套 SDK 自 `0.3.0` 起同版本发布；详细变更见各包 CHANGELOG：

- Python SDK：[`python/CHANGELOG.md`](python/CHANGELOG.md)
- TypeScript SDK：[`ts/CHANGELOG.md`](ts/CHANGELOG.md)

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
