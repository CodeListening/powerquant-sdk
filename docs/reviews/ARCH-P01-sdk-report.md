# ARCH-P01-C SDK / 跨仓契约收口报告

- 工作树：`D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01`（分支 `wp/ARCH-P01`）
- 参照桌面工作树（只读，未修改）：`D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01`
- 审计依据：`PowerQuant-架构审查与演进建议.md` 第四节（统一 SDK、SDK 第一批三个具体问题：多源并行、只读监控、跨仓契约）
- 约束遵守：未 `git commit/push`、未改桌面端任何文件、未做真实网络/实盘连接、未使用子代理。Python 测试仅用本地 mock server。

## 1. 审计 P1 SDK 三条符合性结论

| 审计要求 | 落地 API（实际命名） | 符合性 | 说明 |
|---|---|---|---|
| 多源并行 `market.watch`：独立句柄、关闭一路不影响其他、逐路重连、缺口提示；保留旧 `subscribe` 整体替换 | Python `PQClient.watch_market(topics, on_event, *, channel)` → `MarketWatch`；TS `PQClient.watchMarket(topics, onEvent, channel)` → `MarketWatch` | 符合 | 每次创建独立 `PQClient` 子会话（新 `session`、沿用父配置与凭证），子会话只派发 `tick`/`bar` 主题（过滤 `order`/`hq.channel` 等账户/控制面事件）；重连沿用本路 `session` 与 `last_seq`；`full_resync`/未知 gap 不可补发时 `gap_count`（TS `gapCount`）+1 并输出警告，基线 `last_seq` 对齐 `server_final_seq`（缺失/非法回落 0）；`watch.close()` 幂等、只关本路，`client.close()` 关全部。旧 `subscribe` 仍整体替换主题。跨流不承诺全局顺序。 |
| 只读监控 `monitor.snapshot()` / `monitor.watch()`：快照 + 带序号变化、缺口提示、状态可见 | 组合现有平铺方法：快照 `get_accounts`/`get_positions`/`get_orders`（TS `getAccounts`/`getPositions`/`getOrders`，显式 `account`）+ `get_trader_status`/`getTraderStatus` + `get_risk_status`/`getRiskStatus`；增量 `connect(..., filter={"account": [...]})` / `connect(topics, {account: [...]})` + 既有 `gap.advice` 处理与 `resync(account)` | 符合（按平铺方法组合落地，未新增 `monitor` 嵌套门面） | README 与代码注释已声明 SDK 为平铺方法面（W-7 约定，不引入 `pq.monitor` 门面），审计原文亦注明「名称仅示意」。既有断线纪律负责补发或 REST 快照重取；监控凭证权限裁剪由服务端 `authz`/账户范围执行。已在 `python/docs/api.md` 与 `ts/README.md` 写明快照→带序号增量→缺口重取的对应关系及数据新鲜度判据（`last_data_ts`、事件 `ts`，而非 `watch.connected`）。 |
| 交易规则 / 风控状态查询（`trade.rules`、`risk.status` 等命名以现有实现为准） | 交易规则：`discover()` 返回 `DiscoverAccount.account_id` / `status` / `trading_rules`（`TradingRules`：`order_types`、`offset_required`、`quantity_unit`、`simulation`）；风控状态：`get_risk_status()` / `getRiskStatus()`（命令 `get_risk_status`）；交易网关状态：`get_trader_status()` / `getTraderStatus()`（命令 `get_trader_status`） | 符合 | 与桌面实际契约核对一致（只读源码核验）：`get_trader_status` 走 `engine.td_status_json()`（含 `gateways[]`），`get_risk_status` 走 `risk.status_json()`（含 `kill_latched: bool`、`kill_reason` 等），两者在 `crates/server/src/authz.rs` 均为 `CommandClass::Read` 且经 `/api/v1/cmd` 分发，只读凭证可查。`TradingRules` 字段与 `crates/server/src/td_registry.rs:14-19` 完全一致；SDK 校验 `trading_rules` 形状错型抛 `ProtocolError`，缺失视为未知（不假设 `simulation`）。 |

### 未做项（有意省略，非阻塞）
- 未新增 `monitor` / `market` / `trade` / `risk` 嵌套命名空间门面、`trade.preview` / `trade.submit` 意图对象或独立 `trade_types[]` TypedDict 类型：任务指定以现有平铺实现命名为准，`trade_types` 作为 additive 额外键由 `discover()` 原样透传（`parseDiscover`/`validate_discover` 不拒绝未知键）。

