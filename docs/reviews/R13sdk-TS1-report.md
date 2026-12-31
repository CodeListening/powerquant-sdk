# R13sdk-TS1 report（TS B6 顺序 + 握手分类 + 拒绝/历史补证）

仓根 `D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01`，Node `v22.23.4`。零外网/真实凭据，全 FakeWS/fakeFetch 离线。仅改 `ts/src/client.ts`、`ts/tests/r13_gaps.test.ts`（另加进度/本报告及 `scratch/r13sdk_ts1_npm.log`），未碰 models/Python/docs 镜像/ops/桌面/git 写。

## 实测命令与分母

| 阶段 | 命令（目录） | 结果 / 分母 |
|---|---|---|
| 改前基线 | `npm test`（`ts/`） | `106 pass / 0 fail / 0 skipped` |
| 改前新测红 | `npx --no-install tsc -p tsconfig.test.json && node --test dist-test/tests/r13_gaps.test.js`（`ts/`） | `tests 16 / pass 12 / fail 4`：红在 `ack_before_replay_and_live`（burst 后 `consistent=false`）、`control_before_market_filter`（子连接 `silent` 仍 `false`）、`handshake_status_beats_conflicting_probe`（握手 401 被相反探活盖成 `HTTP 403`）、`reject_details_and_no_replay`（初版计数漏算被拒 Y 发送 1 次，`3!==2`；后修正为第 3 次仅 X、Y 全程仅 1 次）。1008/合成 pq/同 ts forming→final 在旧码即绿（TS 原有行为已符合，属补证） |
| `tsc` 验收 | `npx --no-install tsc -p tsconfig.test.json`（`ts/`） | exit `0` |
| 目标验收 | `node --test dist-test/tests/r13_gaps.test.js dist-test/tests/client.test.js`（`ts/`） | `tests 92 / pass 92 / fail 0 / cancelled 0 / skipped 0`（16+76=92） |
| 全量不回归 | `npm test --prefix ts`（仓根） | exit `0`；`tests 113 / pass 113 / fail 0 / cancelled 0 / skipped 0`（基线 106+新增 7=113，既有失败 0） |

新测全用同步回帧/微任务 flush + 自写 `installFakeTimers` 拨时钟（无 sleep 猜序；既有 `until`/`r10Sleep` 未动）。

## 最小改动（仅 `ts/src/client.ts`）

1. **B6**：`Pending`/`wsRequest` 增 `onAck`；`_onFrame` 对 ok Rsp 同步调 `p.onAck`（同步前缀立即建 `_replayRemaining`/提交已确认意图），hook 完成后才 `p.resolve`；非 ok 不进 hook，原 `CommandError`/`SubscriptionLimitError`（保留 `details`/`suggestion`）reject。手动 `subscribe` 与 `_subscribe` 共用 hook（保留 `_checkSubscribeRsp`/`_handleGap`，`full_resync` 仍在 `connect` resolve 前校准完）。手动订阅被拒保留原意图与一致态，重连只发已确认 X。
2. **控制帧**：`hq.channel:*` 移到行情 tick/bar 过滤前统一拦截并 `return`（不占 `lastSeq`/补发计数/`gapCount`、不进回调）；仅通道非空、`seq===0`、`replay===true`、`data.channel` 等于通道、码为 `channel_stopped`/`channel_resumed` 生效。主连接 resume 校准后解静默；行情子连接 resume 只解 `silent`（补发未完不抢置一致），不校准账户、不增 `gapCount`。
3. **握手**：`connect` 握手期从 `onerror`/`onclose` 取可选 `status`/`statusCode`/`httpStatus`（浏览器标准面为 null）；`_probeGate(wsStatus)` 对已知 401/403 直接回 `GateDeniedError`（**不先取探活**，不受相反探活/超时影响），仅不可读才探活；双不可读回 `CommandError(unreachable)` 交初次失败不自动重连；重连遇 `GateDeniedError` 停重连。1008 停重连+拒在途原有逻辑未改，补测试。

## 边界（未做/未验）

真桌面慢读溢出、真撤权投递与批 E 真链 E2E 未跑（等冻结桌面）；浏览器原生 `WebSocket` 不暴露握手 HTTP 状态（需自定义 `webSocketFactory` 附 `status`/`statusCode`），原生面仍走探活；forming→final 验透传顺序与按 ts 归并，服务端替换不在 SDK 面。
DONE: tsc 0、目标 92/92、全量 113/113（0 fail / 0 skipped）全绿，先红后绿已实测记录。
