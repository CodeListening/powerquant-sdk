"""SDK 错误类型（fail-visible；不静默吞错）。"""

from __future__ import annotations

from typing import Any


class PQError(Exception):
    """SDK 基础错误。"""


class CommandError(PQError):
    """通用命令失败（REST / WS 信封 ok=false 或 HTTP 非 2xx）。

    Attributes:
        code: 信封/本地错误码（malformed / empty / forbidden / unauthorized /
            trading_session_offline / ...）。
        message: 服务端文案（风控拒恒 ``[gate] reason`` 形态）。
        cmd: 触发失败的命令名（本地拦截时为命令名，未知可空）。
    """

    def __init__(self, code: str, message: str, cmd: str | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.cmd = cmd


class PlaceOrderError(CommandError):
    """订单命令（place_order）失败：订单场景专用，保留幂等键。

    Attributes:
        code: 信封错误码（risk_rejected / timeout / malformed /
            trading_session_offline / ...）。
        message: 服务端文案（风控拒恒 ``[gate] reason`` 形态）。
        client_order_id: 本次请求的幂等键（超时/不可达 = 分歧窗口，按键查询对账）。
    """

    def __init__(self, code: str, message: str, client_order_id: str | None = None) -> None:
        super().__init__(code, message, cmd="place_order")
        self.client_order_id = client_order_id


class UnknownOutcome(PQError):
    """下单分歧窗口（timeout/unreachable/本地超时）：成败未知、非终态。

    语义（契约 §3.4/词典）：**不得自动补发第二笔**。调用方应先
    :meth:`PQClient.get_order_by_client_id` 对账，再决定是否用
    **同一个** client_order_id 重试（同键重试不会产生第二笔柜台单）。
    """

    def __init__(self, client_order_id: str | None, detail: str) -> None:
        super().__init__(f"结果未知（{detail}）；按键查询对账后再以同一 client_order_id 重试")
        self.client_order_id = client_order_id
        self.detail = detail


class InconsistentStateError(PQError):
    """一致性守卫拒绝：事件缺口未补完 / full_resync 未校准——禁止下单。"""


class GateDenied(CommandError):
    """身份闸拒绝（401 unauthorized / 403 forbidden）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, cmd=None)


def rsp_error_payload(rsp: dict[str, Any]) -> dict[str, Any]:
    """从失败应答提取 error 对象（缺省兜底形状）。"""
    err = rsp.get("error")
    if isinstance(err, dict):
        return err
    return {"code": "unknown", "message": str(rsp)}
