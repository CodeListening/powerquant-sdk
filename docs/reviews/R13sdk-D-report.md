# R13sdk-D 报告（§D 5 控制 + 6 ack，Python/TS）

2026-12-30。仅写白名单 6 文件+本报告+`scratch/R13sdk-D-progress.md`；未碰桌面/models/其他测试/ops，未 git 写/外网，未放松校验或删断言。

## 实现
**5 控制**：`protocol.py: channel_source_key/control_envelope` 与 `protocol.ts: channelSourceKey/parseChannelControl` 对齐桌面 `cache::source_key`（剥 `md:`、`stock1..4`→长名且保留 label、活跃裸类型补 default、旧 `pq/ctp` 别名映射）。仅原始 JSON 严验：`seq` 显式数字 0（PY int 非 bool 且键在；TS `===0`）、`replay===true`、`data` 非数组对象、两合法码、topic 后缀与 `data.channel` 归一同源且等于本 socket 已确认源。`hq.channel:*` 一律吞掉：坏/异源零 seq/replay/回调/一致态/silent 变化，普通事件不变。确认源在订阅成功 ack 同步前缀更新（优先 ack `data.channel`，否则请求 channel）；拒绝保旧；新 socket/断线/close/退空清确认；仅订单主题无确认源。

**6 ack**：PY ack 不摘 `_pending`（`_consumed_acks` 拒重复），hook 同步跑确认意图/gap/replay 前缀，慢 `_resync_session` 移入 `_ack_calibrations` 受跟踪任务，读泵立即续读；pending 留至唯一赢家（完成/超时/取消/关闭/1008）由 `_ws_request` `finally` 与 `_fail_pending(_exc)` 清项并 cancel 任务，`_finish_ack` 写回前核 pending 所有权+同 socket+`not fut.done()`（无 `InvalidStateError`）；1008 原 GateDenied 分类与停重连不变。TS `ackConsumed` 拒重复、pending+timer 留至唯一赢家，`onAck` 同步跑前缀；完成仅当 `isCurrent()`（同 pending 项+同 socket+未关闭）才摘项撤 timer 结清，超时/1008/close 先删 pending 使迟到忽略；`_resyncImpl` 回调与写回前核 `isCurrent`（零迟到回写、只结清一次、1008 立即结清）。

## 先红后绿
- 先红：PY 新/扩 2 项旧码 `2 failed`（错源生效+校准中 pending 已被摘）；TS 同 2 项旧码 `0 pass / 2 fail`。
- `control_before_market_filter`：裸/短/长/旧别名正控、异 label、异 `data.channel`、仅订单无源、拒换源保旧、退空清确认、漏 seq/`"0"`/`true` seq、数字/字符串 replay、未知码负控，均以随后业务帧证明已消费且零副作用。
- `ack_calibration_timeout_or_1008_keeps_frame_pump`：屏障确认 funds REST 阻塞；超时胜与 1008 胜各一次、只结清一次、pending 零、迟到零回写；超时后同 socket 业务帧/ping/新订阅继续；1008 后旧帧不进回调；原紧邻 replay/live 保序回归保留并通过。

## 验收（SDK 根）
- PY：`PYTHONPATH=python/src`，`C:/Users/jerri/AppData/Local/Programs/Python/Python312/python.exe -B -m pytest -p no:cacheprovider -q python/tests/test_r13_gaps.py python/tests/test_protocol.py` → **33/33 passed**（exit 0，基线 32）。
- 加跑 PY `test_client_mock.py` → **83/83 passed**（与 `test_silent_session.py` 合跑 83P/3F，3 败全在后者）。
- TS：`cd ts; npx --no-install tsc -p tsconfig.test.json` → **exit 0**。
- TS：`node --test dist-test/tests/r13_gaps.test.js` → **17/17 passed**（基线 16）。
- TS：`npm test --prefix ts` → **114/116 passed，2 failed**（未全绿）。

## 唯一阻塞
TS 2 败全在非白名单 `ts/tests/silent_session.test.ts:87-91,121-124`（PY 非验收 `test_silent_session.py` 3 败同理）：测试 `connect(["order:*"])`（无 channel）后投 `hq.channel:ctp` 并断言 `silent===true`，与 §D「匹配已确认源」「仅订单主连接无源」互斥，同一行为不可既拒又收。按纪律未改该测试/未放松校验。须总控裁决：放行改 `silent_session` 为真实订行情确认源，或豁免该全量门。

BLOCKED: TS 全量 114/116（仅非白名单 silent_session 与无确认源规则互斥且禁改）；PY 指定 33/33、tsc 0、TS r13 17/17 全绿。
