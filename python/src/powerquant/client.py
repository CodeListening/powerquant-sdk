"""PQClient —— 信封 v1 REST-first + WS 事件流客户端（连接 / 订阅 / 幂等下单 / 断线恢复）。

0.3.0 通道口径（BREAKING）：
- 身份 = token id；WS 鉴权走子协议 ``Sec-WebSocket-Protocol: pq.v1,
  pq-token.<base64url(token)>``（不再使用 ``?token=`` / 握手头）；
- REST 恒带 ``Authorization: Bearer <token>``；
- ``hello`` 不声明身份也不带选源偏好（无参；``strategy_id`` / ``instance_id`` / ``md_source`` 已退役）；
- 下单/撤单/查询命令默认走 REST ``POST /api/v1/cmd``（GET
  查询走既有 ``/api/v1/*``），与界面/CLI 同一命令面；
- WS 只保留 hello / subscribe / unsubscribe / ping + 事件接收与补发；
- ``subscribe`` 支持 ``filter{account,asset,kind}``（pre-seq 会话级配置）；
- 断线纪律落在本类行为里：重连自动 ``hello`` + ``subscribe``（同 session、
  last_seq 续传）；``gap.advice=replay`` 补发期间不一致态；``full_resync`` 或
  未知 advice → REST 快照校准（三路任一失败保持不一致态、失败原因进 on_resync
  载荷）；一致前 :meth:`place_order` 拒（一致性守卫）；
- 下单分歧窗口（服务端 timeout/unreachable、本地请求超时/传输异常）：自动按键
  查询对账；仍未知 → 抛 :class:`UnknownOutcome`（携带同一
  :class:`RetryContext` 与 client_order_id，**不自动补发第二笔**；先按原账户+原键
  复核，再以原上下文同键重试）。
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import time
import uuid
import weakref
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import httpx
import websockets
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from .errors import (
    _CHANNEL_REQUIRED_MSG,
    ChannelRequiredError,
    CommandError,
    GateDenied,
    InconsistentStateError,
    PlaceOrderError,
    PlaceOrderInconsistentError,
    ProtocolError,
    SubscriptionLimitError,
    SyncInconsistentError,
    UnknownOutcome,
    UnsupportedFeature,
    rsp_error_payload,
)
from .idempotency import ClientOrderIdGenerator
from .models import (
    AccountInstrument,
    AccountView,
    MdPermissionPolicyView,
    Order,
    PositionDetail,
    PositionRow,
    ResyncResult,
    SecurityListPage,
    SecurityRow,
    Trade,
    one_row_of,
    rows_of,
    validate_discover,
    validate_md_permission_policy,
)
from .protocol import (
    Event,
    Req,
    Rsp,
    build_hello_params,
    build_subscribe_params,
    channel_source_key,
    control_envelope,
    parse_frame,
    validate_filter,
    validate_pattern,
    ws_subprotocols,
)

log = logging.getLogger("powerquant")
_ACK_OWNER: contextvars.ContextVar[Callable[[], bool] | None] = contextvars.ContextVar(
    "powerquant_ack_owner", default=None,
)

#: Rust `char::is_whitespace`（White_Space）字符集（服务端 trim 口径）。
_RUST_WHITESPACE = frozenset(
    "\t\n\x0b\x0c\r \x85\xa0\u1680"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000"
)

#: 分歧窗口错误码（place_order 应答错误码属此 → 成败未知）。
#: 代理层 502/503/504 属请求可能已送达服务端的分歧窗口。
_DIVERGENT_CODES = (
    "timeout",
    "unreachable",
    "http_502",
    "http_503",
    "http_504",
)

#: 历史 source 词表（REST source 同词表；词表外客户端即拒）。
_MD_SOURCES = ("auto", "local", "official")

_INFORMED_STATES = ("accepted", "submitted", "reported", "filled", "part_filled")


def _check_source(value: Any, key: str) -> str | None:
    """None / 空串 = 不携带该参数；词表外抛 ValueError。"""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or value not in _MD_SOURCES:
        raise ValueError(f"{key} 词表外（auto/local/official）: {value!r}")
    return value


def _positive_int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{key} 须为正整数: {value!r}")
    return value


def _nonneg_int(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} 须为非负整数: {value!r}")
    return value


def _ts_ms(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} 须为非负整数 epoch 毫秒: {value!r}")
    return value


def _require_account(account: Any) -> str:
    """账户域显式 account 必填守卫（None/非字符串/空白在请求发出前抛 ValueError）。"""
    if isinstance(account, str) and account.strip():
        return account.strip()
    raise ValueError(f"account 必填且须为非空字符串（显式账户 label），收到 {account!r}")


def _require_order_id(order_id: Any) -> str:
    if isinstance(order_id, str) and order_id.strip():
        return order_id.strip()
    raise ValueError(f"order_id 必填且须为非空字符串，收到 {order_id!r}")


def _cb_name(fn: Any) -> str:
    return getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None) or repr(fn)


EventCallback = Callable[[Event], Awaitable[None]]
ResyncCallback = Callable[[ResyncResult], Awaitable[None]]
StateCallback = Callable[[bool], Awaitable[None]]


@dataclass(frozen=True)
class RetryContext:
    """原单重试上下文（原账户 + 原幂等键 + 原订单参数）：retry_place_order 唯一入参。"""

    account: str
    client_order_id: str
    inst: str
    direction: str
    offset: str | None
    order_type: str
    price: float
    volume: int


@dataclass(slots=True)
class PlaceReceipt:
    """place_order 受理回执（受理 ≠ 成交；终态以事件与查询为准）。

    携带原单参数；:attr:`context` 为发单时捕获的不可变 :class:`RetryContext`
    快照，供 :meth:`PQClient.retry_place_order` 同键同参重试（改回执字段
    不会改变快照）。
    """

    order_ref: str
    client_order_id: str | None
    state: str
    source: str
    deduped: bool = False
    reconciled: bool = False  # True = 分歧窗口后按键查询确认
    raw: dict[str, Any] | None = None
    # 原单参数（additive）
    account: str | None = None
    inst: str | None = None
    direction: str | None = None
    offset: str | None = None
    order_type: str | None = None
    price: float | None = None
    volume: int | None = None
    _retry_context: RetryContext | None = field(default=None, repr=False, compare=False)

    @property
    def context(self) -> RetryContext:
        if self._retry_context is None:
            raise ValueError("回执缺少原单重试上下文")
        return self._retry_context


class DiscoverResult(dict):
    """discover() 返回：已严格校验的 GET /api/v1/discover data 原样 dict（含 additive 字段直通）+ 属性访问。

    服务端按 token 档位裁剪 channels/accounts/permissions，SDK 不二次过滤；
    三档下合法空列表（如 readonly 的 accounts=[]）原样保留；缺必填键/错型在构造前已抛 ProtocolError。
    """

    @property
    def count(self) -> int:
        return self["count"]

    @property
    def channels(self) -> list[dict[str, Any]]:
        return self["channels"]

    @property
    def accounts(self) -> list[dict[str, Any]]:
        return self["accounts"]

    @property
    def permissions(self) -> dict[str, Any]:
        return self["permissions"]


@dataclass(slots=True)
class ClientConfig:
    ws_url: str
    rest_base: str | None = None
    token: str | None = None
    session: str | None = None  # 断线续传/幂等键前缀；None = 自动生成
    request_timeout: float = 15.0
    max_backoff: float = 15.0
    ping_timeout: float = 30.0  # 入站帧静默上限（0 = 关闭静默判死）


def _ws_handshake_status(exc: BaseException) -> int | None:
    """握手拒绝的 HTTP 状态：兼容 websockets 新版 InvalidStatus(.response) 与旧版 InvalidStatusCode(.status_code)。"""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if not isinstance(status, int):
        status = getattr(exc, "status_code", None)
    return status if isinstance(status, int) else None


def _rest_base_of(ws_url: str, rest_base: str | None) -> str:
    if rest_base:
        return rest_base.rstrip("/")
    p = urlparse(ws_url)
    scheme = "https" if p.scheme == "wss" else "http"
    return f"{scheme}://{p.netloc}"


class MarketWatch:
    """独立 WS 行情会话。关闭不影响同一客户端的其他订阅。"""

    def __init__(self, owner: PQClient, channel: str) -> None:
        self._owner = owner
        self._client = PQClient(replace(owner.cfg, session=f"md-{uuid.uuid4().hex}"))
        self._client._market_watch = self
        self._channel = channel
        self._gap_count = 0

    @property
    def channel(self) -> str:
        return self._channel

    @property
    def last_seq(self) -> int:
        return self._client.last_seq

    @property
    def gap_count(self) -> int:
        return self._gap_count

    @property
    def connected(self) -> bool:
        return self._client.connected and not self.closed

    @property
    def closed(self) -> bool:
        return self._client._closed

    async def close(self) -> None:
        self._owner._watches.discard(self)
        await self._client.close()


class PQClient:
    """单一连接的 PowerQuant 策略客户端（REST 命令 + WS 事件流）。

    用法::

        client = PQClient(cfg)
        client.add_event_handler(on_event)
        await client.connect(["fut.tick:rb2705.SHFE"])
        ...
        await client.close()
    """

    def __init__(self, config: ClientConfig) -> None:
        self.cfg = config
        self.rest = _rest_base_of(config.ws_url, config.rest_base)
        #: 事件续传基线键（缺省自动生成，连接实例内稳定）。
        self.session: str = config.session or f"pq-{uuid.uuid4().hex[:8]}"
        self.last_seq: int = 0
        self.topics: list[str] = []
        self._subscription_channel: str | None = None
        self._subscribe_error: CommandError | None = None
        #: subscribe.filter（pre-seq 会话级配置；None = 不约束）。
        self.filter: dict[str, list[str]] | None = None
        #: hello 应答 data（0.3.0 起不回显身份字段）。
        self.identity: dict[str, Any] | None = None
        #: 一致性守卫：True = 事件流与柜台状态一致，允许下单。
        self.consistent: bool = False
        self.connected: bool = False
        #: 交易会话静默（ChannelStopped → 仅心跳/保活，停下单与交易查询）。
        self.silent: bool = False
        #: 当前是否在 SDK 回调派发中（Strategy 回调内 stop() 不自等用）。
        self.in_callback: bool = False

        self._event_handlers: list[EventCallback] = []
        self._resync_handlers: list[ResyncCallback] = []
        self._state_handlers: list[StateCallback] = []
        self._pending: dict[str, asyncio.Future[Rsp]] = {}
        self._pending_acks: dict[str, Callable[[Rsp], Awaitable[None] | None]] = {}
        #: ack 已消费但校准未完的 req_id（拒重复应答）；校准任务按 req_id 跟踪至唯一赢家。
        self._consumed_acks: set[str] = set()
        self._ack_calibrations: dict[str, asyncio.Task[None]] = {}
        #: 当前 socket 已确认的有效行情源（桌面 source_key 口径；None = 无确认源）。
        self._confirmed_channel_key: str | None = None
        self._inflight: set[asyncio.Task[Any]] = set()
        self._cid = ClientOrderIdGenerator(self.session)
        #: 本客户端 SDK 签发的上下文快照（按对象身份校验，拒复制/改写副本）。
        self._issued_contexts: weakref.WeakValueDictionary[int, RetryContext] = (
            weakref.WeakValueDictionary()
        )
        #: 签发时独立保存的八项原值（与上下文对象分离；vars() 改字段后原值仍可核对）。
        self._issued_values: dict[int, tuple[Any, ...]] = {}
        self._ws: websockets.WebSocketClientProtocol | None = None
        self._reader: asyncio.Task[None] | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._watches: set[MarketWatch] = set()
        self._market_watch: MarketWatch | None = None
        self._running = False
        self._closing = False
        self._closed = False
        self._last_rx = 0.0
        self._replay_remaining = 0
        self._needs_resync = False
        self._sync_generation = 0
        self._signing = False
        self._ticket: tuple[str, int] | None = None
        #: 最近一次签票时已应用的交易快照，不含票据。失效后清空。
        self.order_snapshot: dict[str, Any] | None = None
        self._ready = False
        self._http = httpx.AsyncClient(
            base_url=self.rest,
            headers=(
                {"Authorization": f"Bearer {config.token}"} if config.token else {}
            ),
            timeout=config.request_timeout,
        )

    # ------------------------------------------------------------- 事件回调

    def add_event_handler(self, fn: EventCallback) -> None:
        self._event_handlers.append(fn)

    def add_resync_handler(self, fn: ResyncCallback) -> None:
        self._resync_handlers.append(fn)

    def add_state_handler(self, fn: StateCallback) -> None:
        self._state_handlers.append(fn)

    # ------------------------------------------------------------- 生命周期

    async def connect(
        self,
        topics: list[str] | None = None,
        filter: dict[str, Any] | None = None,
        *,
        resync_on_start: bool = True,
        channel: str | None = None,
    ) -> None:
        """连接 WS → hello →（有 topics 时 subscribe 建流 + REST 校准）→ 就绪。

        ``topics=None`` 或空列表时不发空 ``subscribe``（服务端会拒空 topics 为 malformed），
        仅完成 ``hello`` 并保持 WS 会话可用（纯 REST 查询或稍后 ``subscribe``；断线仍自动重连）。
        非空启动序：hello → subscribe 建流 → REST 快照校准 → 成功才置 ``consistent=True``。
        ``filter`` 为 pre-seq 会话级订阅过滤（account/asset/kind；切换须重订阅）。
        """
        self.topics, self.filter, self._subscription_channel = self._subscription_of(
            list(topics or []), filter, channel
        )
        self._subscribe_error = None
        self._running = True
        self._closing = False
        self._needs_resync = bool(resync_on_start)
        self._ready = False
        self._reader = asyncio.create_task(self._supervise(), name="pq-ws-supervise")
        await self._wait_ready()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._set_consistent(False)
        self._closing = True
        self._running = False
        # 逐路关闭，回调内关闭父客户端时保留当前 task 身份。
        for watch in list(self._watches):
            await watch.close()
        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        reader = self._reader
        # 行情回调内 close 时，reader 正在等当前泵；关闭 socket 后让它自然退出。
        if reader is not None and asyncio.current_task() is not self._pump_task:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader
            self._reader = None
        self._fail_pending("客户端已关闭")
        for t in list(self._inflight):
            t.cancel()
        if self._inflight:
            await asyncio.gather(*list(self._inflight), return_exceptions=True)
        self._set_connected(False)
        with contextlib.suppress(Exception):
            await self._http.aclose()

    async def _wait_ready(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10.0
        while not self._ready and self._running:
            if loop.time() > deadline:
                raise ConnectionError("10s 内未完成连接握手（hello/subscribe）")
            await asyncio.sleep(0.02)
        if self._subscribe_error is not None:
            raise self._subscribe_error

    async def _supervise(self) -> None:
        """连接监督：断线指数退避重连（0.5s 起，上限 cfg.max_backoff）。"""
        backoff = 0.5
        while self._running:
            try:
                await self._connect_once()
                backoff = 0.5  # 成功会话后重置
            except asyncio.CancelledError:
                raise
            except GateDenied as exc:
                if self._closing:
                    return
                # 401/403 属凭证/权限/权益闸（含 WS 1008 need_login）：停止自动重连，交调用方处置；
                # 403 scope_denied 不循环重扫登录二维码。
                self._subscribe_error = exc
                self._running = False
                log.error("身份/权限闸拒绝，停止重连：%s", exc)
                return
            except CommandError as exc:
                if self._closing or not self._running:
                    return
                if exc.cmd == "subscribe" and exc.code in (
                    "malformed",
                    "subscription_limit",
                    "forbidden",
                    "unauthorized",
                ):
                    self._subscribe_error = exc
                    self._running = False
                    log.error("订阅被拒（%s），停止重连：%s", exc.code, exc)
                    return
                log.warning("连接中断：%s（%.1fs 后重连）", exc, backoff)
            except Exception as exc:  # noqa: BLE001 —— 监督循环兜底
                if self._closing or not self._running:
                    return
                log.warning("连接中断：%s（%.1fs 后重连）", exc, backoff)
            self._set_connected(False)
            if not self._running:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.cfg.max_backoff)

    async def _rest_probe_gate(self, ws_status: int | None) -> GateDenied | None:
        """WS 握手被拒/不可读时用 REST 探活补信息；已知握手 401/403 优先于探活失败。

        探活失败/超时不得掩盖已知握手 401/403（否则会落入网络重试循环）；探活只在同状态时
        补 message/details/suggestion，未知握手状态时才由探活 401/403 归类闸门。
        """
        rsp: httpx.Response | None = None
        try:
            rsp = await self._http.get("/api/v1/status")
        except Exception as exc:  # noqa: BLE001 —— 探活失败不掩盖已知握手拒绝
            log.warning("WS 握手失败且 REST 探活不可达：%s", exc)
        # 已知握手状态优先于相反探活（探活只补同状态详情）；不可读握手才由探活定性。
        if ws_status in (401, 403):
            code = "unauthorized" if ws_status == 401 else "forbidden"
            if rsp is not None and rsp.status_code == ws_status:
                return _gate_denied(rsp, code)
            return GateDenied(code, f"WS 握手被拒（HTTP {ws_status}）")
        if rsp is not None:
            if rsp.status_code == 401:
                return _gate_denied(rsp, "unauthorized")
            if rsp.status_code == 403:
                return _gate_denied(rsp, "forbidden")
        return None

    async def _connect_once(self) -> None:
        # WS 鉴权走握手子协议 Sec-WebSocket-Protocol: pq.v1, pq-token.<base64url(token)>；
        # 不再拼 ?token=，也不依赖握手头。
        protocols = ws_subprotocols(self.cfg.token)
        try:
            async with websockets.connect(
                self.cfg.ws_url,
                open_timeout=5,
                max_size=16 * 1024 * 1024,
                subprotocols=protocols,
            ) as ws:
                self._ws = ws
                self._confirmed_channel_key = None
                self._last_rx = asyncio.get_running_loop().time()
                # ⓪ 帧泵先行（hello/subscribe 的应答也经泵分发；否则应答滞留 socket）
                pump = self._pump_task = asyncio.create_task(self._pump(ws))
                try:
                    # ① hello：不声明身份、不带选源偏好（空参数）
                    self.identity = await self._ws_request("hello", build_hello_params())
                    self._set_connected(True)
                    # ② subscribe：session + last_seq 续传；gap 判定 → 校准（空 topics 跳过建流）
                    if self.topics:
                        await self._do_subscribe(on_connect=True)
                    else:
                        self._set_consistent(True)
                    self._ready = True
                    # ③ 帧泵跑到连接关闭（补发/事件/应答都在泵里推进）
                    await pump
                finally:
                    self._pump_task = None
                    pump.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await pump
        except InvalidHandshake as exc:
            # 含 InvalidStatus（新）与旧版 InvalidStatusCode（status_code 属性）；未知状态才按断线退避。
            status = _ws_handshake_status(exc)
            gate = await self._rest_probe_gate(status)
            if gate is not None:
                raise gate from exc
            raise ConnectionError(
                f"WS 握手失败（HTTP {status}）" if status is not None else f"WS 握手失败：{exc}"
            ) from exc
        finally:
            self._ws = None
            self._confirmed_channel_key = None
            self._fail_pending("WS 连接断开")
            # 连接退出即断连态（事件流已断，柜台状态未知——一致性守卫收紧）
            self._set_connected(False)

    # ------------------------------------------------------------- 帧处理

    async def _pump(self, ws: websockets.WebSocketClientProtocol) -> None:
        loop = asyncio.get_running_loop()
        it = ws.__aiter__()
        pt = self.cfg.ping_timeout
        while True:
            try:
                if pt and pt > 0:
                    remaining = max(0.0, pt - (loop.time() - self._last_rx))
                    raw = await asyncio.wait_for(it.__anext__(), timeout=remaining)
                else:
                    raw = await it.__anext__()
            except ConnectionClosed as exc:
                rcvd = getattr(exc, "rcvd", None)
                code = getattr(rcvd, "code", None) if rcvd is not None else None
                if code == 1008:
                    reason = getattr(rcvd, "reason", "") or "need_login"
                    gate = (
                        GateDenied(
                            "unauthorized",
                            "[need_login] 请先登录 PowerQuant",
                            details={"reason": "need_login"},
                        )
                        if reason == "need_login"
                        else GateDenied(
                            "unauthorized",
                            f"WS 已关闭（1008）：{reason}",
                            details={"reason": reason},
                        )
                    )
                    self._fail_pending_exc(gate)
                    raise gate from exc
                return
            except StopAsyncIteration:
                return
            except asyncio.TimeoutError:
                log.warning("入站帧静默超过 %.1fs——判定连接死亡并重连", pt)
                raise ConnectionError(f"心跳静默超时（{pt}s）") from None
            self._last_rx = loop.time()
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            frame = parse_frame(raw)
            if frame is None:
                continue
            if isinstance(frame, Rsp):
                if frame.is_heartbeat:
                    continue
                fut = self._pending.get(frame.req_id)
                if fut is None or frame.req_id in self._consumed_acks or fut.done():
                    continue
                self._consumed_acks.add(frame.req_id)
                hook = self._pending_acks.get(frame.req_id)
                if hook is not None and frame.ok:
                    # 同步前缀（确认意图/gap/replay 计数）就地执行；慢校准移到受跟踪任务不堵读泵。
                    try:
                        cont = hook(frame)
                    except Exception as exc:  # noqa: BLE001 —— 原样交请求方抛出
                        if not fut.done():
                            fut.set_exception(exc)
                        continue
                    if cont is not None:
                        task = asyncio.create_task(self._finish_ack(frame.req_id, fut, ws, frame, cont))
                        self._ack_calibrations[frame.req_id] = task
                        continue
                if not fut.done():
                    fut.set_result(frame)
                continue
            if frame.topic.startswith("hq.channel:"):
                # hq.channel:* 一律吞掉：原始 JSON 严格形状 + 本 socket 已确认源匹配才生效。
                try:
                    raw_obj = json.loads(raw)
                except ValueError:
                    raw_obj = None
                ctrl = control_envelope(raw_obj)
                if (
                    ctrl is not None
                    and self._confirmed_channel_key is not None
                    and channel_source_key(ctrl[0]) == self._confirmed_channel_key
                ):
                    await self._apply_channel_control(ctrl[1])
                continue
            await self._on_event(frame)

    async def _apply_channel_control(self, code: str) -> None:
        if code == "channel_stopped":
            self.silent = True
            self._set_consistent(False)
        elif self._market_watch:
            self.silent = False
            if self._replay_remaining == 0:
                self._set_consistent(True)
        else:
            # 校准完成前保持静默（下单沿用卡 D trading_session_offline 快速失败）
            await self._resync_session(reason="channel_resumed")
            if self.consistent:
                self.silent = False

    async def _finish_ack(
        self, req_id: str, fut: asyncio.Future[Rsp], ws: Any, frame: Rsp, cont: Awaitable[None]
    ) -> None:
        token = _ACK_OWNER.set(
            lambda: (
                self._pending.get(req_id) is fut and self._ws is ws
                and not fut.done() and not self._closed
            )
        )
        try:
            try:
                await cont
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 —— 校准异常原样交请求方
                if self._pending.get(req_id) is fut and not fut.done():
                    fut.set_exception(exc)
                return
        finally:
            _ACK_OWNER.reset(token)
        # 完成前复核同 socket 与 pending 所有权，超时/取消/1008 后迟到不写 future。
        if self._pending.get(req_id) is fut and self._ws is ws and not fut.done():
            fut.set_result(frame)

    async def _on_event(self, ev: Event) -> None:
        # 控制帧由 _pump 按原始 JSON 严格校验后直接处理；此处兜底只吞不占 seq/回调。
        if ev.topic.startswith("hq.channel:"):
            return
        if self._market_watch and ev.topic.partition(":")[0].partition(".")[2] not in ("tick", "bar"):
            return
        # seq 单调推进（session 基线；乱序/回退以 max 防回退）
        if ev.seq > self.last_seq:
            self.last_seq = ev.seq
        if self._replay_remaining > 0:
            if ev.replay:
                self._replay_remaining -= 1
                if self._replay_remaining == 0:
                    if self._needs_resync:
                        log.info("缺口补发完成（seq=%d）——补做 REST 快照校准", self.last_seq)
                        await self._resync_session(reason="startup")
                    else:
                        log.info("缺口补发完成（seq=%d）——恢复一致态", self.last_seq)
                        self._set_consistent(True)
            else:
                # 首个实时帧即到：补发窗口已耗尽（服务端按 seq 补发，先到实时帧
                # 说明补发计数与实际不符）——保守转 full_resync 校准
                log.warning("补发计数未满即见实时帧——转 REST 快照校准")
                self._replay_remaining = 0
                await self._resync_session(reason="replay-short")
        for fn in list(self._event_handlers):
            try:
                await self._invoke(fn, ev)
            except Exception:  # noqa: BLE001 —— 回调异常不拖垮事件泵（fail-visible 日志）
                log.exception("事件回调异常（%s）", _cb_name(fn))

    async def _invoke(self, fn: Callable[..., Awaitable[Any]], *args: Any) -> Any:
        prev = self.in_callback
        self.in_callback = True
        try:
            return await fn(*args)
        finally:
            self.in_callback = prev

    def _subscription_of(
        self, topics: list[str], filter: dict[str, Any] | None, channel: str | None
    ) -> tuple[list[str], dict[str, list[str]] | None, str | None]:
        """校验并返回订阅选择（不修改当前已确认意图）。"""
        for topic in topics:
            validate_pattern(topic)
        market = any(t == "*" or "." in t.partition(":")[0] for t in topics)
        selected = self._require_channel(channel) if market else None
        return (
            list(topics),
            validate_filter(filter) if filter is not None else None,
            selected,
        )

    def _subscribe_params(
        self, topics: list[str], filter: dict[str, list[str]] | None, channel: str | None
    ) -> dict[str, Any]:
        return build_subscribe_params(
            topics, session=self.session, filter=filter,
            last_seq=self.last_seq, channel=channel,
        )

    @staticmethod
    def _check_subscribe_expansion(rsp: dict[str, Any]) -> None:
        expansion = rsp.get("md_expansion")
        if isinstance(expansion, dict) and expansion.get("reason") == "error":
            raise CommandError(
                "malformed",
                f"行情订阅失败，请核对完整 channel（md:type:label）：{expansion.get('note', '')}",
                cmd="subscribe",
            )

    async def _do_subscribe(self, *, on_connect: bool) -> dict[str, Any]:
        self._set_consistent(False)
        params = self._subscribe_params(self.topics, self.filter, self._subscription_channel)

        def _ack(rsp: Rsp) -> Awaitable[None] | None:
            data = rsp.data or {}
            self._check_subscribe_expansion(data)
            self._confirm_source(data, self._subscription_channel)
            self._set_consistent(False)
            reason = self._apply_gap_prefix(data.get("gap") or {}, on_connect=on_connect)
            return self._resync_session(reason=reason) if reason is not None else None

        return await self._ws_request("subscribe", params, on_ack=_ack)

    def _confirm_source(self, data: dict[str, Any], requested: str | None) -> None:
        """订阅成功 ack 确认源：仅限有行情意图的订阅；优先应答实际 channel，缺省退回请求 channel。"""
        if not any(t == "*" or "." in t.partition(":")[0] for t in self.topics):
            self._confirmed_channel_key = None
            return
        actual = data.get("channel")
        src = actual if isinstance(actual, str) and actual.strip() else requested
        self._confirmed_channel_key = channel_source_key(src) if src else None

    def _apply_gap_prefix(self, gap: dict[str, Any], *, on_connect: bool) -> str | None:
        """subscribe ack 同步前缀（replay 计数/一致态基线）；返回需异步执行的会话校准 reason。"""
        advice = gap.get("advice")
        if self._market_watch:
            self._replay_remaining = 0
            if gap and advice not in ("none", "replay"):
                baseline = gap.get("server_final_seq")
                self.last_seq = baseline if type(baseline) is int and baseline >= 0 else 0
        if not gap or advice == "none":
            if on_connect and self._needs_resync:
                return "startup"
            self._set_consistent(True)
            return None
        if advice == "replay":
            replayed = int(gap.get("replayed") or 0)
            self._replay_remaining = replayed
            self._set_consistent(False)
            log.info("缺口补发中：%d 帧（不一致态——禁止下单直至补完）", replayed)
            if replayed == 0:
                if self._needs_resync:
                    return "startup"
                self._set_consistent(True)
            return None
        self._set_consistent(False)
        if advice != "full_resync":
            log.warning("未知 gap.advice=%r——按 full_resync 保守校准", advice)
        return "full_resync"

    async def resync(self, account: str, *, reason: str = "manual") -> ResyncResult:
        """显式账户 REST 快照校准（accounts/positions/orders 三路均带 ``account`` 过滤）。

        任一路失败或 DTO 残缺 → ``consistent=False`` 且失败原因记入 ``failed``/``errors``；
        三路全成才恢复一致态。内部断线/gap 会话校准走私有 ``_resync_session``。
        """
        acct = _require_account(account)
        return await self._resync_impl(acct, reason)

    async def _resync_session(self, reason: str) -> ResyncResult | None:
        """内部会话级断线/缺口校准（可见账户域全量快照；不对外的跨账户缺省面）。"""
        # 行情缺口不能用账户快照填补。会话继续接收新帧，使用方按来源回补。
        if self._market_watch:
            self._market_watch._gap_count += 1
            log.warning("行情缺口无法完整补发，需自行回补 %s (%s)", self._market_watch.channel, reason)
            return None
        return await self._resync_impl(None, reason)

    async def _resync_impl(self, account: str | None, reason: str) -> ResyncResult:
        self._set_consistent(False)
        generation = self._sync_generation
        owner = _ACK_OWNER.get()

        def _alive() -> bool:
            return (
                generation == self._sync_generation
                and not self._closed and not self._closing
                and (owner is None or owner())
            )

        snapshot: dict[str, Any] = {"reason": reason, "ts_client": 0}
        if account is not None:
            snapshot["account"] = account
        failed: list[str] = []
        errors: dict[str, str] = {}
        qparams = {"account": account} if account is not None else None
        for key, path, field, row_cls in (
            ("accounts", "/api/v1/funds", "accounts", AccountView),
            ("positions", "/api/v1/positions", "positions", PositionRow),
            ("orders", "/api/v1/orders", "orders", Order),
        ):
            try:
                snapshot[key] = rows_of(await self._rest_get(path, qparams), field, row_cls, path)
            except Exception as exc:  # noqa: BLE001 —— 逐路记录，不吞
                failed.append(key)
                errors[key] = f"{type(exc).__name__}: {exc}"
                snapshot[key] = []
        snapshot["ts_client"] = int(time.time() * 1000)
        snapshot["partial"] = bool(failed)
        snapshot["failed"] = failed
        snapshot["errors"] = errors
        for fn in list(self._resync_handlers):
            if not _alive():
                return snapshot  # type: ignore[return-value]
            try:
                await self._invoke(fn, snapshot)  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001
                log.exception("resync 回调异常（%s）", _cb_name(fn))
        if not _alive():
            return snapshot  # type: ignore[return-value]  # 丢弃断连或较新校准之前的响应
        if failed:
            self._set_consistent(False)
            log.warning(
                "REST 快照校准失败（reason=%s，失败路=%s）：%s——保持不一致态",
                reason,
                failed,
                errors,
            )
        else:
            self._needs_resync = False
            self._set_consistent(True)
            log.info("REST 快照校准完成（reason=%s）——恢复一致态", reason)
        return snapshot  # type: ignore[return-value]

    def _set_consistent(self, value: bool) -> None:
        if not value:
            self._invalidate_ticket()
        if self.consistent != value:
            self.consistent = value
            log.debug("一致性态：%s", value)
            for fn in list(self._state_handlers):
                asyncio.create_task(self._safe_state(fn, value))

    async def _safe_state(self, fn: StateCallback, value: bool) -> None:
        try:
            await self._invoke(fn, value)
        except Exception:  # noqa: BLE001
            log.exception("状态回调异常（%s）", _cb_name(fn))

    def _set_connected(self, value: bool) -> None:
        self.connected = value
        if not value:
            # 断线即进入不一致态（事件流已断，柜台状态未知）
            self._set_consistent(False)

    def _cancel_ack_tasks(self) -> None:
        for task in list(self._ack_calibrations.values()):
            if not task.done():
                task.cancel()
        self._ack_calibrations.clear()

    def _fail_pending(self, message: str) -> None:
        self._cancel_ack_tasks()
        for req_id, fut in list(self._pending.items()):
            if not fut.done():
                fut.set_exception(ConnectionError(message))
        self._pending.clear()
        self._pending_acks.clear()
        self._consumed_acks.clear()
        self._confirmed_channel_key = None

    def _fail_pending_exc(self, exc: BaseException) -> None:
        """以同一身份/权限闸错误失败全部在途 WS 请求（避免等待超时后误判普通断线）。"""
        self._cancel_ack_tasks()
        for req_id, fut in list(self._pending.items()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()
        self._pending_acks.clear()
        self._consumed_acks.clear()
        self._confirmed_channel_key = None

    # ------------------------------------------------------------- 传输层

    async def _ws_request(
        self,
        cmd: str,
        params: dict[str, Any],
        *,
        on_ack: Callable[[Rsp], Awaitable[None] | None] | None = None,
    ) -> dict[str, Any]:
        """内部 WS 命令往返（仅 hello/subscribe/unsubscribe/ping）。"""
        req = Req(cmd=cmd, params=params)
        fut: asyncio.Future[Rsp] = asyncio.get_running_loop().create_future()
        self._pending[req.req_id] = fut
        if on_ack is not None:
            self._pending_acks[req.req_id] = on_ack
        ws = self._ws
        if ws is None:
            self._pending.pop(req.req_id, None)
            self._pending_acks.pop(req.req_id, None)
            raise ConnectionError("WS 未连接")
        try:
            await ws.send(req.to_json())
            rsp = await asyncio.wait_for(fut, self.cfg.request_timeout)
        finally:
            self._pending.pop(req.req_id, None)
            self._pending_acks.pop(req.req_id, None)
            self._consumed_acks.discard(req.req_id)
            task = self._ack_calibrations.pop(req.req_id, None)
            if task is not None and not task.done():
                task.cancel()
        if rsp.ok:
            return rsp.data or {}
        p = rsp_error_payload({"error": rsp.error})
        raise _cmd_error(
            cmd,
            str(p["code"]),
            str(p["message"]),
            details=p["details"],
            suggestion=p["suggestion"],
        )

    async def _http_send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        if self._closing:
            raise ConnectionError("客户端已关闭")
        task: asyncio.Task[httpx.Response] = asyncio.ensure_future(
            self._http.request(method, path, **kw)
        )
        self._inflight.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            if self._closing:
                raise ConnectionError("客户端已关闭") from None
            raise
        finally:
            self._inflight.discard(task)

    def _check_silent(self, cmd: str | None = None) -> None:
        if not self.silent:
            return
        msg = "交易会话不可用（静默/校准中）——停止下单与交易查询"
        if cmd == "place_order":
            raise PlaceOrderError("trading_session_offline", msg)
        raise CommandError("trading_session_offline", msg, cmd=cmd)

    async def _rest_cmd(
        self, cmd: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self._check_silent(cmd)
        params = params or {}
        req = Req(cmd=cmd, params=params)
        body = {"v": req.v, "req_id": req.req_id, "cmd": cmd, "params": params}
        order_path = cmd == "place_order"
        try:
            rsp = await self._http_send("POST", "/api/v1/cmd", json=body)
        except httpx.DecodingError as exc:
            # 已送达后的响应体解码失败（如坏 gzip）：不能判确定拒绝。
            if order_path:
                raise _cmd_error(cmd, "unreachable", f"place_order 应答解码失败: {exc}") from exc
            raise _cmd_error(cmd, "malformed", f"应答解码失败: {exc}") from exc
        if rsp.status_code == 401:
            raise _gate_denied(rsp, "unauthorized")
        if rsp.status_code == 403:
            raise _gate_denied(rsp, "forbidden")
        if rsp.status_code >= 400:
            raise _cmd_error(cmd, f"http_{rsp.status_code}", _err_msg(rsp) or rsp.text)
        try:
            out = rsp.json()
        except ValueError as exc:
            if order_path:
                # 已发单但回包不完整/截断 → 不能判确定拒绝，交按键对账/未知结果。
                raise _cmd_error(
                    cmd, "unreachable", f"place_order 应答不完整（非 JSON）: {rsp.text[:200]}"
                ) from exc
            raise _cmd_error(cmd, "malformed", f"应答非 JSON: {rsp.text[:200]}") from exc
        except httpx.DecodingError as exc:
            if order_path:
                raise _cmd_error(cmd, "unreachable", f"place_order 应答解码失败: {exc}") from exc
            raise _cmd_error(cmd, "malformed", f"应答解码失败: {exc}") from exc
        bad = _envelope_invalid(out, req.req_id, cmd)
        if bad is not None:
            if order_path:
                raise _cmd_error(cmd, "unreachable", f"place_order 应答信封无效（{bad}）")
            raise _cmd_error(cmd, "malformed", f"应答信封无效（{bad}）")
        if not out["ok"]:
            p = rsp_error_payload(out)
            code, message = str(p["code"]), str(p["message"])
            raise _cmd_error(
                cmd,
                code,
                message,
                details=p["details"],
                suggestion=p["suggestion"],
            )
        return out["data"]

    # ------------------------------------------------------------- 命令面

    async def watch_market(
        self, topics: list[str], on_event: EventCallback, *, channel: str
    ) -> MarketWatch:
        """为一组行情主题创建独立、可重连的会话，保留原 subscribe 的整体替换语义。"""
        if self._closed:
            raise RuntimeError("客户端已关闭")
        selected = self._require_channel(channel)
        parts = selected.split(":")
        if len(parts) != 3 or parts[0] != "md" or not all(parts) or any(c.isspace() for c in selected):
            raise ValueError("channel 须为 md:type:label")
        if not topics or not callable(on_event):
            raise ValueError("须提供行情主题与事件回调")
        for topic in topics:
            validate_pattern(topic)
            if "." not in topic.partition(":")[0]:
                raise ValueError("watch_market 只支持行情主题")
        watch = MarketWatch(self, selected)
        self._watches.add(watch)
        watch._client.add_event_handler(on_event)
        try:
            await watch._client.connect(topics, channel=selected, resync_on_start=False)
            if watch.closed:
                raise ConnectionError("行情会话已关闭")
            return watch
        except BaseException:
            await watch.close()
            raise

    async def get_trader_status(self) -> dict[str, Any]:
        """查询交易网关连接状态。"""
        status = await self._rest_cmd("get_trader_status")
        if not isinstance(status.get("gateways"), list):
            raise ProtocolError("交易状态缺少 gateways 数组", "get_trader_status")
        return status

    async def get_risk_status(self) -> dict[str, Any]:
        """查询风控状态与停手锁存。"""
        status = await self._rest_cmd("get_risk_status")
        if not isinstance(status.get("kill_latched"), bool):
            raise ProtocolError("风控状态缺少 kill_latched 布尔值", "get_risk_status")
        return status

    async def subscribe(
        self,
        topics: list[str],
        filter: dict[str, Any] | None = None,
        *,
        channel: str | None = None,
    ) -> dict[str, Any]:
        """订阅 topics（整体替换；须先 ``await connect(...)``，否则抛 ``ConnectionError``）。

        正确用法：``await client.connect()``（或 ``connect(["order:*"])``）后再 ``await client.subscribe(...)``；
        未连接调用抛 ``ConnectionError``（消息含 ``WS 未连接``），且不修改 ``client.topics``。
        ``filter`` 为 pre-seq 会话级过滤（account/asset/kind；字段内 OR、字段间
        AND）；省略 = 不约束。filter 变更即重订阅，会话补发窗清空触发 full_resync。
        topics 含行情 topic 时 ``channel`` 必填（三段 gateway id，如
        ``md:ctp:default``），缺失/空白本地拒（ChannelRequiredError）。
        只提交服务端已确认的意图：被拒（如 ``subscription_limit`` / malformed）时保留
        原已确认 topics/filter/channel 与一致态，重连只重发原集合。
        """
        if self._ws is None:
            raise ConnectionError("WS 未连接：请先 await connect(...) 建会话后再 subscribe")
        new_topics, new_filter, new_channel = self._subscription_of(topics, filter, channel)

        def _ack(rsp: Rsp) -> Awaitable[None] | None:
            # 仅 ok 应答进 hook：拒绝时不触碰已确认意图与一致态。
            data = rsp.data or {}
            self._check_subscribe_expansion(data)
            self.topics, self.filter, self._subscription_channel = new_topics, new_filter, new_channel
            self._confirm_source(data, new_channel)
            self._set_consistent(False)
            reason = self._apply_gap_prefix(data.get("gap") or {}, on_connect=False)
            return self._resync_session(reason=reason) if reason is not None else None

        return await self._ws_request(
            "subscribe",
            self._subscribe_params(new_topics, new_filter, new_channel),
            on_ack=_ack,
        )

    async def unsubscribe(self, topics: list[str] | None = None) -> dict[str, Any]:
        """退订 topics（缺省 = 当前全部订阅；内部走 WS）。"""
        target = list(self.topics if topics is None else topics)
        for t in target:
            validate_pattern(t)
        data = await self._ws_request("unsubscribe", {"topics": target})
        if isinstance(data.get("topics"), list):
            self.topics = list(data["topics"])
        else:
            drop = set(target)
            self.topics = [t for t in self.topics if t not in drop]
        if not any(t == "*" or "." in t.partition(":")[0] for t in self.topics):
            self._subscription_channel = None
            self._confirmed_channel_key = None
        self._invalidate_ticket()
        return data

    # ------------------------------------------------------------- A股行情 / 能力发现（S4）

    def _require_channel(self, channel: str | None) -> str:
        """显式 channel 必填：缺失/空白本地拒（不发请求）；不做裸标签或默认补齐。"""
        if isinstance(channel, str) and channel.strip():
            return channel.strip()
        raise ChannelRequiredError(_CHANNEL_REQUIRED_MSG)

    async def ensure_md_subscribed(
        self,
        symbols: list[str],
        *,
        channel: str | None = None,
        source: str | None = None,
    ) -> dict[str, Any]:
        """确保 A 股行情订阅落盘（封装 md_subscribe；channel 恒必填三段 gateway id）。

        忠实直发 md_subscribe，不预检 caps；服务端无能力/无通道/畸形按既有错误透传
        （unsupported→UnsupportedFeature，其余 CommandError）；``source`` 为 auto/local/official。
        """
        params: dict[str, Any] = {
            "symbols": list(symbols),
            "channel": self._require_channel(channel),
        }
        src = _check_source(source, "source")
        if src:
            params["source"] = src
        return await self._rest_cmd("md_subscribe", params)

    async def md_unsubscribe(
        self, symbols: list[str], *, channel: str | None = None
    ) -> dict[str, Any]:
        """仅退订指定通道的持久行情订阅，区别于 WS 退主题。"""
        return await self._rest_cmd("md_unsubscribe", {
            "symbols": list(symbols), "channel": self._require_channel(channel),
        })

    async def _sync_init(
        self, session: str | None = None, *, transport: str = "rest"
    ) -> dict[str, Any]:
        """内部低层签票步骤：建立/重置会话同步态，返回原子快照与水位。"""
        if transport not in ("rest", "ws"):
            raise ValueError(f"transport 须为 'rest' 或 'ws'，收到 {transport!r}")
        return await self._rest_cmd(
            "sync_init",
            {"session": self.session if session is None else session, "transport": transport},
        )

    async def _sync_confirm(
        self,
        applied_seq: int,
        *,
        session: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        """校验水位连续后签票/续期；REST-only 传 mode="snapshot_only"。"""
        if type(applied_seq) is not int or applied_seq < 0:
            raise ValueError(f"applied_seq 须为非负整数: {applied_seq!r}")
        if mode is not None and mode != "snapshot_only":
            raise ValueError(f"mode 仅支持 'snapshot_only': {mode!r}")
        params: dict[str, Any] = {
            "session": self.session if session is None else session,
            "applied_seq": applied_seq,
        }
        if mode is not None:
            params["mode"] = mode
        return await self._rest_cmd("sync_confirm", params)

    async def get_bars(
        self,
        symbol: str,
        period: str = "D1",
        *,
        channel: str | None = None,
        limit: int | None = None,
        begin_date: int | None = None,
        end_date: int | None = None,
    ) -> dict[str, Any]:
        """历史 K 线（显式实例 ``channel`` 必填三段 id；``begin_date``/``end_date`` 为 epoch 毫秒整数）。

        时间窗示例（UTC）：``begin_date=1796083200000, end_date=1798502400000`` 对应
        2026-12-01 00:00:00 UTC 至 2026-12-29 00:00:00 UTC；只收非负整数（传 ISO 字符串抛 ``ValueError``）。
        异常须同时处理两类：零历史行服务端回 ``empty`` → 抛 ``CommandError(code="empty")``（不返回空 ``bars`` 列表）；
        通道不支持 → ``UnsupportedFeature``（是 ``CommandError`` 子类，``code="unsupported"``）。
        只 ``except UnsupportedFeature`` 会漏掉 ``empty``；建议 ``except CommandError as e`` 后按 ``e.code`` 分支。
        忠实直发 get_bars，不预检 caps、不自动选源或回退；返回
        ``{symbol,period,actual_begin_ts,actual_end_ts,ts_convention,bars,meta}``。
        历史口只取 final（桌面默认 ``include_forming=false``，不附 forming）；forming 由订阅事件
        ``fut.bar``（``extra.forming:true``）或策略端自行聚合获得。
        """
        params: dict[str, Any] = {
            "symbol": symbol, "period": period, "channel": self._require_channel(channel),
        }
        if limit is not None:
            params["limit"] = _positive_int(limit, "limit")
        if begin_date is not None:
            params["begin_date"] = _ts_ms(begin_date, "begin_date")
        if end_date is not None:
            params["end_date"] = _ts_ms(end_date, "end_date")
        if begin_date is not None and end_date is not None and begin_date > end_date:
            raise ValueError(f"begin_date 不能晚于 end_date: {begin_date} > {end_date}")
        return await self._rest_cmd("get_bars", params)

    async def get_snapshots(
        self, symbols: list[str], *, channel: str | None = None
    ) -> dict[str, Any]:
        """行情快照（显式实例 ``channel`` 必填，三段 gateway id；忠实直发 get_snapshots）。"""
        return await self._rest_cmd("get_snapshots", {
            "symbols": list(symbols), "channel": self._require_channel(channel),
        })

    async def get_detail(
        self,
        symbol: str,
        kind: str = "tick",
        *,
        channel: str | None = None,
        begin_ts: int | None = None,
        end_ts: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """明细历史（QTICK 先行 kind="tick"；channel 必填，解析自参数或默认配置）。

        忠实直发 get_detail，原样返回 data（ticks/decoded 不解析不吞字段）；半开区间
        [begin_ts, end_ts)，limit 缺省/0=1000、上限 10000 由服务端 clamp；非 tick kind
        → UnsupportedFeature（details.supported_kinds）、无数据 empty、未连接 unreachable
        均按既有错误透传。
        """
        params: dict[str, Any] = {
            "symbol": symbol,
            "kind": kind,
            "channel": self._require_channel(channel),
        }
        if begin_ts is not None:
            params["begin_ts"] = _nonneg_int(begin_ts, "begin_ts")
        if end_ts is not None:
            params["end_ts"] = _nonneg_int(end_ts, "end_ts")
        if begin_ts is not None and end_ts is not None and begin_ts > end_ts:
            raise ValueError(f"begin_ts 不能晚于 end_ts: {begin_ts} > {end_ts}")
        if limit is not None:
            params["limit"] = _nonneg_int(limit, "limit")
        return await self._rest_cmd("get_detail", params)

    async def get_instruments(
        self,
        *,
        channel: str | None = None,
        market: str | None = None,
        kind: str | None = None,
        q: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> SecurityListPage:
        """证券码表分页查询（wire 命令名仍为 ``get_security_list``；读本地落盘缓存）。

        通道无码表能力抛 ``UnsupportedFeature``（``code="unsupported"``，``CommandError`` 子类）；
        其他命令失败为 ``CommandError``（零数据/无记录 ``code="empty"`` 同属 ``CommandError`` 而非 ``UnsupportedFeature``）。
        返回 ``SecurityListPage``（``securities`` 行为 ``SecurityRow``，非 canonical ``Instrument``）；
        缺 ``securities`` 列表键或行缺必填键抛 :class:`ProtocolError`。
        """
        params = {
            k: v
            for k, v in {
                "channel": self._require_channel(channel),
                "market": market,
                "kind": kind,
                "q": q,
                "limit": limit,
                "offset": offset,
            }.items()
            if v is not None
        }
        data = await self._rest_cmd("get_security_list", params)
        for key in ("channel", "gateway", "data_date", "total", "offset", "limit"):
            if key not in data:
                raise ProtocolError(f"get_instruments 响应缺必填键 {key}", "get_instruments")
        rows_of(data, "securities", SecurityRow, "get_instruments")
        return data

    async def get_f10(
        self,
        symbol: str,
        *,
        channel: str | None = None,
        section: str | None = None,
    ) -> dict[str, Any]:
        """F10 基础资料（section 缺省只回目录；给了回栏目正文）。"""
        params = {
            k: v
            for k, v in {
                "symbol": symbol,
                "channel": self._require_channel(channel),
                "section": section,
            }.items()
            if v is not None
        }
        return await self._rest_cmd("get_f10", params)

    async def get_finance(
        self, symbol: str, *, channel: str | None = None
    ) -> dict[str, Any]:
        """财务数据查询。"""
        params: dict[str, Any] = {
            "symbol": symbol,
            "channel": self._require_channel(channel),
        }
        return await self._rest_cmd("get_finance", params)

    async def get_xdxr(
        self, symbol: str, *, channel: str | None = None
    ) -> dict[str, Any]:
        """除权除息查询。"""
        params: dict[str, Any] = {
            "symbol": symbol,
            "channel": self._require_channel(channel),
        }
        return await self._rest_cmd("get_xdxr", params)

    async def get_channel_caps(self, *, channel: str | None = None) -> dict[str, Any]:
        """能力发现（忠实直通：每次直取服务端应答，无缓存；显式 channel 须为三段 id）。"""
        if channel is not None and not channel.strip():
            raise ChannelRequiredError(_CHANNEL_REQUIRED_MSG)
        params = {} if channel is None else {"channel": channel.strip()}
        return await self._rest_cmd("get_channel_caps", params)

    async def get_md_permission_policy(self) -> MdPermissionPolicyView:
        """行情权限策略与当日用量（严格空 params；成功应答 13 键）。

        ``policy`` 为 5 键策略对象（``policy_version``/``qps_per_sec``/``daily_limit``/
        ``subscription_symbol_limit``/``effective_at_ms``）且不得为 ``null``（旧
        ``qps_burst`` 等扩展键容忍并原样保留）；``pending`` 同形或 ``null``；``source``
        仅 ``server``/``cache``/``default``；其余为标量。该查询本身不设 ``md:api`` 门
        （只读查询，校验有效凭证与登录门）；行情命令（如 ``get_bars`` / ``md_subscribe``）
        在 ``md:api`` 未授权/撤销时回 ``forbidden`` → ``GateDenied(reason="scope_denied")``，
        details ``{reason, scope:"md:api", channel, op}``。无可用策略服务端回 ``unreachable``
        （details ``{scope:"market_data",reason:"policy_unavailable",op}``，经
        ``CommandError`` 保留 details 透传）；缺/坏凭证 ``GateDenied(unauthorized)``；
        响应缺键/错型抛 :class:`ProtocolError`（不静默补 0）。
        """
        data = await self._rest_cmd("get_md_permission_policy", {})
        return validate_md_permission_policy(data)  # type: ignore[return-value]

    async def discover(self) -> DiscoverResult:
        """唯一公开发现/能力入口：``GET /api/v1/discover``（channels/accounts/permissions）。

        返回原样 dict（含 additive 字段）并提供 ``.channels/.accounts/.permissions/.count`` 属性；
        三档可见性由服务端按 token 裁剪（合法空表原样保留）。缺必填键或错型抛
        :class:`ProtocolError`；仅服务端 ``code="unsupported"`` 映射 :class:`UnsupportedFeature`，
        未知命令 ``malformed`` 原样作为 :class:`CommandError` 透传。
        """
        self._check_silent("discover")
        return DiscoverResult(validate_discover(await self._rest_get("/api/v1/discover")))

    async def place_order(
        self,
        *,
        account: str,
        inst: str,
        direction: str,
        offset: str | None,
        order_type: str = "gfd",
        price: float | None = None,
        volume: int,
        client_order_id: str | None = None,
    ) -> PlaceReceipt:
        """唯一幂等下单入口（默认 REST ``POST /api/v1/cmd``）。

        - ``client_order_id`` 缺省自动生成（``<session>/<yyyymmdd>/<rand6>/<seq:04d>``）；
        - :attr:`consistent` False（缺口补发 / 重同步中）→ 拒
          :class:`InconsistentStateError`（状态一致前禁止下单）；
        - ``offset`` 显式必填、无默认本地补齐；``None`` 表示 wire 不发 ``offset`` 键
          （股票类账户由服务端按 direction 派生并过滤显式值），期货调用须显式传字符串；
        - ``volume`` 单位期货=手、股票=股；
        - 市价单：``order_type="market"`` 且 ``price=None``（线缆发送 0.0 = 服务端
          参考最新价）；非市价单 ``price=None`` 本地 ValueError；
        - 受理 → :class:`PlaceReceipt`（state=accepted，deduped 标记幂等命中；
          ``receipt.context`` 为原单重试上下文）；
        - 风控/参数/交易会话未连接拒 → :class:`PlaceOrderError`
          （risk_rejected/malformed/trading_session_offline/...）；
          ``trading_session_offline`` = 账户网关未连接前置快速失败（不占幂等键、
          不扣风控预留），按提示自动登录或 ``account_connect`` 后同键重试；
        - 分歧窗口（服务端 timeout/unreachable、代理 502/503/504、本地超时/传输异常）→ 自动按键
          查询对账：确认受理则返回 ``reconciled=True`` 回执；仍未知 →
          :class:`UnknownOutcome`（携带同一 :class:`RetryContext` 与
          ``client_order_id``；**不自动补发**；先按原账户+原键复核，再以原上下文显式重试）；
        - 票据为内部状态：SDK 自动走 ``sync_init`` → 应用快照 → ``sync_confirm`` 签票/续期，
          不接受外部手传票；签票失败在发单前抛出、不进对账分支。
        """
        self._check_silent("place_order")
        if not self.consistent:
            raise InconsistentStateError(
                "事件流未一致（缺口补发/重同步未完成）——状态一致前禁止下单"
            )
        params = self._make_order_params(
            account=account,
            inst=inst,
            direction=direction,
            offset=offset,
            order_type=order_type,
            price=price,
            volume=volume,
            client_order_id=client_order_id,
        )
        return await self._submit_order(params)

    def _make_order_params(
        self,
        *,
        account: str,
        inst: str,
        direction: str,
        offset: str | None,
        order_type: str,
        price: float | None,
        volume: int,
        client_order_id: str | None,
    ) -> dict[str, Any]:
        if not isinstance(direction, str) or not direction.strip():
            raise ValueError("place_order 必须提供非空 direction")
        if offset is not None and (not isinstance(offset, str) or not offset.strip()):
            raise ValueError(
                "offset 须为非空字符串或 None（期货显式必填；股票省略由服务端派生）"
            )
        if price is None:
            if order_type != "market":
                raise ValueError("非市价单须提供 price（市价单 order_type='market' 可 price=None）")
            wire_price = 0.0
        elif isinstance(price, bool) or not isinstance(price, (int, float)) or price != price:
            raise ValueError("price 须为有限数字或 None")
        else:
            wire_price = float(price)
        if client_order_id is None:
            cid = self._validate_client_order_id(self._cid.next_id())
        else:
            cid = self._validate_client_order_id(client_order_id)
        params: dict[str, Any] = {
            "account": account,
            "inst": inst,
            "direction": direction,
            "order_type": order_type,
            "price": wire_price,
            "volume": volume,
            "client_order_id": cid,
        }
        if offset is not None:
            params["offset"] = offset
        return params

    @staticmethod
    def _validate_client_order_id(cid: Any) -> str:
        # 服务端按 UTF-8 字节限 128 且 trim 认 Rust White_Space（含 U+0085）。
        # 入口归一为纯 str：str 子类/Enum 取底层字符串值，避免 wire 与上下文键不一致。
        if not isinstance(cid, str):
            raise ValueError(
                "client_order_id 须为 1~128 字节（UTF-8）且不得含空白（省略则自动生成）"
            )
        plain = cid if type(cid) is str else str.__str__(cid)
        if not (1 <= len(plain.encode("utf-8")) <= 128) or any(
            ch in _RUST_WHITESPACE for ch in plain
        ):
            raise ValueError(
                "client_order_id 须为 1~128 字节（UTF-8）且不得含空白（省略则自动生成）"
            )
        return plain

    def _issue_context(self, params: dict[str, Any]) -> RetryContext:
        ctx = _context_from_params(params)
        key = id(ctx)
        self._issued_contexts[key] = ctx
        self._issued_values[key] = _context_values(ctx)
        weakref.finalize(ctx, self._issued_values.pop, key, None)
        return ctx

    def _invalidate_ticket(self) -> None:
        self._sync_generation += 1
        self._ticket = None
        self.order_snapshot = None

    def _check_sync_generation(self, generation: int) -> None:
        if (
            generation != self._sync_generation or not self.consistent or self.silent
            or self._closed or (self._running and not self.connected)
        ):
            raise InconsistentStateError("交易会话已变更，须重新校准后下单")

    async def _order_ticket(self, generation: int, *, force_new: bool = False) -> str:
        """按需签票。读权限连接无需 sync_confirm，REST-only 每笔重新核对快照。

        ``force_new=True``（显式重试）：有效 WS 连接下也不复用旧票，走完整签票。
        """
        self._check_sync_generation(generation)
        if self._signing:
            raise InconsistentStateError("交易快照校准中，禁止并发或回调内下单")
        if (
            not force_new
            and self.connected
            and self._ticket
            and self._ticket[1] > time.time() * 1000 + 5000
        ):
            return self._ticket[0]
        self._signing = True
        try:
            transport = "ws" if self.connected else "rest"
            init = await self._sync_init(transport=transport)
            self._check_sync_generation(generation)
            seq, epoch = init.get("watermark_seq"), init.get("epoch")
            rows = init.get("snapshot")
            if (
                init.get("session") != self.session or init.get("transport") != transport
                or type(seq) is not int or seq < 0 or type(epoch) is not int or epoch < 0
                or not isinstance(rows, dict)
                or any(not isinstance(rows.get(k), list) for k in ("orders", "trades", "positions", "accounts"))
            ):
                raise InconsistentStateError("sync_init 未返回完整的当前会话快照")
            snapshot = {
                **rows, "reason": "sync_init", "watermark_seq": seq, "epoch": epoch,
                "as_of_ms": init.get("as_of_ms"), "ts_client": int(time.time() * 1000),
                "partial": False, "failed": [], "errors": {},
            }
            for fn in list(self._resync_handlers):
                await self._invoke(fn, snapshot)
                self._check_sync_generation(generation)
            # 仅确认原子快照确实覆盖的水位；last_seq 可能包含尚未处理完的帧。
            result = await self._sync_confirm(
                seq, mode="snapshot_only" if transport == "rest" else None
            )
            self._check_sync_generation(generation)
            ticket = result.get("sync_ticket")
            if result.get("consistent") is not True or not isinstance(ticket, dict):
                raise InconsistentStateError("sync_confirm 未确认一致态")
            tid, expiry = ticket.get("ticket_id"), ticket.get("expires_at")
            if (
                ticket.get("session") != self.session
                or type(ticket.get("watermark_seq")) is not int or ticket["watermark_seq"] != seq
                or type(ticket.get("epoch")) is not int or ticket["epoch"] != epoch
                or not isinstance(tid, str) or not tid.strip()
                or type(expiry) is not int or expiry <= time.time() * 1000
            ):
                raise InconsistentStateError("同步票据失效或与快照不匹配")
            self.order_snapshot = snapshot
            self._ticket = (tid, expiry)
            return tid
        except (Exception, asyncio.CancelledError):
            if generation == self._sync_generation:
                self._set_consistent(False)
            raise
        finally:
            self._signing = False

    async def _submit_order(
        self,
        params: dict[str, Any],
        *,
        context: RetryContext | None = None,
        force_new_ticket: bool = False,
    ) -> PlaceReceipt:
        if not self.consistent:
            raise InconsistentStateError("事件流未一致——状态一致前禁止下单")
        if context is None:
            context = self._issue_context(params)
        cid = context.client_order_id
        account = context.account
        # 签票超时还没有下单，不进入订单结果未知的对账分支。
        generation = self._sync_generation
        ticket = await self._order_ticket(generation, force_new=force_new_ticket)
        if not isinstance(ticket, str) or not ticket.strip():
            raise InconsistentStateError("同步票据须为非空 ticket_id 字符串")
        self._check_sync_generation(generation)
        try:
            data = await self._rest_cmd("place_order", {**params, "sync_ticket": ticket})
        except PlaceOrderError as exc:
            exc.client_order_id = cid
            if exc.code == "inconsistent" and generation == self._sync_generation:
                self._set_consistent(False)
            if exc.code in _DIVERGENT_CODES:
                return await self._reconcile(account, cid, params, context)
            raise
        except (asyncio.TimeoutError, httpx.TimeoutException, httpx.TransportError):
            log.warning("place_order 本地超时/传输异常——进入分歧窗口按键对账（cid=%s）", cid)
            return await self._reconcile(account, cid, params, context)
        receipt = _parse_place_response(data, params, context)
        if receipt is not None:
            return receipt
        log.warning("place_order 应答不完整或与请求不一致——转按键对账（cid=%s）", cid)
        return await self._reconcile(account, cid, params, context)

    async def retry_place_order(self, context: RetryContext) -> PlaceReceipt:
        """持原单重试上下文同键同参重试（原账户、原 client_order_id、原订单参数）。

        只接受本客户端 SDK 签发且未改写的 :class:`RetryContext`（对象身份校验，
        拒绝仅幂等键、改单覆盖参数、换键、重建/复制副本或被改的回执）；
        原有结果未知时先按原账户+原键复核，再用同一上下文重试（服务端
        按 账户+键 幂等，不产生第二笔柜台单）。显式重试强制完整签票（不复用旧票）。
        """
        if not isinstance(context, RetryContext):
            raise TypeError(
                "retry_place_order 仅接受 RetryContext（含原账户、原 client_order_id 与原订单参数）"
            )
        key = id(context)
        if self._issued_contexts.get(key) is not context:
            raise TypeError(
                "retry_place_order 仅接受本客户端 SDK 签发且未改写的 RetryContext（拒绝副本/重建/改键）"
            )
        if self._issued_values.get(key) != _context_values(context):
            raise TypeError(
                "retry_place_order 仅接受本客户端 SDK 签发且未改写的 RetryContext（拒绝原值被改写）"
            )
        params = self._make_order_params(
            account=context.account,
            inst=context.inst,
            direction=context.direction,
            offset=context.offset,
            order_type=context.order_type,
            price=context.price,
            volume=context.volume,
            client_order_id=context.client_order_id,
        )
        return await self._submit_order(
            params, context=context, force_new_ticket=True
        )

    async def _reconcile(
        self,
        account: str,
        cid: str,
        params: dict[str, Any],
        context: RetryContext,
    ) -> PlaceReceipt:
        """分歧窗口对账：按键查询确认受理形态；仍未知 → UnknownOutcome。"""
        try:
            row = await self.get_order_by_client_id(account, cid)
        except Exception as exc:  # noqa: BLE001 —— 查询失败统一归 UnknownOutcome
            code = getattr(exc, "code", None) or type(exc).__name__
            detail = "按键查询无记录（受理镜像未建）" if code == "empty" else f"按键查询失败（{code}）"
            raise UnknownOutcome(cid, detail, context=context) from exc
        if not isinstance(row, dict):
            raise UnknownOutcome(cid, "按键查询应答非对象", context=context)
        if row.get("account") != account or row.get("client_order_id") != cid:
            raise UnknownOutcome(
                cid,
                "按键查询行身份与请求不一致（account/client_order_id 错配）",
                context=context,
            )
        state = row.get("state")
        if not isinstance(state, str):
            state = ""
        if state in _REJECTED_STATES:
            raise _order_rejected_error(state, params, context, row)
        if state in _KNOWN_ORDER_STATES:
            if (
                not isinstance(row.get("order_ref"), str)
                or not row.get("order_ref")
                or not isinstance(row.get("source"), str)
                or not row.get("source")
            ):
                raise UnknownOutcome(cid, "按键查询行缺 order_ref/source", context=context)
            return _receipt_from(row, params, context=context, reconciled=True, raw=row)
        raise UnknownOutcome(cid, f"按键查询状态 {state or 'unknown'}", context=context)

    async def get_order_by_client_id(self, account: str, client_order_id: str) -> dict[str, Any]:
        """按键查询（account 显式必填，不从键派生）；未知键或跨账户抛 CommandError(code=empty)。"""
        acct = _require_account(account)
        cid = client_order_id if type(client_order_id) is str else (
            str.__str__(client_order_id) if isinstance(client_order_id, str) else client_order_id
        )
        return await self._rest_cmd(
            "get_order_by_client_id",
            {"account": acct, "client_order_id": cid},
        )

    async def cancel_order(self, account: str, order_id: str) -> dict[str, Any]:
        """显式账户撤单（服务端校验订单归属；跨账户回 malformed 不泄漏、不撤单）。"""
        acct = _require_account(account)
        oid = _require_order_id(order_id)
        return await self._rest_cmd("cancel_order", {"account": acct, "order_id": oid})

    # ------------------------------------------------------------- REST 传输（内部）与账户域读

    async def _rest_get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """内部 GET 信封传输（401/403 → GateDenied；其余非 2xx/ok=false → CommandError）。

        严格校验信封 v/type/req_id/cmd/ok 与 data/error 互斥，不再把残缺或非 dict ``data`` 静默变 ``{}``。
        """
        rsp = await self._http_send("GET", path, params=params)
        if rsp.status_code == 401:
            raise _gate_denied(rsp, "unauthorized")
        if rsp.status_code == 403:
            raise _gate_denied(rsp, "forbidden")
        if rsp.status_code >= 400:
            raise CommandError(
                f"http_{rsp.status_code}", _err_msg(rsp) or rsp.text, cmd=path
            )
        try:
            body = rsp.json()
        except (ValueError, httpx.DecodingError) as exc:
            raise CommandError(
                "malformed", f"应答非 JSON: {rsp.text[:200]}", cmd=path
            ) from exc
        bad = _get_envelope_invalid(body)
        if bad is not None:
            raise CommandError("malformed", f"GET {path} 应答信封无效（{bad}）", cmd=path)
        if not body["ok"]:
            p = rsp_error_payload(body)
            raise _cmd_error(
                path,
                str(p["code"]),
                str(p["message"]),
                details=p["details"],
                suggestion=p["suggestion"],
            )
        return body["data"]

    async def get_accounts(self, account: str) -> list[AccountView]:
        """指定账户资金视图（``GET /api/v1/funds?account=``，``AccountView`` 行而非配置档案）。"""
        acct = _require_account(account)
        self._check_silent("get_accounts")
        return rows_of(
            await self._rest_get("/api/v1/funds", {"account": acct}),
            "accounts", AccountView, "get_accounts",
        )

    async def get_funds(self, account: str) -> list[AccountView]:
        """指定账户资金读数（``AccountView`` 行列表；无该账户回 ``ok=true`` + ``[]``）。"""
        acct = _require_account(account)
        self._check_silent("get_funds")
        return rows_of(
            await self._rest_get("/api/v1/funds", {"account": acct}),
            "accounts", AccountView, "get_funds",
        )

    async def get_positions(self, account: str) -> list[PositionRow]:
        acct = _require_account(account)
        self._check_silent("get_positions")
        return rows_of(
            await self._rest_get("/api/v1/positions", {"account": acct}),
            "positions", PositionRow, "get_positions",
        )

    async def get_position_details(self, account: str) -> list[PositionDetail]:
        acct = _require_account(account)
        self._check_silent("get_position_details")
        return rows_of(
            await self._rest_get("/api/v1/position_details", {"account": acct}),
            "details", PositionDetail, "get_position_details",
        )

    async def get_orders(
        self,
        account: str,
        status: str | None = None,
        source: str | None = None,
    ) -> list[Order]:
        acct = _require_account(account)
        params = {
            k: v
            for k, v in {"account": acct, "status": status, "source": source}.items()
            if v
        }
        self._check_silent("get_orders")
        return rows_of(
            await self._rest_get("/api/v1/orders", params),
            "orders", Order, "get_orders",
        )

    async def get_order(self, account: str, order_id: str) -> Order:
        """按 (account, order_id) 查单（显式 account 必填）；跨账户/无此单抛 CommandError(code=empty)。"""
        acct = _require_account(account)
        oid = _require_order_id(order_id)
        data = await self._rest_cmd("get_order", {"account": acct, "order_id": oid})
        return one_row_of(data, Order, "get_order")

    async def get_trades(self, account: str) -> list[Trade]:
        acct = _require_account(account)
        self._check_silent("get_trades")
        return rows_of(
            await self._rest_get("/api/v1/trades", {"account": acct}),
            "trades", Trade, "get_trades",
        )

    async def get_account_instruments(
        self, account: str, channel: str
    ) -> list[AccountInstrument]:
        """账户合约表（``account`` 与 ``channel`` 均必填显式，去 ``"ctp"`` 默认）；直接返回 ``instruments`` 行列表。"""
        acct = _require_account(account)
        ch = self._require_channel(channel)
        self._check_silent("get_account_instruments")
        return rows_of(
            await self._rest_get(
                "/api/v1/account_instruments", {"channel": ch, "account": acct}
            ),
            "instruments", AccountInstrument, "get_account_instruments",
        )

    # ------------------------------------------------------------- 交易读面


def _cmd_error(
    cmd: str,
    code: str,
    message: str,
    *,
    details: Any = None,
    suggestion: Any = None,
) -> CommandError:
    d = details if isinstance(details, dict) else None
    s = suggestion if isinstance(suggestion, str) else None
    if cmd == "place_order":
        if code == "inconsistent":
            return PlaceOrderInconsistentError(code, message, details=d, suggestion=s)
        return PlaceOrderError(code, message, details=d, suggestion=s)
    if code == "inconsistent":
        return SyncInconsistentError(code, message, cmd=cmd, details=d, suggestion=s)
    if code == "unsupported":
        return UnsupportedFeature(code, message, cmd=cmd, details=d, suggestion=s)
    if code == "subscription_limit":
        return SubscriptionLimitError(code, message, cmd=cmd, details=d, suggestion=s)
    return CommandError(code, message, cmd=cmd, details=d, suggestion=s)


_REJECTED_STATES = frozenset({"rejected", "risk_rejected"})
_KNOWN_ORDER_STATES = frozenset(
    {"accepted", "submitted", "reported", "filled", "part_filled", "cancelled"}
)


def _order_rejected_error(
    state: str,
    params: dict[str, Any],
    context: RetryContext,
    row: dict[str, Any] | None = None,
    *,
    deduped: bool = False,
) -> PlaceOrderError:
    details: dict[str, Any] = {
        "account": context.account,
        "op": "place_order",
        "reason": f"订单已拒绝（state={state}）",
        "client_order_id": context.client_order_id,
        "state": state,
    }
    if isinstance(row, dict):
        for key in ("order_ref", "order_id"):
            if row.get(key) is not None:
                details[key] = row[key]
    if deduped:
        details["deduped"] = True
    return PlaceOrderError(
        state,
        f"订单已拒绝（state={state}）",
        context.client_order_id,
        details=details,
    )


def _parse_place_response(
    data: dict[str, Any],
    params: dict[str, Any],
    context: RetryContext,
) -> PlaceReceipt | None:
    """校验 place_order 受理/重放应答；缺字段或身份错配返回 None（交按键对账）。"""
    if not isinstance(data, dict):
        return None
    accepted = data.get("accepted")
    order_ref = data.get("order_ref")
    state = data.get("state")
    source = data.get("source")
    if (
        accepted is not True
        or not isinstance(order_ref, str)
        or not order_ref
        or not isinstance(state, str)
        or not state
        or not isinstance(source, str)
        or not source
        or data.get("client_order_id") != context.client_order_id
    ):
        return None
    if state in _REJECTED_STATES:
        raise _order_rejected_error(
            state, params, context, data, deduped=data.get("deduped") is True
        )
    if state == "unknown":
        raise UnknownOutcome(
            context.client_order_id,
            "同键重放镜像状态 unknown（未决，先按键复核）",
            context=context,
        )
    if state not in _KNOWN_ORDER_STATES:
        return None
    return _receipt_from(data, params, context=context)


def _context_values(ctx: RetryContext) -> tuple[Any, ...]:
    return (
        ctx.account, ctx.client_order_id, ctx.inst, ctx.direction,
        ctx.offset, ctx.order_type, ctx.price, ctx.volume,
    )


def _get_envelope_invalid(out: Any) -> str | None:
    """GET 信封校验（服务端 GET req_id 固定 "-"，cmd 为各端点标识，故只校验为字符串）。"""
    if not isinstance(out, dict):
        return "非对象"
    if type(out.get("v")) is not int or out["v"] != 1:
        return "v 非 1"
    if out.get("type") != "rsp":
        return "type 非 rsp"
    if not isinstance(out.get("req_id"), str) or not isinstance(out.get("cmd"), str):
        return "缺 req_id/cmd 字符串"
    ok = out.get("ok")
    if not isinstance(ok, bool):
        return "缺少布尔 ok"
    if ok:
        if not isinstance(out.get("data"), dict):
            return "成功信封缺少 data 对象"
        if "error" in out:
            return "成功信封同时携带 error"
        return None
    err = out.get("error")
    if not isinstance(err, dict):
        return "错误信封缺少 error 对象"
    if not isinstance(err.get("code"), str) or not err["code"].strip():
        return "错误信封缺少 error.code"
    if not isinstance(err.get("message"), str):
        return "错误信封缺少 error.message"
    if "data" in out:
        return "错误信封同时携带 data"
    return None


def _envelope_invalid(out: Any, req_id: str, cmd: str) -> str | None:
    """应答信封身份/互斥/类型校验；返回 None 表示合法。"""
    if not isinstance(out, dict):
        return "非对象"
    if type(out.get("v")) is not int or out["v"] != 1:
        return "v 非 1"
    if out.get("type") != "rsp":
        return "type 非 rsp"
    if out.get("req_id") != req_id:
        return "req_id 与请求不一致"
    if out.get("cmd") != cmd:
        return "cmd 与请求不一致"
    ok = out.get("ok")
    if not isinstance(ok, bool):
        return "缺少布尔 ok"
    if ok:
        if not isinstance(out.get("data"), dict):
            return "成功信封缺少 data 对象"
        if "error" in out:
            return "成功信封同时携带 error"
        return None
    err = out.get("error")
    if not isinstance(err, dict):
        return "错误信封缺少 error 对象"
    if not isinstance(err.get("code"), str) or not err["code"].strip():
        return "错误信封缺少 error.code"
    if not isinstance(err.get("message"), str):
        return "错误信封缺少 error.message"
    if "data" in out:
        return "错误信封同时携带 data"
    return None


def _context_from_params(params: dict[str, Any]) -> RetryContext:
    return RetryContext(
        account=str(params["account"]),
        client_order_id=str(params["client_order_id"]),
        inst=str(params["inst"]),
        direction=str(params["direction"]),
        offset=params.get("offset"),
        order_type=str(params["order_type"]),
        price=float(params["price"]),
        volume=int(params["volume"]),
    )


def _receipt_from(
    data: dict[str, Any],
    params: dict[str, Any],
    *,
    context: RetryContext,
    reconciled: bool = False,
    raw: dict[str, Any] | None = None,
) -> PlaceReceipt:
    return PlaceReceipt(
        order_ref=str(data.get("order_ref", "")),
        client_order_id=context.client_order_id,
        state=str(data.get("state", "accepted")),
        source=str(data.get("source", "")),
        deduped=data.get("deduped") is True,
        reconciled=reconciled,
        raw=raw if raw is not None else data,
        account=context.account,
        inst=context.inst,
        direction=context.direction,
        offset=context.offset,
        order_type=context.order_type,
        price=context.price,
        volume=context.volume,
        _retry_context=context,
    )


def _gate_denied(rsp: httpx.Response, code: str) -> GateDenied:
    try:
        body = rsp.json()
    except ValueError:
        return GateDenied(code, rsp.text)
    payload = rsp_error_payload(body if isinstance(body, dict) else {})
    return GateDenied(
        code,
        str(payload["message"]) or rsp.text,
        details=payload["details"],
        suggestion=payload["suggestion"],
    )


def _err_msg(rsp: httpx.Response) -> str:
    try:
        body = rsp.json()
        err = body.get("error") or {}
        return str(err.get("message", rsp.text))
    except ValueError:
        return rsp.text


def dumps(frame: dict[str, Any]) -> str:
    """调试用：帧 JSON 序列化（ensure_ascii=False 与服务端同形）。"""
    return json.dumps(frame, ensure_ascii=False)
