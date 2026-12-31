# R13sdk-D5 报告（控制归一残差 + 确认源约束）

2026-12-30。依据桌面 `CODEX-P7-SDK-REAUDIT-2026-12-30.md` §D5。代码/测试仅改白名单 6 文件（双端 `protocol`/`client` 与 `r13_gaps` 测试）+ 本报告与 `scratch/R13sdk-D5-progress.md`；未碰 models/其他测试/ops/桌面，未 git 写、无子代理、无真实凭据、未删断言、未放松校验。桌面侧只读核对 `channel_cache.rs:34–68`、`settings.rs:799–808,775–779,851–858`、`session.rs` subscribe/`resolve_md_channel`/`is_market_topic`。

## 改法
1. **TS 原型键**（`ts/src/protocol.ts`）：`SHORT_STOCK_TYPES` / `PUBLIC_MD_REFS` / `LEGACY_MD_REFS` 全部改经 `Object.prototype.hasOwnProperty.call` 判自有键再索引；`constructor`/`toString` 等原样保留，不再走函数原型属性拼出伪造源。
2. **归一顺序对齐桌面 `instance_key_str` → `canonical_channel_ref`**（双端 `protocol`）：trim → 剥一层 `md:` → `short_stock_type` head/裸名展开（保留 label）→ `canonical_channel_ref`（二次 trim、剥内层 `md:`、`map_public` 短名 default 映射、`map_legacy` 旧别名、`:` 补 `md:` 前缀）→ 裸活跃类型补 `:default` 成三段。消除旧实现把 `md:md:ctp:default` 叠成 `md:md:...` 的分歧；专名原样。另在 `control_envelope` / `parseChannelControl` 拒 `md:md:` 重复前缀（对齐桌面 `resolve_md_channel` 拒非三段 id），保证即使双侧同写 `md:md:ctp:default` 也不触发已确认 `md:ctp:default` 的切换。
3. **确认源约束**（`client.py:_confirm_source`、`client.ts:_confirmSource`）：先按当前已提交 topics 判行情意图（`t=="*"` 或 head 含 `.`，与 `_subscription_of`/`_marketChannel` 同口径）；无行情意图直接置确认源为空，异常 ack 塞 `channel` 也不生成确认源。有行情意图时保持旧契约：优先非空 ack `channel`，缺省退回请求源并归一。

## 扩测试与红→绿
扩双端既有 `control_before_market_filter`（未新增测试数，原分母不变）：
- 纯函数：`constructor`/`toString`/`hasOwnProperty` 原样，`md:md:ctp:default` 与 `md: ctp:default` 归一到 `md:ctp:default`。
- 负控帧：`md:md:ctp:default`（topic/data 各组合）与 `constructor` 控制帧后紧跟业务帧，证明已消费且 silent/seq/一致态不变。
- 无源订单订阅 + 异常塞 `channel="md:ctp:default"` 的 ack（TS 走 FakeWS 真实 subscribe 应答入帧路径；PY 直调 `_confirm_source` 模拟异常 ack）→ 确认源为 None，后续 `ctp` 停流仍零效果、业务帧照常。
- 合法同源别名正控沿用原断言（`stock4`/`qmt`/`ctp-default` 照常切换、业务帧消费）。

**红（修前只加测试跑）**：
- PY：`channel_source_key("md:md:ctp:default")` 得 `'md:md:ctp:default'` ≠ `'md:ctp:default'`，`1 failed, 19 deselected`（exit 1）。
- TS：`channelSourceKey("constructor")` 得 `'md:function Object() { [native code] }:default'` ≠ `'constructor'`，`pass 0 / fail 1`。

## 验收（SDK 根，PYTHONPATH=python/src，Python312）
| 命令 | 结果 |
|---|---|
| `python -B -m pytest -p no:cacheprovider -q python/tests/test_r13_gaps.py python/tests/test_protocol.py` | **33 passed**（33/33，39.23s，exit 0） |
| `python -B -m pytest -p no:cacheprovider -q python/tests/test_client_mock.py python/tests/test_silent_session.py` | **86 passed**（86/86，147.71s，exit 0） |
| `python -B -m pytest -p no:cacheprovider -q python/tests` | **166 passed**（166/166，213.57s，exit 0） |
| `cd ts && npx --no-install tsc -p tsconfig.test.json` | exit 0 |
| `node --test dist-test/tests/r13_gaps.test.js` | **17/17**（pass 17, fail 0） |
| `npm test --prefix ts`（内含 tsc + `node --test dist-test/tests/*.test.js`） | **116/116**（pass 116, fail 0, skipped 0，exit 0） |

DONE: D5 三项残差已修，双端控制归一/确认源对齐桌面且负控补齐；PY 33/33、86/86、166/166，TS r13_gaps 17/17、全量 116/116 全绿。
