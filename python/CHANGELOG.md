# powerquant CHANGELOG

版本政策：SemVer；破坏性变更须升 major 或按契约 `v2` 同步，弃用别名至少保留 1 个 minor。

## 0.5.0

### kline range 查询（同步桌面端）
- `PQClient.kline` 新签名：`kline(symbol, period="M1", limit=100, source=None, *,
  begin_date=None, end_date=None, count=None)`；wire 改发 `limit`（删 `count`）
  并按需透传 `begin_date`/`end_date`（epoch ms，半开 `[begin, end)`）。
- `limit` 缺省仍发 `limit=100`（旧缺省行为不变）；`limit=None` 省略该键（不截断）；
  正整数校验、`begin_date`/`end_date` 非负整数且 `begin <= end`（bool 不算整数），
  违规本地抛 `ValueError`。
- `count` 为**弃用别名**（保留 ≥1 个 minor，见版本政策）：未显式传 `limit` 时映射为
  `limit` 发送（旧位置调用 `kline(sym, period, count)` 语义不变）；`count` 与 `limit`
  显式同传抛 `ValueError`。
- 应答新形：`actual_begin_ts`/`actual_end_ts`（data 与 meta 双份，空为 `null`），删除
  `count_requested`/`count_returned`/`meta.coverage`；空结果改为 `ok` 空页
  （`bars: []`，`actual_begin_ts`/`actual_end_ts` 为 `null`），不再抛 `empty`。
- 文档（`docs/api.md`、`docs/guide.md`、`docs/01-行情订阅策略.md`、README、OpenAPI）
  同步新口径；单测覆盖缺省 limit、位置参、count 别名、同传拒、begin/end 透传、
  非法参数拒、`limit=None` 省略键；`mock_server` 的 `/api/v1/kline` 应答补
  `actual_begin_ts`/`actual_end_ts` 与 `meta{gaps,actual_*}`。

## 0.4.0（BREAKING）

### Topic 硬切（破坏性）
- 交易/账户四类事件 topic 改为**单段 head、无 asset 前缀**：`order:<symbol>` /
  `trade:<symbol>` / `position:<account>` / `account:<account>`（通配订阅形
  `order:*` / `trade:*` / `position:*` / `account:*`）；`*` 只允许订阅面最后一段
  整段，交易类 rest 恰 1 段（无 period）。
- 旧形带 asset 前缀（`{asset}.order:...` / `{asset}.trade:...` /
  `{asset}.position:...` / `{asset}.account:...`）一律拒收：`validate_topic` /
  `validate_pattern` 本地抛 `ValueError`（文案点明交易类须无 asset 前缀）；
  `fut.*` 通配不再罩住交易事件。
- `Strategy.topics` 缺省、全部示例与公开文档统一新形（`order:*` / `trade:*` /
  `position:*` / `account:*`）；`Event.kind` / `Event.symbol` 对无 asset 前缀
  head 正确解析。
- 公开契约同步：`docs/contract.md` §3.14、`docs/strategy-api/README.md`、
  `docs/topics.md` 与 `schema/envelope.event.json` / `schema/subscribe.params.json` /
  `schema/order.json`。

### Token 管理
- 新增 `PQClient.delete_token(id)`（命令 `token_delete`，admin 级）：物理删除
  token，不留墓碑、id 可复用；保留行/保护行拒。
- 与 `revoke_token(id)`（命令 `token_revoke`，撤销并留墓碑、墓碑期间 id 不复用）
  语义区分，文档与权限口径同步（`docs/strategy-api/README.md`、`docs/api.md`、
  `docs/guide.md`）。

### 文档 / 示例 / 测试
- README、`docs/api.md`、`docs/guide.md` 等公开文档同步 0.4.0 版本、topic 新形与
  `delete_token` 说明；补充幂等注册表 `idem_state.json` 重启恢复与损坏/
  版本未知 fail-closed 口径。
- `tests/test_docs_examples.py` 版本断言改为 0.4.0，CHANGELOG 检查覆盖 0.4.0 与
  0.3.0；`tests/test_protocol.py` / `tests/test_client_mock.py` 覆盖新 topic 执法与
  token 管理命令。

## 0.3.0（BREAKING）

### 身份与鉴权（破坏性）
- **身份 = token id**：删除 `strategy_id` / `instance_id` 字段、类属性与 hello 自报；
  订单 `source` 由服务端按握手验签 token 归因为 `strategy:<token-id>`（旧
  `strategy:<id>@<hash8>` 仅服务端只读兼容，SDK 永不生成）。`Strategy.strategy_id`
  删除；`Strategy.instance_id` → `session`；`Strategy` 新增 `filter`。
- `ClientConfig`：删 `strategy_id` / `instance_id`，新增 `session`（缺省自动生成
  `pq-<8hex>`，连接实例内稳定，兼作幂等键前缀）。
- `hello` 参数只发 `md_source`（插件 `manifest` 保留在协议构造器
  `build_hello_params`；SDK 客户端不发送 `strategy_id` / `instance_id`）；hello
  应答不再回显身份字段。
- WS 鉴权改为握手子协议 `Sec-WebSocket-Protocol: pq.v1,
  pq-token.<base64url(token)>`（`websockets` `subprotocols` 参数）；**彻底删除
  `?token=` 与 WS 握手头**；`protocol.ws_subprotocols(token)` 单一构造。
- REST 请求恒带 `Authorization: Bearer <token>`（GET 与 POST /api/v1/cmd 同一套）。
- 鉴权恒开（无 loopback 免鉴权口径）；`unauthorized` / `forbidden` 语义保持
  `GateDenied`。

