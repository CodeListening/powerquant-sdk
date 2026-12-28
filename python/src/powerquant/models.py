"""Canonical 模型与查询/事件 DTO（与桌面 ``crates/model`` 及查询行结构体同键名同形）。

- 纯类型声明（``TypedDict`` / ``Literal``），运行时仍是原 dict，不 reshape、不剥可选键或 ``extra``；
- 兼容 Python 3.10：用 ``total=False`` 基类表达「键可缺席」字段，子类表达「键恒出（值可为 null）」字段；
- 每个 TypedDict 的 ``__required_keys__`` 即 canonical serde 恒出键集合，SDK 用于严格行校验
  （缺必填键即抛 :class:`powerquant.ProtocolError`，绝不静默补 ``0``/``None``/``[]``）。
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

Direction = Literal["buy", "sell"]
Offset = Literal["open", "close", "close_today", "close_yesterday"]
OrderType = Literal["gfd", "fak", "fok", "market"]
OrderStatus = Literal[
    "signal",
    "risk_pass",
    "risk_rejected",
    "submitted",
    "reported",
    "filled",
    "cancelled",
    "rejected",
    "unknown",
]
HedgeFlag = Literal["speculation", "hedge", "arbitrage"]
Period = Literal["M1", "M2", "M3", "M4", "M5", "M10", "M15", "M30", "M45", "H1", "H2", "H3", "H4", "D1"]
AssetClass = Literal["stock", "futures", "index", "fund", "continuous", "options"]
CallPut = Literal["call", "put"]
SnapshotSource = Literal["broker", "computed", "mixed"]
Permission = Literal["readonly", "trade", "admin"]


class _TickOptional(TypedDict, total=False):
    pre_settle: float | None
    pre_close: float | None
    open: float | None
    high: float | None
    low: float | None
    upper_limit: float | None
    lower_limit: float | None
    channel_id: str
    replay: bool
    extra: dict[str, Any]


class Tick(_TickOptional):
    """五档平铺 ``bid_price1`` 等键原样保留，不聚合为 bids/asks。"""

    symbol: str
    ts: int
    last: float
    volume: float
    amount: float | None
    open_interest: float | None
    bid_price1: float | None
    bid_price2: float | None
    bid_price3: float | None
    bid_price4: float | None
    bid_price5: float | None
    ask_price1: float | None
    ask_price2: float | None
    ask_price3: float | None
    ask_price4: float | None
    ask_price5: float | None
    bid_volume1: float | None
    bid_volume2: float | None
    bid_volume3: float | None
    bid_volume4: float | None
    bid_volume5: float | None
    ask_volume1: float | None
    ask_volume2: float | None
    ask_volume3: float | None
    ask_volume4: float | None
    ask_volume5: float | None
    channel: str


class _BarOptional(TypedDict, total=False):
    replay: bool
    extra: dict[str, Any]


class Bar(_BarOptional):
    symbol: str
    period: Period
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float | None
    open_interest: float | None
    channel: str


class _InstrumentOptional(TypedDict, total=False):
    extra: dict[str, Any]
    lot_size: int | None
    board: str | None


# Python 中 class 是保留字，functional TypedDict 直接声明 wire 键 "class"；
# 与 total=False 基类合并后 __required_keys__ / __optional_keys__ 各自精确。
_InstrumentRequired = TypedDict(
    "_InstrumentRequired",
    {
        "symbol": str,
        "name": str,
        "exchange": str,
        "class": AssetClass,
        "price_tick": float | None,
        "multiplier": float | None,
        "expire_date": str | None,
        "strike_price": float | None,
        "call_put": CallPut | None,
        "underlying": str | None,
    },
)


class Instrument(_InstrumentOptional, _InstrumentRequired):
    pass


class _OrderOptional(TypedDict, total=False):
    cause: str | None
    dry_run: bool
    client_order_id: str | None
    sub_account: str | None


class Order(_OrderOptional):
    order_id: str
    order_ref: str
    account: str
    inst: str
    direction: Direction
    offset: Offset
    order_type: OrderType
    price: float
    volume: int
    traded_volume: int
    avg_trade_price: float | None
    status: OrderStatus
    source: str
    channel: str
    ts: int
    updated_ts: int


class _TradeOptional(TypedDict, total=False):
    sub_account: str | None


class Trade(_TradeOptional):
    trade_id: str
    order_id: str
    account: str
    inst: str
    direction: Direction
    offset: Offset
    price: float
    volume: int
    ts: int


class _PositionOptional(TypedDict, total=False):
    open_avg_price: float | None
    pre_settlement_price: float | None
    close_profit: float | None
    close_profit_by_date: float | None
    close_profit_by_trade: float | None
    commission: float | None
    pre_margin: float | None
    exchange_margin: float | None
    frozen_margin: float | None
    open_cost: float | None
    settlement_price: float | None
    trading_day: str | None
    open_volume: int | None
    close_volume: int | None
    open_amount: float | None
    close_amount: float | None
    comb_position: int | None
    comb_long_frozen: int | None
    comb_short_frozen: int | None
    margin_rate_by_money: float | None
    margin_rate_by_volume: float | None
    position_date: int | None
    sellable_qty: int | None
    locked_qty: int | None
    lock_reason: str | None
    cost_price: float | None


class Position(_PositionOptional):
    """模型 ``Position``（model::trade::Position）。"""

    account: str
    inst: str
    direction: Direction | None
    volume: int
    avg_price: float
    today_position: int
    margin: float
    float_profit: float
    yd_position: int
    frozen: int
    hedge: HedgeFlag | None


class _PositionRowOptional(TypedDict, total=False):
    close_amount: float | None
    close_profit: float | None
    close_profit_by_date: float | None
    close_profit_by_trade: float | None
    close_volume: int | None
    commission: float | None
    exchange_margin: float | None
    float_profit_computed: float | None
    frozen_margin: float | None
    hedge: HedgeFlag | None
    open_amount: float | None
    open_avg_price: float | None
    open_cost: float | None
    open_volume: int | None
    pnl_source: str | None
    pre_margin: float | None
    pre_settlement_price: float | None
    settlement_price: float | None
    trading_day: str | None
    sellable_qty: int | None
    locked_qty: int | None
    lock_reason: str | None
    cost_price: float | None


class PositionRow(_PositionRowOptional):
    """查询行 ``PositionRow``（``get_positions`` 与 ``position:*`` payload 内行）。"""

    account: str
    avg_price: float
    direction: Direction
    float_profit: float
    frozen: int
    has_last: bool
    inst: str
    margin: float
    position_model: str
    today_position: int
    volume: int
    yd_position: int


class _SnapshotMetaOptional(TypedDict, total=False):
    as_of: int | None


class _PositionSnapshotRequired(_SnapshotMetaOptional):
    account: str
    positions: list[PositionRow]
    source: SnapshotSource
    stale: bool


class PositionSnapshot(_PositionSnapshotRequired):
    pass


class _PositionDetailOptional(TypedDict, total=False):
    close_volume: int | None
    close_amount: float | None


class PositionDetail(_PositionDetailOptional):
    account: str
    inst: str
    direction: Direction | None
    hedge: HedgeFlag | None
    trade_id: str
    volume: int
    open_price: float
    open_date: str
    trade_type: str
    position_profit_by_date: float
    position_profit_by_trade: float
    close_profit_by_date: float
    close_profit_by_trade: float
    margin: float
    exchange_margin: float
    last_settlement_price: float
    settlement_price: float
    trading_day: str
    comb_inst: str


class _AccountOptional(TypedDict, total=False):
    as_of: int | None
    source: SnapshotSource | None
    session_epoch: int | None


class Account(_AccountOptional):
    """模型 ``Account``（带 ``refreshed_at`` / ``stale``）。"""

    account: str
    trading_day: str
    static_balance: float
    dynamic_balance: float
    available: float
    margin: float
    frozen: float
    commission: float
    close_profit: float
    position_profit: float
    market_value: float
    refreshed_at: str
    stale: bool


class _AccountViewOptional(TypedDict, total=False):
    as_of: int | None
    session_epoch: int | None


class AccountView(_AccountViewOptional):
    """查询 DTO ``AccountView``（``/api/v1/funds``、``get_accounts`` 行；无 ``stale`` 键）。"""

    account: str
    available: float
    close_profit: float
    commission: float
    dynamic_balance: float
    frozen: float
    margin: float
    position_model: str
    position_profit: float
    static_balance: float
    market_value: float
    trading_day: str
    source: SnapshotSource


class RowMargin(TypedDict):
    long_by_money: float | None
    short_by_money: float | None


class RowCommission(TypedDict):
    open_by_money: float | None
    open_by_volume: float | None
    close_by_money: float | None
    close_by_volume: float | None
    close_today_by_money: float | None
    close_today_by_volume: float | None
    strike_by_money: float | None
    strike_by_volume: float | None
    source: str | None


class _AccountInstrumentOptional(TypedDict, total=False):
    price_tick: float | None
    multiplier: float | None


class AccountInstrument(_AccountInstrumentOptional):
    symbol: str
    name: str
    exchange: str
    product_class: str
    product_id: str
    expire_date: str
    margin: RowMargin
    commission: RowCommission


class _SecurityRowOptional(TypedDict, total=False):
    alias_of: str


class SecurityRow(_SecurityRowOptional):
    """``get_security_list`` 的 ``securities[]`` 行（``SecurityRowOut``，非 canonical ``Instrument``）。"""

    symbol: str
    name: str
    exchange: str
    kind: str
    price_tick: float
    lot_size: int


class _SecurityListPageOptional(TypedDict, total=False):
    note: str


class SecurityListPage(_SecurityListPageOptional):
    channel: str
    gateway: str
    data_date: str
    total: int
    offset: int
    limit: int
    securities: list[SecurityRow]


class _OrderMirrorOptional(TypedDict, total=False):
    order_id: str | None
    accepted_ms: int


class OrderMirror(_OrderMirrorOptional):
    """``get_order_by_client_id`` 幂等镜像行（``state`` 是镜像真源键，非 Order.status）。"""

    account: str
    client_order_id: str
    order_ref: str
    source: str
    state: str


class DiscoverChannel(TypedDict):
    id: str
    type: str
    label: str
    display_name: str
    status: str
    connected: bool
    requires_login: bool
    ops: list[str]
    ops_count: int
    caps_count: int
    latency_ms: float | None
    last_data_ts: int | None


class DiscoverAccount(TypedDict):
    id: str
    type: str
    label: str
    enabled: bool
    ops: list[str]
    ops_count: int


class DiscoverPermissions(TypedDict):
    permission: str
    local_session: bool
    visible_scopes: list[str]
    accounts_visible: bool


class _ResyncResultOptional(TypedDict, total=False):
    account: str
    trades: list[Trade]
    watermark_seq: int
    epoch: int
    as_of_ms: int | None


class ResyncResult(_ResyncResultOptional):
    """``resync`` 返回与 ``on_resync`` 快照载荷（内部 ``sync_init`` 快照复用共有键）。"""

    reason: str
    ts_client: int
    partial: bool
    failed: list[str]
    errors: dict[str, str]
    accounts: list[AccountView]
    positions: list[PositionRow]
    orders: list[Order]


# ------------------------------------------------------------ 内部运行时校验（不从包根单独导出函数）

from .errors import ProtocolError  # noqa: E402


def rows_of(data: Any, key: str, row_cls: type, cmd: str) -> Any:
    """严格提取列表键并校验每行含 canonical ``__required_keys__``（失败抛 ProtocolError）。"""
    if not isinstance(data, dict):
        raise ProtocolError(f"{cmd} data 非对象", cmd)
    rows = data.get(key)
    if not isinstance(rows, list):
        raise ProtocolError(f"{cmd} 响应缺列表键 {key}（或类型非数组）", cmd, details={"field": key})
    req = tuple(getattr(row_cls, "__required_keys__", ()))
    for i, row in enumerate(rows):
        missing = [k for k in req if not isinstance(row, dict) or k not in row]
        if missing:
            raise ProtocolError(
                f"{cmd} 第 {i} 行缺 canonical 必填键 {missing}",
                cmd,
                details={"field": key, "index": i, "missing": missing},
            )
    return rows


def one_row_of(data: Any, row_cls: type, cmd: str) -> Any:
    if not isinstance(data, dict):
        raise ProtocolError(f"{cmd} 行非对象", cmd)
    req = tuple(getattr(row_cls, "__required_keys__", ()))
    missing = [k for k in req if k not in data]
    if missing:
        raise ProtocolError(f"{cmd} 行缺 canonical 必填键 {missing}", cmd, details={"missing": missing})
    return data


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_discover(data: Any) -> dict[str, Any]:
    """严格校验 GET /api/v1/discover 的 data（三档裁剪后的空列表合法，缺键/错型非法）。"""
    def bad(why: str) -> ProtocolError:
        return ProtocolError(f"discover 响应协议形状非法: {why}", "discover", details={"reason": why})

    if not isinstance(data, dict):
        raise bad("data 非对象")
    if not _is_int(data.get("count")):
        raise bad("count 缺失或非整数")
    if not isinstance(data.get("channels"), list):
        raise bad("channels 缺失或非数组")
    if not isinstance(data.get("accounts"), list):
        raise bad("accounts 缺失或非数组")
    if not isinstance(data.get("permissions"), dict):
        raise bad("permissions 缺失或非对象")
    for i, r in enumerate(data["channels"]):
        if not isinstance(r, dict):
            raise bad(f"channels[{i}] 非对象")
        if any(not isinstance(r.get(k), str) for k in ("id", "type", "label", "display_name", "status")):
            raise bad(f"channels[{i}] 字符串必填键缺失")
        if any(not isinstance(r.get(k), bool) for k in ("connected", "requires_login")):
            raise bad(f"channels[{i}] 布尔键缺失")
        ops = r.get("ops")
        if not isinstance(ops, list) or any(not isinstance(x, str) for x in ops):
            raise bad(f"channels[{i}].ops 非字符串数组")
        if not _is_int(r.get("ops_count")) or not _is_int(r.get("caps_count")):
            raise bad(f"channels[{i}] 计数键缺失")
        lat, ts = r.get("latency_ms"), r.get("last_data_ts")
        if lat is not None and (isinstance(lat, bool) or not isinstance(lat, (int, float))):
            raise bad(f"channels[{i}].latency_ms 类型错")
        if ts is not None and not _is_int(ts):
            raise bad(f"channels[{i}].last_data_ts 类型错")
    for i, r in enumerate(data["accounts"]):
        if not isinstance(r, dict):
            raise bad(f"accounts[{i}] 非对象")
        if any(not isinstance(r.get(k), str) for k in ("id", "type", "label")):
            raise bad(f"accounts[{i}] 字符串必填键缺失")
        if not isinstance(r.get("enabled"), bool):
            raise bad(f"accounts[{i}].enabled 类型错")
        ops = r.get("ops")
        if not isinstance(ops, list) or any(not isinstance(x, str) for x in ops):
            raise bad(f"accounts[{i}].ops 非字符串数组")
        if not _is_int(r.get("ops_count")):
            raise bad(f"accounts[{i}].ops_count 类型错")
    p = data["permissions"]
    vs = p.get("visible_scopes")
    if (
        not isinstance(p.get("permission"), str)
        or not isinstance(p.get("local_session"), bool)
        or not isinstance(vs, list)
        or any(not isinstance(x, str) for x in vs)
        or not isinstance(p.get("accounts_visible"), bool)
    ):
        raise bad("permissions 必填键缺失或类型错")
    return data
