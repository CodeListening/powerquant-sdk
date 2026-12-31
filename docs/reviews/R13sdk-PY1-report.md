# R13sdk-PY1 report（Python B6 顺序 + 握手分类 + 拒绝/历史）

仓根执行；默认 `python`（3.13.12）无 pytest，统一 `PY=/c/Users/jerri/AppData/Local/Programs/Python/Python312/python.exe`（pytest 9.2.0 / websockets 13.1），前缀 `PYTHONPATH=python/src`（即 `$env:PYTHONPATH='python/src'`）。仅用 loopback MockPQServer / 内存合成帧 / `httpx.MockTransport`，零外网与真实凭据。

## 实测命令与分母

| 阶段 | 命令（已设 `PYTHONPATH=python/src`、`PY` 为上述路径） | 结果 / 分母 |
|---|---|---|
| 改前基线 | `"$PY" -B -m pytest python/tests/test_r13_gaps.py python/tests/test_client_mock.py -q` | `92 passed in 155.84s`（92/92） |
| 改前新测红 | `"$PY" -B -m pytest python/tests/test_r13_gaps.py python/tests/test_client_mock.py -k "ack_before_replay_and_live or control_before_market_filter or handshake_status_beats_conflicting_probe or reject_details_and_no_replay or 1008_vs_plain or legacy_string_and_final_replaces_forming or pq_gate_reject or scope_denied_exact_object" --tb=short -q` | `4 failed, 7 passed`：行情子连接 `silent` 仍 False；握手 401/403 被探活 403/401 覆盖成 `forbidden`/`unauthorized`；ack 用例修正测试桩 `_last_rx` 后单跑红 `ack_snapshots [(0, False)] != (2, False)`（1 failed / 3.47s） |
| 目标验收（最终码） | `"$PY" -B -m pytest python/tests/test_r13_gaps.py python/tests/test_client_mock.py -q` | `102 passed in 173.77s`（102/102，0 failed / 0 skipped；收集 19+83=102） |
| 全量不回归 | `"$PY" -B -m pytest python/tests -q`（前置 `-k test_r13_1008_vs_plain_disconnect_counts` 1 passed） | `163 passed in 201.04s`（163/163，0 failed / 0 skipped；收集 163）。全量进程启动后仅加行情恢复 `_replay_remaining==0` 守卫与 docstring，最终码由目标 102/102 复跑覆盖 |

## 最小改动（未越白名单）

- `python/src/powerquant/client.py`：
  1. B6：`_ws_request` 增 `on_ack` 存 `_pending_acks`；`_pump` 对 ok Rsp 先 `await hook` 再 `fut.set_result` 再读下一帧，删 `await asyncio.sleep(0)`。`_do_subscribe`/手动 `subscribe` 将扩展检查、`_handle_gap`（及手动确认意图提交）放进 hook；非 ok 拒绝不走 hook，保留 X 与一致态。hook 随 `_pending` 在失败/超时/断线清理。
  2. 控制帧：`_on_event` 在行情过滤前拦截全部 `hq.channel:*`（不占 `last_seq`/`_replay_remaining`/`gap_count`、不进回调）；仅 `seq==0`、`replay=True`、topic 通道非空且等于 `data.channel`、码为 `channel_stopped/channel_resumed` 才生效。行情子连接恢复仅解 `silent`（不校准账户、不增 gap 数、补发未完不置一致）。心跳/ping Rsp 本就在泵层先于事件过滤处理。
  3. 握手：`_rest_probe_gate` 已知 401/403 恒按握手归类，探活只在状态码相同时补详情；相反探活或超时保原分类（`reason=None`）并经监督循环 `GateDenied` 分支停重连；不可读才由探活定性。1008 路径未改，另测计数。
- `python/tests/test_client_mock.py`：`:3026` 补 `else: pytest.fail`（保留先捕 `GateDenied`）；`:3190` 期望 403 却漏设默认 401 的 `reject_ws_status`，补 `server.reject_ws_status = 403` 对齐本意，断言未删未松。
- `python/tests/test_r13_gaps.py`：新增 9 个测试函数（含 4 参数例）覆盖四项指定红测（含错型/错源负例）、1008/断线分别计数、缺 details/无 reason/完整对象、非空 filter+源切换拒 Y 重放 X、pq 合成 403、同 ts forming→final 替换与 final-only/旧字符串。长 id/嵌套错/未知 meta/零根三态/无 `include_forming` 由原有同文件用例覆盖。

## 边界

未跑真桌面 E2E、服务端慢读满队/真撤权投递（桌面 B 批）与 0.5.0 四格；历史替换在服务端/消费端，SDK 验透传。未碰 models、TS、docs 镜像、ops、桌面仓与 git。

DONE: 目标 102/102、全量 163/163 全绿，先红后绿与边界已记录。