### 订阅过滤与命令面
- `PQClient.subscribe(topics, filter=None)` / `start(topics, filter=None)`：
  `filter{account?, asset?, kind?}` 字符串数组，字段内 OR、字段间 AND；省略字段 =
  不约束；空数组 / 未知键 / asset/kind 词表外本地 `ValueError`（fail-closed）。
  filter 为 **pre-seq 会话级配置**，变更须重订阅（触发 `full_resync`）；重连由
  `subscribe.session + last_seq + 当前 filter` 续传。
- `protocol.py` 新增 `build_hello_params` / `build_subscribe_params` /
  `validate_filter` / `ws_subprotocols`（构造单一落点）。
- 新增 admin 级 token 管理方法：`create_token(id, *, name, permission, token)` /
  `get_tokens()` / `update_token(id, *, name, permission, token)` /
  `get_token_secret(id)`（命令 `token_secret_get`，唯一明文出声面）/
  `revoke_token(id)`；`permission` 词表 `readonly` / `trade` / `admin`（新建缺省
  `readonly`）。
- 幂等键生成器 `ClientOrderIdGenerator(session)`：前缀从 strategy_id 改 session，
  键形状 `<session>/<yyyymmdd>/<rand6>/<seq:04d>` 不变。

### 文档 / 示例 / 测试
- README、`docs/api.md`、`docs/guide.md`、`docs/01-*`、`docs/02-*`、全部
  `examples/*.py` 同步新契约（`two_strategies_demo.py` 改为 token id 归因）。
- `tests/mock_server.py`：按 WS 子协议取 token 验签（缺失/非法 401）、校验 REST
  Bearer、实现 token 管理命令与 admin 权限；`test_protocol` / `test_client_mock` /
  `test_strategy_lifecycle` / `test_sdk_sync` / `test_docs_examples` 全量同步，
  新增 filter / token 命令 / 子协议 / 重连续传协议测试。

## 0.2.0

### 契约 / 传输（REST-first）
- 全部命令（`place_order` / `cancel_order` / 查询）默认走 REST `POST /api/v1/cmd`；
  WS 只保留 `hello` / `subscribe` / `unsubscribe` / `ping` + 事件接收与补发。
- `PQClient.request(cmd, params, *, transport="rest"|"ws")`：缺省 `rest`；
  `ws` 仅合法于 hello/subscribe/unsubscribe/ping，其余命令本地抛
  `CommandError`（不发网络）。
- 新增 `PQClient.subscribe(topics)` / `unsubscribe(topics=None)`（内部 WS）。

### 资金安全修复
- 对账 `_reconcile` 使用真实下单 `account`（此前误用幂等键 session 前缀，永远查错账户）。
- `PlaceReceipt` 增原单参数（`account/inst/direction/offset/order_type/price/volume`）；
  `retry_place_order(receipt, **overrides)` 无 overrides 完整还原原单，空默认不再产生非法单。
- 幂等键格式改为 `<prefix>/<yyyymmdd>/<rand6>/<seq:04d>`（rand6 每生成器实例随机），
  跨进程/重启同日首键不再撞键。
- `resync` 三路（accounts/positions/orders）任一失败 → `consistent=False` 且禁止下单，
  `on_resync` 载荷带 `partial/failed/errors`；不再 `suppress` 吞失败。
- 启动序改为 hello → subscribe → REST 快照校准 → 成功才置 `consistent=True`。
- `place_order` 本地 `request_timeout` / 传输异常进入分歧窗口按键对账（仍未知抛
  `UnknownOutcome`）；`close()` 失败全部在途请求（含 REST 在途协程），不悬挂。

### 错误层次
- 新增 `CommandError(code, message, cmd=None)` 基类；`PlaceOrderError` 降为订单专用子类
  （保留 `client_order_id`）；`GateDenied` 继承 `CommandError` 并补齐 `.message`/`.code`。
- `__all__` 补齐 `CommandError`/`GateDenied`/`ClientConfig`/`PlaceReceipt`/`parse_frame`/`PERIODS`。

### 生命周期 / 健壮性
- `Strategy.run` `try/finally` 保证异常/Ctrl-C 也执行 `on_stop` + `client.close`；
  回调内 `stop()` 不再自等 5s；启动未一致时不抢跑 `on_start`。
- raw 事件回调异常记日志（含回调标识与异常）并继续泵；`parse_frame` 畸形帧记日志丢弃不崩泵。
- `rest_cmd` `req_id` 每次唯一。
- `ping_timeout` 接线：入站帧静默超过阈值判死重连（`0` 关闭，缺省 30s）。

### 接口补齐
- 新增 `unsubscribe`、`get_trades`、`get_position_details`、`get_account_instruments`、
  `get_order(order_id)`、`PERIODS`（canonical 14 档周期常量）、市价单
  （`order_type="market"` + `price=None` → 线缆 0.0）、`close_position(account, inst, volume=None)`、
  `flatten_all()`（Beta）。
- `py.typed` 类型标记；`Strategy.place_order/retry` 返回注解补全；`rest_get(path, params=None)` 文档签名对齐。

### 文档 / 测试 / 门禁
- README 5 分钟示例修正（`.wait()` 不存在）；`examples/readonly_gate.py` 异常类型对齐
  （REST 403 → `GateDenied`）；SDK 文档同步键格式/通道分工/错误层次；新增本 CHANGELOG。
- 测试不再依赖 `pytest-asyncio`（conftest 直接跑协程用例，消除 `asyncio_mode` 未知配置警告）；
  仓库门禁新增 SDK pytest 步骤。
