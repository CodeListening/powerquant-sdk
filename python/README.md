# powerquant — PowerQuant 策略 SDK（Python）

PowerQuant 桌面端的官方 Python 策略库：把**连接、鉴权、订阅、断线恢复、幂等
下单**的范式规定好，策略代码只写逻辑。

- 契约正本：仓库 `docs/strategy-api/`（OpenAPI / AsyncAPI / JSON Schema / 词典）
- 人类可读稿：仓库 `docs/contract.md`
- 服务端：PowerQuant 桌面端（`ws://127.0.0.1:9600/ws` + `/api/v1/*`）

0.2.0 起通道分工：**命令（下单/撤单/查询）默认走 REST `POST /api/v1/cmd`（GET 查询
走 `/api/v1/*`）**；WS 只保留 hello / subscribe / unsubscribe / ping + 事件接收与补发。

> **0.4.0 BREAKING**：交易/账户 topic 去 asset 前缀——`order:<symbol>` / `trade:<symbol>` /
> `position:<account>` / `account:<account>`（通配 `order:*` / `trade:*` / `position:*` /
> `account:*`）；旧形 `{asset}.order:...` 等拒收，`fut.*` 通配不再罩住交易事件。新增
> `delete_token(id)`（命令 `token_delete`，admin 级；物理删除、不留墓碑、id 可复用），与
> `revoke_token(id)`（撤销并留墓碑）区分。旧代码请按 `CHANGELOG.md` 与
> [`../docs/versioning.md`](../docs/versioning.md) 迁移。
>
> **0.3.0（历史 BREAKING）**：身份 = **token id**（订单 `source = strategy:<token-id>`）；
> `ClientConfig` / `Strategy` 删除 `strategy_id` / `instance_id`，改用 `session`
> （缺省自动生成）；`hello` 只发 `md_source`；WS 鉴权改子协议
> `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`（删除 `?token=`）；
> REST 恒带 `Authorization: Bearer <token>`；新增 `subscribe(filter=...)` 与 token
> 管理方法（`token_secret_get` 对应 `get_token_secret`）。

## 安装

```bash
# 开发态安装（在 python/ 目录执行）：
pip install -e ".[dev]"
# 或安装源码包（从 Release / 官网下载）：
pip install powerquant-<版本>.tar.gz
```

> PyPI 上架暂缓（观望中）：未来上架后包名已定 `powerquant`，届时
> `pip install powerquant` 即可；当前请从 Release 附件或官网获取源码包。

依赖仅 `websockets` + `httpx`（Python ≥ 3.10）。

## 升级不兼容说明（0.3.0 → 0.4.0）

- 交易/账户 topic 去 asset 前缀：`order:<symbol>` / `trade:<symbol>` / `position:<account>` / `account:<account>`
  （通配 `order:*` / `trade:*` / `position:*` / `account:*`）；旧形 `{asset}.order:...` 等拒收。
- 新增 `delete_token(id)`（`token_delete`，物理删除、不留墓碑、id 可复用）；`revoke_token(id)`（撤销留墓碑）语义不变。
- 服务端幂等注册表镜像 `idem_state.json`：重启自动恢复；损坏/版本未知 fail-closed。
- 完整迁移见 [`../docs/versioning.md`](../docs/versioning.md) 与 `CHANGELOG.md`。

## 5 分钟上手

```python
import asyncio
from powerquant import Strategy


class MaCross(Strategy):
    session = "ma-cross/i-01"           # 会话/续传基线（缺省自动生成；非身份）
    topics = ["fut.tick:rb2705.SHFE", "order:*", "trade:*",
              "position:*", "account:*"]
    # 可选：pre-seq 订阅过滤（字段内 OR、字段间 AND；省略 = 不约束）
    filter = {"account": ["你的账户名"]}

    async def on_tick(self, tick):
        # 事件回调不会因不一致态暂停；下单由 SDK 一致性守卫拦截
        if not self.consistent:
            return
        receipt = await self.place_order(
            account="你的账户名", inst="rb2705.SHFE",
            direction="buy", offset="open", order_type="gfd",
            price=tick["last"] - 5, volume=1,
        )
        print("受理:", receipt.order_ref, receipt.state)   # 受理 ≠ 成交

    async def on_order(self, order):
        print("订单回报:", order["status"], order.get("client_order_id"), order.get("source"))

    async def on_trade(self, trade):
        print("成交:", trade["price"], trade["volume"])


async def main():
    # REST 自动带 Authorization: Bearer，WS 自动走子协议鉴权
    await MaCross().run("ws://127.0.0.1:9600/ws", token="pq_xxx")


if __name__ == "__main__":
    asyncio.run(main())
```

