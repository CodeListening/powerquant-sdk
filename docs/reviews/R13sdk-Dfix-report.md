# R13sdk-Dfix 报告（silent_session 双端对齐「已确认源」新契约）

2026-12-30。可写面仅 `ts/tests/silent_session.test.ts` 与 `python/tests/test_silent_session.py`；未改产品代码/models/ops/docs/其他测试/桌面，未 git 写、无子代理、无真实凭据、未删断言。

## 改法（最小 2+2 行）
- TS：两处 `await client.connect(["order:*"])` 后各加 `await client.subscribe(["fut.tick:*"], null, "md:ctp:default")`，借现有 `FakeWS.autoReply` 产生合法 `subscribe` ack 确认源（`md:ctp:default`），使随后 `channelFrame("channel_stopped"/"channel_resumed")`（默认 `ctp` → `md:ctp:default`）命中 §D 同源规则；原有静默/心跳/停复流/校准失败/登录登出循环断言与用例数（2）全保留。
- Python：`SilentStrategy` 增 `topics = ["order:*", "fut.tick:*"]`、`channel = "md:ctp:default"`，启动 subscribe ack 确认源；三用例与全部断言（含 `on_resync`、下单拒绝、校准失败重恢复、`ws_handshakes==1`）全保留。
- 跳过：未新增无源忽略断言（两文件原本无此断言，该覆盖已在 `r13_gaps` 双端存在），未做额外重排/封装/配置。

## 验收（SDK 根，PYTHONPATH=python/src，Python312）
| 命令 | 结果 |
|---|---|
| `python -B -m pytest -p no:cacheprovider -q python/tests/test_silent_session.py` | **3 passed**（exit 0） |
| `python -B -m pytest -p no:cacheprovider -q python/tests` | **165 passed, 1 failed**（215.93s，exit 1） |
| `cd ts && npx --no-install tsc -p tsconfig.test.json` | **exit 0** |
| `npm test --prefix ts` | **116/116 passed，0 failed**（分母 116） |

## 唯一失败（非本任务可写面，基线既有）
`python/tests/test_sdk_sync.py::test_on_bar_passes_frames_through_untouched` 单独复跑同样失败：`no_rest.<locals>.fast_resync() takes 1 positional argument but 2 were given`——`test_sdk_sync.py:40` 的 `fast_resync(self, *, reason)` 仅收关键字参数，而 `python/src/powerquant/client.py:756`（§D ack 同步前缀）以位置参数调 `self._resync_session(reason)`，导致启动校准异常重连、`len(s.bars)==2` 超时。修此须改产品代码 `client.py` 或 `test_sdk_sync.py`，二者均不在本批可写面；与 `silent_session` 改动无关。

## 风险
全量 Python 门因上述既有失败未全绿；需总控裁决是否在 `client.py:756` 改关键字调用 `reason=reason` 或放宽 `test_sdk_sync.py` 的 `no_rest` 签名。

BLOCKED: silent_session 双端已全绿（PY 3/3、TS 116/116、tsc 0），但全量 Python 165/166 且唯一失败在不可写面的既有 `no_rest`/`_resync_session` 位置参数冲突。