## 2. 本次收口新增改动摘要（在前序子代理未提交改动之上）

前序改动已覆盖核心 `watch_market`/`watchMarket`、`MarketWatch`、`get_trader_status`/`get_risk_status`（TS 驼峰）、`TradingRules` 与 `DiscoverAccount` 扩展、`openapi.yaml` 同步、`ops/check_desktop_contract.py` 及基础测试。本次收口仅补齐以下缺口：

1. **补齐遗漏导出**：`TradingRules` 已加入 `python/src/powerquant/__init__.py` 的 import 与 `__all__`（此前仅 `models.py` 有，TS `index.ts` 却已导出），并同步加入 `python/docs/api.md` 的 `__all__` 清单（`test_docs_examples.py` 强制一致）。
2. **补强边界测试**（不新增测试函数总数，扩展既有用例）：
   - Python `test_watch_market_sessions_are_isolated`：新增非法 `channel`（`ctp:default`、`td:ctp:default`）、空 `topics` 本地拒绝且不建 WS 会话；直接向 stock 服务端连接定向推送（原 `server.push_event` 只发最新 `_conn`，原用例从未给 stock 推过事件）验证 tick 到达本路、`order` 帧被过滤且不污染 `last_seq`、fut 回调不受干扰；fut 断线恢复后 `stock.gap_count == 0` 且 `stock.last_seq == 11`；父 `client.close()` 后再调 `watch_market` 抛 `RuntimeError`。
   - Python `test_dto_parity.py`：公开具名方法清单纳入 `watch_market`/`get_trader_status`/`get_risk_status`，断言 `TradingRules`、`MarketWatch` 在 `powerquant.__all__`。
   - TS `ts/tests/client.test.ts`：`watchMarket` 非法 `td:` 通道、空 `topics` 抛 `PQError`，父 `close()` 后调用 `watchMarket` 抛 `PQError`。
3. **文档补齐**：根 `README.md`、`python/README.md` 新增「多源行情与只读监控」小节；`python/docs/api.md` 与 `ts/README.md` 补充只读监控「快照 + 带序号变化 + 缺口重取」组合方式及状态字段说明；`python/docs/api.md` `__all__` 清单加入 `TradingRules`。

## 3. 测试命令与真实结果

### Python
- 环境说明：默认 `python`（WorkBuddy 自带 3.13.12，`C:\Users\jerri\.workbuddy\binaries\python\versions\3.13.12\python.exe`）**未安装 `pytest`**（`No module named pytest`）。机器已有的 `C:\Users\jerri\AppData\Local\Programs\Python\Python312\python.exe` 自带 `pytest 9.2.0`、`websockets`、`httpx`，故直接复用该环境，未新装任何依赖；用 `PYTHONPATH=src` 确保加载当前工作树源码（已核验 `powerquant.__file__` 指向本工作树 `python/src/powerquant/__init__.py`）。
- 运行命令（工作目录 `python/`）：
  ```bash
  cd D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01/python
  PYTHONPATH=src "C:/Users/jerri/AppData/Local/Programs/Python/Python312/python.exe" -m pytest -q
  ```
- 基线（收口改动前）：`128 passed in 167.79s`。
- 收口后最终结果：`128 passed in 169.59s`（0 失败、0 跳过）。

### TypeScript
- 环境说明：`ts/node_modules` 可用（含本地 `typescript`）。仓库无 vitest/jest 脚本，`package.json` 的 `test` 脚本为 `tsc -p tsconfig.test.json && node --test dist-test/tests/*.test.js`（Node 内置测试运行器），未修改锁文件。
- 运行命令（工作目录 `ts/`）：
  ```bash
  cd D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01/ts
  npm test
  ```
- 基线（收口改动前）：`tests 84, pass 84, fail 0, skipped 0`（`duration_ms` 约 3364ms）。
- 收口后最终结果：`tests 84, pass 84, fail 0, skipped 0, cancelled 0, todo 0`（`duration_ms` 3372.576ms）。

## 4. 跨仓契约检查结果

- 命令（在 `D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01` 下执行，Git Bash 与 PowerShell 等价）：
  ```powershell
  python ops/check_desktop_contract.py D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01
  ```