服务端侧：API 服务页创建 token（`readonly` / `trade` / `admin`，新建缺省
`readonly`）。**身份由 token id 承载**：该 token 下的订单 `source` 恒为
`strategy:<token-id>`（不再有凭证绑定 `strategy_id` 的口径；归因只认 token id）。
全部 API 面（含 `127.0.0.1`）一律鉴权：REST 走 `Authorization: Bearer`，WS 走握手
子协议 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>`。token 管理
（`create_token` / `get_tokens` / `update_token` / `get_token_secret` /
`revoke_token` / `delete_token`）需 admin 级 token。

## SDK 替你管好的事（断线纪律写进行为，不只写在文档）

| 事项 | SDK 行为 |
|---|---|
| 身份 / 鉴权 | 身份=token id（`source=strategy:<token-id>`）；REST 恒带 `Authorization: Bearer`；WS 手报 `Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>` |
| 会话 | 重连自动 `hello`（只带 `md_source`，不声明身份）；`subscribe.session` 缺省自动生成、连接实例内稳定 |
| 订阅续传 | 自动 `subscribe(topics, session, last_seq[, filter])`；seq 基线跨重连续传 |
| 订阅过滤 | `subscribe(filter=...)` / `Strategy.filter = {account?, asset?, kind?}`：字段内 OR、字段间 AND；pre-seq（被滤帧不耗 seq），切换 filter 须重订阅并触发 `full_resync` |
| `gap.advice=replay` | 进入**不一致态**（`strategy.consistent == False`），吞完补发帧（`replay=true`）才恢复 |
| `gap.advice=full_resync` | 不一致态 → REST 快照（accounts/positions/orders）→ `on_resync` 校准 → 三路全成才恢复 |
| 一致性守卫 | 不一致态（含启动校准失败）调用 `place_order` 直接拒 `InconsistentStateError` |
| 幂等下单 | `client_order_id` 自动生成 `<session>/<yyyymmdd>/<rand6>/<seq:04d>`（session 中 `/` 洗为 `_`；rand6 跨重启防撞键）；同键重试只产生一笔柜台单（`deduped=true` 出声）；服务端幂等注册表镜像 `idem_state.json` 重启自动恢复，损坏/版本未知 fail-closed |
| 分歧窗口 | 应答 `timeout/unreachable` 或本地请求超时/传输异常 → 自动按键查询对账（真实账户）；确认受理返回 `reconciled=True`；仍未知抛 `UnknownOutcome`——**绝不自动补发第二笔** |
| 风控语义 | 拒单抛 `PlaceOrderError(code="risk_rejected")`，message 保留 `[gate] reason` 形态 |
| 错误层次 | `CommandError` 基类（通用命令失败）；`PlaceOrderError` 订单专用；`GateDenied` REST 401/403 |
| 心跳 | 服务端心跳帧自动忽略并刷新静默计时；入站帧静默超过 `ping_timeout` 判死重连（`0` 关闭，缺省 30s） |
| 行情选源 | 策略类属性 `md_source`（缺省不带 → 服务端设置默认；显式 `auto`/`local`/`official`，非法值连接前拒）；`client.kline(..., limit=100, source=..., begin_date=..., end_date=...)` 透传历史查询参数（`limit=None` 省略键不截断；`count` 为弃用别名，与 `limit` 同传 `ValueError`；空结果 `ok` 空页 `bars: []`）；bar 的 `extra.src`（`local`/`seed`/`server`）原样透传 |
| Token 管理（admin） | `client.create_token(id, name=..., permission=..., token=...)` / `get_tokens()` / `update_token(id, ...)` / `get_token_secret(id)`（明文唯一出声面，命令 `token_secret_get`）/ `revoke_token(id)` / `delete_token(id)`（物理删除、不留墓碑、id 可复用） |

## 交易自动登录后的常态

PowerQuant 桌面端完成交易自动登录后，策略进程这样完成自动化交易闭环：

1. `subscribe` 行情 + 订单/成交/持仓/资金事件（SDK 自动）；
2. `on_tick / on_bar` 里出信号 → `place_order`（幂等键 + 服务端风控全闸）；
3. `on_order / on_trade` 跟踪终态（订单状态机：`submitted → reported → filled/cancelled/...`）；
4. 断网/重启 → SDK 自动重连续传，缺口补完或重同步校准后才继续下单。

更多范式（生命周期、回调表、错误处理、示例目录）见 `docs/guide.md`；
逐个 API 见 `docs/api.md`。版本变更见 `CHANGELOG.md`。

公开仓根文档（在公开仓内按相对路径可达）：

- `../docs/quickstart.md` — 从装桌面端到跑通第一个策略；
- `../docs/topics.md` — 事件 topic 词表、周期词表与订阅过滤；
- `../docs/architecture.md` — 架构正本（生命周期 / 幂等 / 断线恢复三章）；
- `../docs/troubleshooting.md` — 常见错误码与排查；
- `../docs/versioning.md` — 版本与兼容政策；
- `../docs/contract.md` — 交易契约（人类可读稿）。

**开发用户文档（一）：行情订阅与打印策略**（只读、不下单、含实测验证记录）
见 `docs/01-行情订阅策略.md`，配套可运行范例 `examples/tick_printer.py`（仅 20 行）。
这是写第一个策略的骨架模板，也是后续交易策略的起点。

**开发用户文档（二）：Bar 订阅、合成规则与 on_bar 调用语义**（远程只提供 M1，
订阅周期由框架本地合成；启动拉取时序、桶对齐/合成公式、forming 与 final 两态、
完整性标记、D1 交易日规则）
见 `docs/02-Bar合成与订阅规则.md`。

## 测试

```bash
cd python
python -m venv .venv
# Windows:
.venv/Scripts/python -m pip install -e ".[dev]"
.venv/Scripts/python -m pytest tests -q
# macOS / Linux:
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest tests -q
```

`tests/test_schema_contract.py` 会读公开仓 `docs/strategy-api/schema/` 校验
SDK 构造帧——契约规范与 SDK 实现**同源受检**。
`tests/mock_server.py` 按 WS 子协议（`pq-token.<base64url>`）取 token 验签，并校验
REST `Authorization: Bearer` 与 token 管理命令权限（admin）。
