"""powerquant —— PowerQuant Strategy SDK。

连接 / 订阅 / 幂等下单 / 断线恢复的官方范式层（0.5.0）：
- :class:`PQClient` —— REST 命令 + WS 事件流客户端（0.2.0 起 REST-first）
  0.3.0 BREAKING：身份=token id；WS 子协议鉴权；REST 恒带 Bearer；subscribe 支持 filter。
  0.4.0 BREAKING：交易/账户 topic 去 asset 前缀（order:*/trade:*/position:*/account:*）。
  0.5.0：kline 改 range 查询（limit/begin_date/end_date）；
  get_bars 零历史行服务端回 empty（CommandError），其余列表查询合法零行回 ok=true + 空列表。
  0.5.0 (R10)：新增 ``get_md_permission_policy``（13 键 DTO / ``MdPermissionSummary`` 6 键摘要）、
  ``subscription_limit`` 错误码（``SubscriptionLimitError``，容量上限非时间限流）；
  ``GateDenied.reason`` 透出 ``details.reason``（need_login / scope_denied）；
  WS 1008 ``need_login`` 停自动重连；WS 握手失败先 REST 探活归类（401/403 不无限重连）；
  被拒命令不自动重放；历史 ``get_bars`` 只取 final（桌面默认 ``include_forming=false``）。
  0.5.0 (R13)：``get_md_permission_policy`` 严格 DTO（``policy`` 非 null、``pending`` 可空、``source`` 三值、
  容忍 ``qps_burst`` 与未知扩展；查询本身不设 ``md:api`` 门，``scope_denied`` 由行情命令触发）；
  手动 ``subscribe`` 被拒保留原已确认集合、重连只重发已确认集合；已知 WS 握手 401/403 优先于探活失败；
  空 ``topics`` 的 ``connect`` 只发 ``hello``。
  0.6.0 BREAKING：根面只保留客户端/配置/策略、事件信封、canonical DTO 类型与错误判别类；
  低层协议构造器/词表/幂等键生成器与 BarGenerator 退出根导出。
  路由强制显式（W-4）：行情 channel 唯一三段 gateway id，删默认 channel 配置与
  本地补齐；hello.md_source 选源退役（hello 参数只可选带 manifest）。
  历史读切换（W-5）：删 kline/quote 便捷面，改走显式 channel 的 get_bars/get_snapshots；
  get_bars 删 source 参数，零历史行服务端回 empty（CommandError）。
  订单入口与重试（W-6）：单一 place_order（删糖衣/手传票/默认 open 本地补齐，内部自动签票）；
  单一 retry_place_order 只接受 RetryContext（删键-only/overrides/Strategy 转发）；
  删 close_position/flatten_all。
  调用面收敛与 canonical DTO（W-7）：
  - 删公开通用出口 ``request``/``rest_get``/``rest_cmd``；内部传输保留 Bearer 与严格信封校验；
  - 删 SDK token 管理六方法与 ``get_strategies``（桌面 admin/REST 管理面保留）；
  - 低层 ``sync_init``/``sync_confirm`` 私有化（``_sync_init``/``_sync_confirm``）；
  - Python 连接方法 ``start`` 改名 ``connect``（与 TS 统一）；``get_security_list`` 改名
    ``get_instruments``（wire 命令名仍为 ``get_security_list``）；
  - 唯一公开发现入口 ``discover()``（GET ``/api/v1/discover``），缺必填/错型抛
    :class:`ProtocolError`；``code="unsupported"`` 才抛 :class:`UnsupportedFeature`；
  - 账户域查询/撤单/按号查全部强制显式 ``account``（``get_account_instruments`` 另强制 ``channel``
    且返回行数组）；公开 ``resync(account)`` 必填 ``account`` 并返回类型化 ``ResyncResult``。

  * 下单/撤单/查询命令默认走 REST ``POST /api/v1/cmd``；WS 只保留
    hello / subscribe / unsubscribe / ping + 事件接收与补发。
  * 断线纪律写进 SDK 行为，不只写在文档：
    补发期间 :attr:`PQClient.consistent` False；full_resync / 校准失败保持
    不一致态；一致前下单被拒。

契约正本：``docs/strategy-api/``（OpenAPI/AsyncAPI/JSON Schema/词典）；
人类可读稿：``docs/contract.md``。
"""

from .errors import (
    ChannelRequiredError,
    CommandError,
    GateDenied,
    InconsistentStateError,
    PlaceOrderError,
    PlaceOrderInconsistentError,
    ProtocolError,
    PQError,
    SubscriptionLimitError,
    SyncInconsistentError,
    UnknownOutcome,
    UnsupportedFeature,
)
from .protocol import Event, Req, Rsp
from .client import ClientConfig, DiscoverResult, MarketWatch, PlaceReceipt, PQClient, RetryContext
from .models import (
    Account,
    AccountInstrument,
    AccountView,
    AssetClass,
    Bar,
    CallPut,
    Direction,
    DiscoverAccount,
    DiscoverChannel,
    DiscoverPermissions,
    HedgeFlag,
    Instrument,
    MdPermissionPolicy,
    MdPermissionPolicyView,
    MdPermissionSummary,
    Offset,
    Order,
    OrderMirror,
    OrderStatus,
    OrderType,
    Period,
    Position,
    PositionDetail,
    PositionRow,
    PositionSnapshot,
    ResyncResult,
    RowCommission,
    RowMargin,
    SecurityListPage,
    SecurityRow,
    SnapshotSource,
    Tick,
    Trade,
    TradingRules,
)
from .strategy import Strategy

__all__ = [
    "Account",
    "AccountInstrument",
    "AccountView",
    "AssetClass",
    "Bar",
    "CallPut",
    "ChannelRequiredError",
    "ClientConfig",
    "CommandError",
    "Direction",
    "DiscoverAccount",
    "DiscoverChannel",
    "DiscoverPermissions",
    "DiscoverResult",
    "Event",
    "GateDenied",
    "HedgeFlag",
    "InconsistentStateError",
    "Instrument",
    "MarketWatch",
    "MdPermissionPolicy",
    "MdPermissionPolicyView",
    "MdPermissionSummary",
    "Offset",
    "Order",
    "OrderMirror",
    "OrderStatus",
    "OrderType",
    "Period",
    "Position",
    "PositionDetail",
    "PositionRow",
    "PositionSnapshot",
    "ProtocolError",
    "PQClient",
    "PQError",
    "PlaceOrderError",
    "PlaceOrderInconsistentError",
    "PlaceReceipt",
    "Req",
    "ResyncResult",
    "RetryContext",
    "RowCommission",
    "RowMargin",
    "Rsp",
    "SecurityListPage",
    "SecurityRow",
    "SnapshotSource",
    "Strategy",
    "SubscriptionLimitError",
    "SyncInconsistentError",
    "Tick",
    "Trade",
    "TradingRules",
    "UnknownOutcome",
    "UnsupportedFeature",
]

__version__ = "0.5.0"
