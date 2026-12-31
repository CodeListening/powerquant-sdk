# R13sdk-Dfix2 报告（client.py `_resync_session` 关键字调用对齐）

2026-12-30。可写面仅 `python/src/powerquant/client.py` + 本报告与 `scratch/R13sdk-Dfix2-progress.md`；未碰测试/models/TS/docs/ops/桌面，未 git 写、无子代理、无真实凭据、未删断言。

## 改法（最小 2 行）
`python/src/powerquant/client.py:756`、`:1095`：`self._resync_session(reason)` → `self._resync_session(reason=reason)`，仅此两处；签名、逻辑、其余调用（`:656/690/699` 已用关键字）均不变。
- 根因：`python/tests/test_sdk_sync.py:40` 的 `no_rest.fast_resync(self, *, reason)` 仅收关键字参数，位置调用触发 `fast_resync() takes 1 positional argument but 2 were given`，启动校准异常重连致 `test_on_bar_passes_frames_through_untouched` 超时。
- 跳过：未改 `_resync_session` 签名、未放宽测试 monkeypatch、未新增抽象/配置/额外逻辑；仅两处关键字改，无需跑 TS。

## 验收（SDK 根，PYTHONPATH=python/src，Python312）
| 命令 | 结果 |
|---|---|
| 修前 `python -B -m pytest -p no:cacheprovider -q python/tests/test_sdk_sync.py` | **1 failed, 8 passed**（14.70s，exit 1）：`test_on_bar_passes_frames_through_untouched`，日志 `fast_resync() takes 1 positional argument but 2 were given` |
| 修后 `python -B -m pytest -p no:cacheprovider -q python/tests/test_sdk_sync.py` | **9 passed**（6.21s，exit 0） |
| 修后 `python -B -m pytest -p no:cacheprovider -q python/tests` | **166 passed, 0 failed**（205.67s，exit 0） |

## 风险
无已知回归：全量 Python 门已全绿，改动仅把两处私有调用由位置参数改为关键字，与同文件既有三处关键字调用及 `fast_resync(*, reason)` 一致；未跑 TS（按约定仅两处 Python 关键字改无需跑）。

DONE: 两处 `_resync_session(reason=reason)` 修复完成，定向 9/9、全量 Python 166 passed，可交付总控。
