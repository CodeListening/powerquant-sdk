"""SDK 错误类型（fail-visible；不静默吞错）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .client import RetryContext


class PQError(Exception):
    """SDK 基础错误。"""


class CommandError(PQError):
    """通用命令失败（REST / WS 信封 ok=false 或 HTTP 非 2xx）。

    Attributes:
        code: 信封/本地错误码（malformed / empty / forbidden / unauthorized /
            trading_session_offline / inconsistent / ...）。
        message: 服务端文案（风控拒恒 ``[gate] reason`` 形态）。
        cmd: 触发失败的命令名（本地拦截时为命令名，未知可空）。
        details: 服务端 error.details 原样透传（无则 None）。
        suggestion: 服务端 error.suggestion（可执行处置建议，无则 None）。
    """

    def __init__(
        self,
        code: str,
        message: str,
        cmd: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        suggestion: str | None = None,
    ) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.cmd = cmd
        self.details = details if isinstance(details, dict) else None
        self.suggestion = suggestion if isinstance(suggestion, str) else None


class PlaceOrderError(CommandError):
    """订单命令（place_order）失败：订单场景专用，保留幂等键与 details。

    Attributes:
        code: 信封错误码（risk_rejected / timeout / malformed /
            trading_session_offline / inconsistent / ...）。
        message: 服务端文案（风控拒恒 ``[gate] reason`` 形态）。
        client_order_id: 本次请求的幂等键（超时/不可达 = 分歧窗口，按键查询对账）。
        details: 服务端 error.details（inconsistent 时含 cause/reason/resync_hint 等）。
        suggestion: 服务端 error.suggestion（inconsistent 时指向重同步）。
    """

    def __init__(
        self,
        code: str,
        message: str,
        client_order_id: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        suggestion: str | None = None,
    ) -> None:
        super().__init__(code, message, cmd="place_order", details=details, suggestion=suggestion)
        self.client_order_id = client_order_id


class SyncInconsistentError(CommandError):
    """服务端 ``code == "inconsistent"``：票据失效/过期/水位缺口/epoch 变。

    与本地一致性守卫 :class:`InconsistentStateError` 区分：服务端显式拒绝
    无副作用（不占幂等键/不扣预留/不发柜台），须重新同步（sync_init → 应用快照
    → sync_confirm 签票）后再试。
    """

    resync_required = True

    def __init__(
        self,
        code: str,
        message: str,
        cmd: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        suggestion: str | None = None,
        client_order_id: str | None = None,
    ) -> None:
        CommandError.__init__(self, code, message, cmd=cmd, details=details, suggestion=suggestion)
        self.client_order_id = client_order_id
        self.resync_hint = (
            suggestion
            or (details.get("resync_hint") if isinstance(details, dict) else None)
            or "请重新同步（sync_init → 应用快照 → sync_confirm）后再试"
        )


class PlaceOrderInconsistentError(PlaceOrderError):
    """下单被服务端 ``inconsistent`` 拒绝（仅继承 PlaceOrderError，与 TS 捕获基类一致）。"""

    resync_required = True

    def __init__(
        self,
        code: str,
        message: str,
        client_order_id: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        suggestion: str | None = None,
    ) -> None:
        super().__init__(code, message, client_order_id, details=details, suggestion=suggestion)
        self.resync_hint = (
            suggestion
            or (details.get("resync_hint") if isinstance(details, dict) else None)
            or "请重新同步（sync_init → 应用快照 → sync_confirm）后再试"
        )


class UnsupportedFeature(CommandError):
    """目标通道 / 当前桌面端不支持该能力（信封 ``code == "unsupported"``，服务端明确能力不支持）。

    message 原样透传服务端文案。未知命令 ``malformed`` 与 DTO 形状残缺不再归入此类
    （后者抛 :class:`ProtocolError`）。
    """


class ProtocolError(CommandError):
    """SDK 本地协议 / DTO 形状错误（信封或 canonical DTO 缺必填键、类型错配、互斥破坏）。

    默认 ``code == "protocol_error"``（仅 SDK 本地产生，不是 wire 错误码）；继承
    :class:`CommandError`（``isinstance(e, CommandError)`` 为真），但不属于
    :class:`UnsupportedFeature`（``code="unsupported"`` 才是能力不支持）。
    """

    def __init__(
        self,
        message: str,
        cmd: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        code: str = "protocol_error",
    ) -> None:
        super().__init__(code, message, cmd=cmd, details=details)


_CHANNEL_REQUIRED_MSG = (
    '未指定 channel：行情调用须显式传入 channel（三段 gateway id，'
    '如 "md:stock-local1:default" / "md:stock-local2:default"）'
)


class ChannelRequiredError(PQError):
    """本地参数异常：显式 channel 缺失或为空白（请求发出前抛）。

    与 :class:`UnsupportedFeature`（channel 已明确、目标通道无能力）继承链分离；
    两端均直接继承 PQError（非 CommandError）。
    """

    def __init__(self, message: str = _CHANNEL_REQUIRED_MSG) -> None:
        super().__init__(message)


class UnknownOutcome(PQError):
    """下单分歧窗口（timeout/unreachable/本地超时）：成败未知、非终态。

    语义（契约 §3.4/词典）：**不得自动补发第二笔**。异常携带原
    :class:`RetryContext` 与请求 ``client_order_id``；调用方应先按原账户+原键
    :meth:`PQClient.get_order_by_client_id` 复核，再用同一上下文
    :meth:`PQClient.retry_place_order` 同键重试（同键重试不会产生第二笔柜台单）。
    """

    def __init__(
        self,
        client_order_id: str | None,
        detail: str,
        *,
        context: "RetryContext | None" = None,
    ) -> None:
        super().__init__(f"结果未知（{detail}）；按键查询对账后再以同一 client_order_id 重试")
        self.client_order_id = client_order_id
        self.detail = detail
        self.context = context
        self.query_cmd = "get_order_by_client_id"


class InconsistentStateError(PQError):
    """一致性守卫拒绝：事件缺口未补完 / full_resync 未校准——禁止下单。"""


class GateDenied(CommandError):
    """身份闸拒绝（401 unauthorized / 403 forbidden）；带 CommandError 统一 payload 字段。

    ``details`` 原样保留（含 ``reason``：``need_login`` / ``scope_denied`` /
    ``policy_unavailable`` 等），``reason`` 属性便捷取 ``details["reason"]``。
    403 ``scope_denied`` 属权限/权益问题，调用方不应循环重扫登录二维码。
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        suggestion: str | None = None,
    ) -> None:
        super().__init__(code, message, cmd=None, details=details, suggestion=suggestion)
        self.reason: str | None = (
            details.get("reason")
            if isinstance(details, dict) and isinstance(details.get("reason"), str)
            else None
        )


