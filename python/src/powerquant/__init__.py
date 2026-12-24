"""powerquant —— PowerQuant Strategy SDK。

连接 / 订阅 / 幂等下单 / 断线恢复的官方范式层（0.5.0）：
- :class:`PQClient` —— REST 命令 + WS 事件流客户端（0.2.0 起 REST-first）
  0.3.0 BREAKING：身份=token id；WS 子协议鉴权；REST 恒带 Bearer；hello 只发
  md_source；subscribe 支持 filter；新增 token 管理方法（admin）。
  0.4.0 BREAKING：交易/账户 topic 去 asset 前缀（order:*/trade:*/position:*/account:*）；
  新增 delete_token（token_delete，admin）。
  0.5.0：kline 改 range 查询（limit/begin_date/end_date；count 弃用别名保留 ≥1 minor）；
  空结果返回 ok 空页（bars: []，actual_end_ts: null），不再抛 empty。

  * 命令（下单/撤单/查询/token 管理）默认走 REST ``POST /api/v1/cmd``；WS 只保留
    hello / subscribe / unsubscribe / ping + 事件接收与补发。
  * 断线纪律写进 SDK 行为，不只写在文档：
    补发期间 :attr:`PQClient.consistent` False；full_resync / 校准失败保持
    不一致态；一致前下单被拒。

契约正本：``docs/strategy-api/``（OpenAPI/AsyncAPI/JSON Schema/词典）；
人类可读稿：``docs/contract.md``。
"""

from .errors import (
    CommandError,
    GateDenied,
    InconsistentStateError,
    PlaceOrderError,
    PQError,
    UnknownOutcome,
)
from .protocol import (
    ENVELOPE_VERSION,
    ERROR_CODES,
    PERIODS,
    TOPIC_ASSETS,
    TOPIC_KINDS,
    Event,
    Req,
    Rsp,
    build_hello_params,
    build_subscribe_params,
    parse_frame,
    validate_filter,
    validate_pattern,
    validate_topic,
    ws_subprotocols,
)
from .client import ClientConfig, PlaceReceipt, PQClient
from .idempotency import ClientOrderIdGenerator
from .strategy import Strategy

__all__ = [
    "ENVELOPE_VERSION",
    "ERROR_CODES",
    "PERIODS",
    "TOPIC_ASSETS",
    "TOPIC_KINDS",
    "ClientConfig",
    "ClientOrderIdGenerator",
    "CommandError",
    "Event",
    "GateDenied",
    "InconsistentStateError",
    "PQClient",
    "PQError",
    "PlaceOrderError",
    "PlaceReceipt",
    "Req",
    "Rsp",
    "Strategy",
    "UnknownOutcome",
    "build_hello_params",
    "build_subscribe_params",
    "parse_frame",
    "validate_filter",
    "validate_pattern",
    "validate_topic",
    "ws_subprotocols",
]

__version__ = "0.5.0"