- 结果：退出码 `0`，输出 `matched 14 contract files`（收口前后均通过，无需再改 `openapi.yaml`）。
- 核对内容：`docs/strategy-api/openapi.yaml`、`asyncapi.yaml`、`fixtures/contract/strategy-api-cases.json` 与 `schema/*.json` 共 14 份逐字节一致。
- `openapi.yaml` 中桌面本次新增/修订项均已同步到 SDK：`discover` accounts 的 `account_id/status/trading_rules?`、admin 专属 `trade_types[]`、md add/update 落库成功但注册失败返回 `unreachable`（`details.saved=true, registered=false, gateway_id`）、`latency_ms` 优先真实 TCP 探测语义（`get_channel_caps` 与 `discover_channels` 一致）、登录成功自动连接已配置行情通道/登出断开自动连接通道。
- 未纳入校验器但核对过的文件：`docs/strategy-api/README.md` 与桌面相差 1 行「上游正本」指针（SDK 独立仓删去内部决策包路径，属仓库形态固有差异）；`fixtures/contract/` 下桌面另有 `hq-server-cases.json`/`symbol-cases.json`/`topic-cases.json`（桌面内部其他契约，SDK 原本不带），均不影响校验器结论。

## 5. 导出与旧 API 兼容性核查

- Python：`powerquant.__all__` 含 `MarketWatch`、`TradingRules`，`PQClient` 新增 `watch_market`、`get_trader_status`、`get_risk_status`；`python/docs/api.md` 清单与 `__all__` 完全一致（测试强制通过）。
- TS：`ts/src/index.ts` 导出 `type MarketWatch` 与 `type TradingRules`，`PQClient` 新增 `watchMarket`、`getTraderStatus`、`getRiskStatus`；`DiscoverAccount` 仅新增可选键，`TradingRules` 为新增 interface。
- 旧 `subscribe` 语义未改：Python `subscribe` 与 TS `subscribe` 仍整体替换 `_topics`/`topics`，`watch`/`watchMarket` 是独立新增方法；Python 测试断言 `client.topics == ["order:*"]` 在 watch 建立/关闭/父关闭后保持不变，TS 测试断言 `client.lastSeq`/`client.consistent` 不受 watch 缺口影响。
- `test_dto_parity.py` 校验 `TradingRules` 与 `DiscoverAccount` 的必填/可选键在 Python `TypedDict` 与 TS interface 间完全一致。

## 6. 桌面端契约问题（待总控知悉，非阻塞）

- 未发现导致契约检查失败的桌面端缺字段或语义冲突。
- 供总控知晓的语义边界（非缺陷，不擅自改桌面端）：
  1. 审计 P1 提到的「发现结果对 readonly 隐藏账户 vs `Read` 档命令放行资金/持仓/委托」是桌面端权限口径问题，SDK 侧只能忠实传递服务端 `permissions` 与裁剪结果，终判须靠桌面端（审计原文亦标明未验证线上暴露）。
  2. `trade_types[]` 仅 `admin` 可见且未在 `openapi.yaml` 的 JSON Schema 中单独建 component schema（当前写在描述文本中），故 SDK 未为其建强类型模型；如后续要类型化需桌面契约先补 schema。

## 7. 残余风险

1. **未经真实桌面服务联调**：测试均基于 MockPQServer / FakeWS 与只读源码核对；`watch` 子会话多路并发对桌面 Hub 连接数与补发窗口的真实占用（审计提到 Hub 切通道清理旧补发窗口）未做长稳压测。
2. **只读监控权限面未线上验证**：readonly 凭证对 `get_accounts`/`get_trader_status` 等 `Read` 命令的实际可见范围取决于桌面端 `tokens.rs`/`authz.rs` 终判；SDK 不自行放大权限。
3. **行情 `MarketWatch` 的 `connected` 仅表示到桌面端的 WS 会话连通**，不代表上游行情源已连接或数据新鲜（已在文档注明）；缺口提示依赖服务端 `gap.advice` 与静默心跳超时检测，若上游无新 tick 但 TCP 保持，缺口发现会滞后。
4. 多路 `watch` 每路占用一条 WS 连接（设计取舍，审计建议「连接数确实成为瓶颈后再扩展协议」）。
