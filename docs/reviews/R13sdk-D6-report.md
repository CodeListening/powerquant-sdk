# R13sdk-D6 报告（ack 校准所有权）

2026-12-30。依据桌面 `CODEX-P7-SDK-REAUDIT-2026-12-30.md` §D6。仅改白名单 4 文件（双端 `client` 与 `r13_gaps`）+ 本报告与 progress；未碰 models/protocol/其他测试/docs（除本报告）/ops/桌面，无 git 写/子代理/真实凭据，未删断言或放松校验，公开接口零扩大。

## 改法
1. **TS `ts/src/client.ts`**：`Pending` 增内部 `ackCtl`，经 `onAck` → `_handleGap` → `_resyncInternal` → `_resyncImpl` 把 `signal` 传进本次校准（`_subscribe` 与公开 `subscribe` 两处均接）。`_restGetRaw`/`_requestHttp` 用一次性监听把外部信号联动内部 `ctl`（复用 `_inflight` 与 HTTP 超时控制器，finally 摘除监听）：`ackCtl.abort()` 只 abort 本次校准三路 REST 信号与在途 HTTP，不动无关 REST。`wsRequest` timeout、`_onClose`（含 1008，原分类停重连不变）与 `close()` 均 abort 对应 `p.ackCtl`。`_resyncImpl` 的 `alive()` 合并 `generation` 未变、未关闭、`!signal.aborted` 与 `isCurrent()`（同 pending/socket 且 `!p.ackCtl.signal.aborted`），在循环前、逐个回调前、最终 `_setConsistent` 写回前复核。`finish` 先核 `isCurrent` 再删 pending/清 timer/结清，promise 只结清一次。
2. **PY `python/src/powerquant/client.py`**：保留既有任务取消（`_ws_request` finally 超时取消本任务；`_cancel_ack_tasks` 在 1008/close 取消 ack 任务而不碰无关 `_inflight` 请求）。新增模块级 `ContextVar` `_ACK_OWNER`，`_finish_ack` 在 `await cont` 期间绑定谓词（同 pending `fut`、同 socket `ws`、未 done、未关闭），`_resync_session` 签名不变（兼容 `fast_resync(self, *, reason)`）。`_resync_impl` 的 `_alive()` 合并代次（新校准经 `_set_consistent(False)` 递增代即接管）、`not _closed/_closing` 与该谓词，逐个回调前及最终写回前复核：即使旧回调吞 `CancelledError` 延迟返回也不再进后续回调、不写回。

## 红→绿与测试
新增双端 `ack_loser_skips_remaining_resync_handlers`：
- 1008（TS A / PY B）：第一回调阻塞期间 1008，promise 立即以 GateDenied(need_login) 结清一次、状态 false、第二回调 0 次；TS 另断本次校准三路信号全 `aborted`、在途无关 `getFunds("u1")` 信号未 abort 且正常完成；PY 另断回调吞掉 `CancelledError` 后释放仍不进下一回调。
- 新校准接管与正控（PY A / TS B）：第一回调阻塞时较新校准接管 → 当前赢家两回调都到且 `consistent=True`；释放旧回调后后续回调不再执行、无旧状态写、promise 只结清一次；随后未打断的 ack 校准两回调都到。

修前红证：PY `AssertionError: 旧 loser 释放后不得继续后续回调: (2, 2)`（预期 `(2,1)`，`1 failed, 20 deselected`）；TS `1008 后该次校准三路信号均应 aborted`（0/3，`pass 0, fail 1`）。

## 验收（SDK 根，`PYTHONPATH=python/src`，Python312）
| 命令 | 结果 |
|---|---|
| `pytest -p no:cacheprovider -q python/tests/test_r13_gaps.py python/tests/test_protocol.py` | **34 passed**（34/34，43.23s） |
| `pytest -p no:cacheprovider -q python/tests/test_client_mock.py python/tests/test_silent_session.py` | **86 passed**（86/86，153.56s） |
| `pytest -p no:cacheprovider -q python/tests/test_sdk_sync.py`（附带自检） | **9 passed**（9/9，6.02s） |
| `cd ts && npx --no-install tsc -p tsconfig.test.json` | exit 0 |
| `node --test dist-test/tests/r13_gaps.test.js` | **18/18**（fail 0, skip 0） |
| `npm test --prefix ts` | **117/117**（fail 0, skip 0，exit 0） |

（PY 命令前缀均为 `python -B -m`，全部 exit 0。）

DONE: D6 双端 ack loser 逐个回调前/写回前复核所有权，TS 只 abort 本校准三路信号且无关 REST 不误伤；PY 34/34、86/86，TS 18/18、全量 117/117 全绿。
