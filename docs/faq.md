# 常见问题（FAQ）

## 桌面端闭源，会影响我使用 SDK 吗？

不影响。桌面端是**闭源但免费**的产品：下载安装、登录账户即可用；SDK 与契约开源（MIT）。SDK 是桌面端的接入方，公开仓只覆盖「怎么接」——你可以在公开仓完成构建、测试、读文档，全程不需要接触桌面端源码。

## 我需要付费吗？

SDK 与桌面端目前均免费使用。如有商业支持需求，请通过仓库 issue 联系。

## 凭证（token）权限怎么选？

三档权限 `readonly ⊂ trade ⊂ admin`，新建缺省 `readonly`：

- 验证行情订阅 → `readonly`（最小权限原则）；
- 跑交易策略 → `trade`；
- 管理 token 本身（创建/撤销/读密钥）→ `admin`（日常策略不需要）。

身份由 token id 承载：订单 `source = strategy:<token-id>`，归因只认 token。多 token 可并存、按 id 独立撤销、互不踢线。详见 [`quickstart.md`](quickstart.md)「创建 API 凭证」与桌面端 API 服务页。

## 桌面登录门（默认锁）与 `subscription_limit` 是什么？

- **登录门（默认锁）**：桌面端默认要求平台登录，未登录时除七项白名单外命令回 `unauthorized [need_login]`（行情读面 details 另带 `scope:"market_data"`），WS 以 `1008 need_login` 断开；SDK 将 401/403/1008 归类为 `GateDenied`（保留 `reason`）并停止自动重连，不循环扫码、不自动重放；重启桌面端不恢复登录，须重新授权。403 `scope_denied` 属权限域问题。
- **`subscription_limit`**：订阅符号**容量**上限，不是时间限流（无 `retry_after*`）。SDK 抛 `SubscriptionLimitError`（`limit_type`/`limit`/`used_symbols`/`requested_new_symbols`/`policy_version` 属性），不自动重放；先退订释放名额或调整上限后显式重试。时间维度的限流仍是 `rate_limited`（带 `retry_after_ms`）。
- **权限策略与用量**：`get_md_permission_policy()` / `getMdPermissionPolicy()` 查询（严格空 params，13 键：`policy` 非 `null`、`pending` 可空或同形、`source` 仅 `server`/`cache`/`default`、容忍 `qps_burst` 与未知扩展；缺键/错型抛 `ProtocolError`；无可用策略回 `unreachable` + `details.reason="policy_unavailable"`；查询本身不设 `md:api` 门，`scope_denied` 由行情命令触发）。

## 能否远程连接桌面端？

默认**仅本机**（`127.0.0.1`，鉴权恒开）。服务端显式关闭 `api.loopback_only` 后允许局域网/远程/公网直连——**鉴权恒开是唯一门槛**（无/坏凭证 401、权限不足 403），但没有传输加密时凭证在链路上明文传输：

- 官方不建议把明文服务暴露到远程/公网（风险自担）；生产远程部署建议经 TLS（反向代理终止 HTTPS/WSS）或走受控私网/VPN，且代理不得记录 WS 子协议请求头；
- 任何情况下都不要把 token 拼进 URL（SDK 也从不这么做）。

## 为什么命令走 REST、事件走 WS？

契约 v2.0 起 **REST-first**：客户端发起的一切命令与查询（含下单、撤单、查询）走 `POST /api/v1/cmd` 与 GET 面；WS 只承载 `hello` / `subscribe` / `unsubscribe` / `ping` 四个会话命令与事件推送。理由：命令走请求-应答语义更直接（超时/失败/重试都有明确形状），事件流保持长连接推送与断线补发。在 WS 上发其他命令会收到 `[ws_command_removed]` 拒绝信封（不执行），详见 [`architecture.md`](architecture.md)。

## PyPI / npm 什么时候上架？

暂缓（观望中），未来再上架；届时包名已定为 `powerquant`（两语言同名）。当前获取方式：从 Release / 官网下载源码包安装（Python `pip install -e ".[dev]"` 或安装源码包；TS 本地构建）。

## 依赖许可安全吗？

- Python 运行时依赖只有 `websockets` 与 `httpx`，均为宽松许可（BSD 系），与 MIT 兼容；
- TypeScript SDK **零运行时依赖**（浏览器与 Node ≥ 22 直接用全局 `fetch` / `WebSocket`），构建期仅需 TypeScript；
- 本仓整体 MIT，见 [`LICENSE`](../LICENSE)。

## 支持哪些运行环境？

| SDK | 环境 |
|---|---|
| Python ≥ 3.10 | 依赖仅 `websockets` + `httpx` |
| TypeScript | 浏览器（需服务端开 CORS）、Node ≥ 22（全局 `WebSocket`）；Node 18/20 需注入 `ws` 工厂 |

## 多久发一版？两套 SDK 版本号一致吗？

跟随桌面端版本节奏发布；目前两套 SDK **同版本**（`v0.5.0`，自 `0.3.0` 起统一 tag）。版本政策（SemVer、契约 additive-only、弃用窗口）见 [`versioning.md`](versioning.md)，变更明细见各包 CHANGELOG。

## 升级 0.4.0 有什么不兼容？重启后幂等状态会丢吗？

- **0.4.0（BREAKING）**：交易/账户四类 topic 去 asset 前缀——`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `fut.order:*` 等拒收，`fut.*` 通配不再罩住交易事件。另新增 `delete_token` / `deleteToken`（`token_delete`，物理删除、不留墓碑；仅未用于下单的 id 可复用，W-10 起已用于下单的 id 持久占用不可复用）。迁移步骤见 [`versioning.md`](versioning.md)。
- **W-10（服务端历史归属收敛，破坏性）**：旧形订单 `source`（`strategy:<id>@<hash8>`）服务端拒收并要求先离线迁移；token id 首次用于下单即持久占用，撤销/物理删除后不可复用；SDK 侧不生成旧形 `source`，无需改调用代码。
- **幂等不会因重启丢失**：服务端幂等注册表镜像持久化在数据目录 `idem_state.json`，桌面端重启后自动恢复；文件损坏/版本未知时 fail-closed（拒绝带幂等键下单并出声），按桌面端日志提示处置，不要绕过或换新键补发。

## 收到 `gap.advice` / 断线提示怎么办？

什么都不用做是默认答案：SDK 自动重连、自动续传/补发/重同步；期间下单会被本地守卫拒绝（`InconsistentStateError`），恢复一致后自动继续。策略要做的只有：在 `on_resync` 里用快照对齐自己的内部状态（如持仓镜像）。详见 [`architecture.md` §5](architecture.md#5-断线恢复图-5)。

## 怎么参与贡献？

欢迎 issue 与 PR。注意：契约（命令 / topic / 字段词表）的改动必须服务端、两套 SDK、契约文档同波同步；行为问题请附最小复现（示例代码 + 错误信封）。版本与兼容政策见 [`versioning.md`](versioning.md)。
