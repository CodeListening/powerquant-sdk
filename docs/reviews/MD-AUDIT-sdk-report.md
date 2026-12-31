# ARCH-P01-C2 SDK 契约同步 + 六通道体检 SDK 缺陷（P2-14 / P2-15）收口报告

- 工作树：`D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01`（分支 `wp/ARCH-P01`，保留 C1 轮全部未提交改动）
- 桌面参照（只读未改）：`D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01`
- 体检报告（只读）：`D:/Projects/pq/dev/powerquant-desktop/行情六通道体检报告_2026-12-29.md`（P2-14、P2-15）
- 约束遵守：未 commit/push、未做真实网络/实盘连接、未改桌面端文件、未使用子代理；上一轮未提交改动原样保留。

## 1. 契约同步（任务 1）

- 差异核对：`diff` 显示两仓 `docs/strategy-api/openapi.yaml` 差异全部位于 `/api/v1/discover`（paths 两处）与 `/api/v1/cmd` 的 `description: |` 文本块内（`discover` 短三段 `id`、`latency_ms` TCP RTT 与 `last_data_ts` 行情时间戳语义、`trading_rules` 与 `trade_types[]` 细化、`place_order` 按 `trading_rules` 校验与账户读租约、`md_channel_add/update` `registered` 与失败审计说明、`get_channel_caps` additive `requires_login`/`status`），无 YAML 结构键差异。
- 处理：将桌面 `docs/strategy-api/openapi.yaml` 原样复制覆盖 SDK 对应文件（`cp` 字节级复制）。复制后 `cmp` 确认两文件逐字节相同（`BYTE_IDENTICAL`），SDK 侧无额外独立差异需要说明。
- SDK DTO 兼容性核对：新版 description 提到 `discover` `channels[]` 行 additive 含 `domains[]`/`assets[]`、`get_channel_caps` 行 additive `requires_login`/`status`，均不改变 `validate_discover`/`parseDiscover` 既有必填校验（校验器只查既有必填键，忽略 additive 新键），无需改模型。
- 契约检查命令与结果：
  ```powershell
  cd D:/Projects/pq/dev/powerquant-sdk-wt/ARCH-P01
  python ops/check_desktop_contract.py D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01
  ```
  输出 `matched 14 contract files`，退出码 `0`。

## 2. P2-14 修复（`python/src/powerquant/client.py`）

1. **正常 `close()` 不再刷断连告警**：`_supervise` 的 `except CommandError` 与 `except Exception` 两个分支最前面均先判断 `if self._closing or not self._running: return`，再进入 `malformed` 致命错误判定或 `log.warning("连接中断…后重连")`。关闭 socket 引发的异常直接退出监督任务，不重连、不告警。
2. **`connect(topics=None)` / `connect([])` 只建会话不发空订阅**：
   - `connect` 签名改为 `topics: list[str] | None = None`（参数名与顺序不变，`test_docs_examples.py` 的签名检查通过；保留 `connect(["order:*"])` 位置参数用法），内部传 `list(topics or [])` 给 `_select_subscription`。
   - `_connect_once` 完成 `hello`、置 `connected=True` 后：`self.topics` 非空才 `_do_subscribe(on_connect=True)`；为空则跳过 `subscribe` 并 `_set_consistent(True)` 后置 `_ready=True`。因此不会触发服务端 `malformed: topics 不能为空`，也不会进入 `_supervise` 的订阅致命错误分支。
   - 空订阅状态下断线仍由 `_supervise` 重连（重连同样跳过空 `subscribe`）；之后调用 `subscribe(topics)` 写入 `self.topics` 并立即建流，后续断线自动续传该订阅。

## 3. P2-15 易用性收口（文档/docstring 优先，未加 ISO 解析）