class SubscriptionLimitError(CommandError):
    """订阅品种数超上限（信封 ``code == "subscription_limit"``）。

    容量上限非时间限流：客户端须先退订释放名额后重试，**不可**按 ``retry_after``
    自动重试。``details`` 精确键：``scope`` / ``policy_version`` /
    ``limit_type:"subscription"`` / ``limit`` / ``used_symbols`` /
    ``requested_new_symbols`` / ``channel?`` / ``op?``（无 ``kind`` 与 ``retry_after*``）。
    """

    def __init__(
        self,
        code: str,
        message: str,
        cmd: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        suggestion: str | None = None,
    ) -> None:
        super().__init__(code, message, cmd=cmd, details=details, suggestion=suggestion)
        d = details if isinstance(details, dict) else {}
        self.limit_type = d.get("limit_type") if isinstance(d.get("limit_type"), str) else None
        self.limit = d.get("limit") if isinstance(d.get("limit"), int) else None
        self.used_symbols = d.get("used_symbols") if isinstance(d.get("used_symbols"), int) else None
        self.requested_new_symbols = (
            d.get("requested_new_symbols")
            if isinstance(d.get("requested_new_symbols"), int)
            else None
        )
        self.policy_version = (
            d.get("policy_version") if isinstance(d.get("policy_version"), int) else None
        )


def rsp_error_payload(rsp: dict[str, Any]) -> dict[str, Any]:
    """从失败应答规范化提取 error payload（code/message/details/suggestion，缺省兜底）。"""
    err = rsp.get("error")
    if isinstance(err, dict):
        details = err.get("details")
        return {
            "code": err.get("code") if isinstance(err.get("code"), str) else "unknown",
            "message": err.get("message") if isinstance(err.get("message"), str) else "",
            "details": details if isinstance(details, dict) else None,
            "suggestion": err.get("suggestion") if isinstance(err.get("suggestion"), str) else None,
        }
    return {"code": "unknown", "message": "", "details": None, "suggestion": None}
