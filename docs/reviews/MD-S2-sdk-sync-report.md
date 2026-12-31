# MD-S2 · 桌面服务端契约变化后 SDK 最终同步 + UI 短 ID 匹配收尾报告

工单范围：MD-S1 报告 §8.1（SDK 契约同步）与 §8.3（桌面 UI 短 ID 匹配收尾）。
工作树：SDK `D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01`（分支 `wp/ARCH-P01`，保留已有未提交改动未回滚）；桌面 `D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01`（仅改 UI 文件面）。
边界遵守：未执行 `git commit`/`git push`，未做实盘/真实网络请求/GUI/子代理；未改桌面 `crates/**`、`resources/**` 及 SDK 之外的桌面资源。

---

## 1. SDK 契约同步（§8.1）

### 1.1 OpenAPI 字节级同步
`docs/strategy-api/openapi.yaml` 从桌面工作树原样复制：
- `cmp` 一致；SHA-256 双方均为 `0c95733ea1c820c32f42c35ea7cbeb5b08f36c86b26185dea8db40c6bda9add4`。
- `python ops/check_desktop_contract.py D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01` → `matched 14 contract files`（OpenAPI、AsyncAPI、11 个 JSON Schema、共用 fixture 全一致）。

### 1.2 逐项对齐结论与最小改动原则
先 grep 全部 SDK 生产代码（`python/src/powerquant/**`、`ts/src/**`）：**SDK 不做任何能力预检、`get_snapshot` 单数映射、`get_detail` 预检、`doc_ref` 锚点硬编码，也不拿 `meta.remote`/`details.channel`/`gateway_id` 与本地两段/长三段键做相等比较**（`get_channel_caps` 忠实直通无缓存，`ensure_md_subscribed` 直发不预检 caps）。因此无需新增 `map_public_md_channel_ref` 或任何生产代码；SDK 对短三段出参、能力词表、真实 `op`/`doc_ref` 锚点天然原样透传，DTO 校验只查必填键并忽略 additive。改动集中在测试/mock 与契约文档：

1. **短三段 ID 出参 + 旧入参兼容**：`python/tests/mock_server.py`、`ts/tests/client.test.ts` 的 caps 行 `id` 同步为 `md:stock1:default`；新增 Python `test_md_s1_short_id_and_vocabulary_passthrough` 与 TS `MD-S1：短三段出参 / get_snapshots 词表 / doc_ref 锚点 / 旧入参兼容原样透传`，覆盖 `caps.id`、`meta.remote`、`details.channel`、旧两段 `ctp:default`/旧长三段 `md:stock-local1:default` 入参直发与单 `[code]` 词头。同步两处旧的 `caps.id == "md:stock-local1:default"` 精确断言为 `md:stock1:default`。
2. **能力词表**：mock caps 行补 `ops`（`subscribe_tick`/`get_snapshots`/`get_bars`/`get_instruments`/`get_f10`/`get_finance`/`get_xdxr`）与由 `ops` 单一映射派生的 `commands`（`subscribe_tick→md_subscribe`、`get_instruments→get_security_list`、其余同名），测试中验证 `row["commands"] == map(row["ops"])` 且无单数 `get_snapshot`；`get_detail` 错误 details 补 `doc_ref` 真词条锚点。
3. **错误 message 单词头**：移除 `python/tests/mock_server.py`、`ts/tests/client.test.ts` 中 mock server 手写的 `[unsupported] ` 前缀，清理 `test_client_mock.py`/`client.test.ts` 内脚本化 server message 的同类前缀；新增 `str(exc).count("[unsupported]") == 1` 断言（Python）；TS 断言 `e.message` 为纯文案。`[need_login]`/`[scope_denied]` 未动。
4. **文档同步**：`docs/contract.md`、`docs/strategy-api/README.md`、`python/README.md`、`python/docs/api.md`、`ts/README.md` 更新短三段出参、入参三形态兼容、`get_snapshots` 复数词形、`commands` 派生、`details.op`/`details.doc_ref`、单 `[{code}]` 词头说明；清除原文中 `[unsupported]`/`[unavailable]` 起头与单数 `get_snapshot` 的旧断言措辞。