- **`empty` vs `unsupported` 异常层级说明**（核验 `python/src/powerquant/errors.py` 与 `ts/src/errors.ts`）：两端 `UnsupportedFeature(Error)` 都继承自 `CommandError`。零数据（如 `get_bars`/`get_snapshots` 无数据）服务端回 `empty`，抛 `CommandError(code="empty")`（不是 `bars=[]` 正常返回），不是 `UnsupportedFeature`；只捕获 `UnsupportedFeature(Error)` 会漏掉 `empty`。文档统一建议捕获 `CommandError` 按 `code` 分支。
- **epoch 毫秒整数示例**：`begin_date=1796083200000`（2026-12-01 00:00:00 UTC）、`end_date=1798502400000`（2026-12-29 00:00:00 UTC，数值经 Python `datetime` 实测换算），明确只收非负整数（Python 传字符串抛 `ValueError`，TS 抛 `PQError`），不新增 ISO 字符串/时区隐式解析。
- **未连接先 `subscribe`（Python）**：`subscribe()` 在 `_select_subscription` 前检查 `self._ws is None`，提前抛 `ConnectionError("WS 未连接：请先 await connect(...) 建会话后再 subscribe")`——保留原 `ConnectionError` 类型与 `WS 未连接` 文案前缀，且避免原实现先改 `self.topics` 再失败的脏状态。docstring 与文档写明正确顺序：`await connect()` 或 `await connect([...])` 后再 `subscribe(...)`。
- 落点文件：`python/src/powerquant/client.py`（`connect`/`subscribe`/`get_bars`/`get_instruments` docstring）、根 `README.md`、`python/README.md`、`python/docs/api.md`、`ts/README.md`（提醒块放在表格结束之后，未打断表格）。

## 4. 测试与验证（真实命令与数字）

### Python
- 新增测试 `python/tests/test_client_mock.py::test_connect_without_topics_and_close_without_reconnect_warning`（1 个新用例），覆盖：
  - 未连接 `subscribe` 抛 `ConnectionError` 且 `client.topics` 不被改动；
  - 正常 `connect(["order:*"])` 后 `close()` 无 `WARNING` 级 `连接中断` 告警；
  - `connect()`（默认 None）后 WS `connected=True`、监督任务存活、零 `subscribe` 帧发出、REST 查询可用、服务端断连后监督循环仍自动重连（`hello` 次数增加、`subscribe` 仍为 0）且随后 `subscribe` 成功、最终 `close()` 无重连告警且 `_running=False`；
  - `connect([], resync_on_start=False)` 同样不发 `subscribe` 且干净关闭。
- 全量命令（工作目录 `python/`）：
  ```bash
  PYTHONPATH=src "C:/Users/jerri/AppData/Local/Programs/Python/Python312/python.exe" -m pytest -q
  ```
  结果：**`129 passed in 178.59s`**（原 128 + 新增 1，全过）。
- 最终 `api.md` 编辑后复跑文档/契约守卫：`pytest tests/test_docs_examples.py tests/test_dto_parity.py -q` → `14 passed in 0.86s`。

### TypeScript
- 命令（工作目录 `ts/`）：`npm test`
- 结果：**`tests 84, pass 84, fail 0, skipped 0, cancelled 0, todo 0`**（`duration_ms` 3347.0352ms）。TS 代码未改动。

### 跨仓契约
- 命令：`python ops/check_desktop_contract.py D:/Projects/pq/dev/powerquant-desktop-wt/ARCH-P01`
- 结果：`matched 14 contract files`，`EXIT=0`。

## 5. 残余风险

1. `connect()` 空 topics 下 `consistent` 直接置 `True`（无业务流可校准，不触发 REST 账户快照）；若调用方随后 `subscribe` 行情，仍需按既有 `_do_subscribe(on_connect=False)` 与 `gap.advice` 规则处理一致性（`filter` 变更照旧触发 `full_resync`）。
2. `connect([])` 后若用户在 `subscribe` 里再次显式传 `[]`，仍会向服务端发送空 `topics` 并收到 `malformed` 拒绝——本次只保证 `connect` 不主动发空 `subscribe`，未改变 `subscribe` 的既有线缆语义。
3. 未对真实桌面端实测 `close()` 日志与 `connect([])` 握手（全部基于 MockPQServer 验证；真实服务端 `topics 不能为空` 的路径已通过「不发空 subscribe」在客户端侧规避）。TS `connect([])` 行为不在 P2-14 范围内，未改动。