### 1.3 改动文件（SDK 工作树，MD-S2 本次）
- `docs/strategy-api/openapi.yaml`（字节级复制）
- `docs/contract.md`、`docs/strategy-api/README.md`
- `python/README.md`、`python/docs/api.md`、`ts/README.md`
- `python/tests/mock_server.py`、`python/tests/test_client_mock.py`
- `ts/tests/client.test.ts`
- 报告：`docs/reviews/MD-S2-sdk-sync-report.md`（本文件）

> 保留的已有未提交改动（非 MD-S2 所写，未回滚）：`README.md`、`python/src/powerquant/*`（`MarketWatch`/`connect()`/`close()` 等）、`ts/src/*`、`python/tests/test_dto_parity.py` 等。

---

## 2. 桌面 UI 短 ID 匹配收尾（§8.3，仅 UI 文件面）

`ui/src/features/quote/quoteTable.ts` 三处 `c.gateway_id === label/channelLabel` 精确字符串匹配改为 `channelInstanceKey` 归一比较（保留 `c.label === ...` 回退）：

- `channelInstanceIdForLabel`（原 106 行）
- `tickChannelToken`（原 193 行）
- `resolveChannelRow`（原 341 行）

`ui/tests/quoteTable.spec.ts` 新增 1 个 vitest 用例：`gateway_id='md:stock1:default'`，订阅 label 分别为 `md:stock-local1:default` 与 `stock-local1:default` 时，`channelInstanceIdForLabel`/`tickChannelToken`/`resolveChannelRow` 均归一到同一 `channelInstanceKey('stock-local1:default')`，且 `resolveChannelRow` 能命中 tick 事件写入的通道行（`last=1500`）。未改 server 输出，未改其它 UI 行为。

改动文件：`ui/src/features/quote/quoteTable.ts`（+6/-3）、`ui/tests/quoteTable.spec.ts`（+20）。

---

## 3. 真实验证记录（命令与数字）

### SDK 工作树 `D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01`
| 命令 | 退出码 | 结果 |
|---|---|---|
| `python ops/check_desktop_contract.py D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01` | 0 | `matched 14 contract files` |
| `npm test --prefix ts` | 0 | **85 pass / 0 fail / 0 skipped**（3452 ms）；基线 84 → 85（+1 新增） |
| `python -m pytest python/tests -q` | 0 | **130 passed in 184.37s**（基线 129 → 130，+1 新增） |

> 环境说明：系统默认 `python`（3.13.12）无 `pytest`；实际用已安装的 `C:/Users/jerri/AppData/Local/Programs/Python/Python312/python.exe`（3.12.1，pytest 9.2.0 + websockets + httpx）执行，与 `python/.pytest_cache/python_results.log` 所用解释器一致。

### 桌面工作树 `D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01/ui`
| 命令 | 退出码 | 结果 |
|---|---|---|
| `npx vitest run tests/quoteTable.spec.ts`（新增用例单跑） | 0 | 1 文件、**7 passed / 0 failed**（38 ms） |
| `npx vitest run`（全量） | 0 | **60 文件 / 774 passed / 0 failed**（39.07 s） |

---

## 4. 残余风险与未做项

1. **共享契约文件未改（受字节级一致约束）**：`fixtures/contract/strategy-api-cases.json` 6 条 `unsupported` 用例仍含 `expect_msg_contains: "[unsupported]"`，`docs/strategy-api/schema/envelope.rsp.json` 描述仍提「股票查询/get_bars 以 [unsupported] 起头」。两者与桌面工作树字节一致（MD-S1 §8.2 已说明由契约负责人在桌面端收口后双仓同步），故 SDK 侧未单独改以免破坏 `check_desktop_contract.py` 的 14 文件一致性。
2. **未新增生产代码**：SDK 源码无能力预检/ID 比较逻辑，故未引入 `map_public_md_channel_ref`；若未来 SDK 增加客户端能力门控或本地缓存键比较，须按 `command_for_op` 与短三段归一规则实现。
3. **未做**：未跑 `cargo`、未做实盘/真实网络联调、未改 engine/server/共享 fixture；TS `CommandError` 本身不拼 `[{code}]`（与 Python 差异属既有设计，本工单未改）。
4. **风险**：Python/TS mock caps 行与错误 details 现按新契约（`md:stock1:default`、纯文案），依赖旧 mock 形状的后续测试需同步；桌面 UI 的 `channelInstanceKey` 归一表仅覆盖 `stock1..4:default`，自定义短名若与内部两段不同名仍需服务端 `public_three_seg_id` 口径保持一致。
