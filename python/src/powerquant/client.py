"""PQClient —— 信封 v1 REST-first + WS 事件流客户端（连接 / 订阅 / 幂等下单 / 断线恢复）。

0.3.0 通道口径（BREAKING）：
- 身份 = token id；WS 鉴权走子协议 ``Sec-WebSocket-Protocol: pq.v1,
  pq-token.<base64url(token)>``（不再使用 ``?token=`` / 握手头）；
- REST 恒带 ``Authorization: Bearer <token>``；
- ``hello`` 只发 ``md_source``（不再声明 ``strategy_id`` / ``instance_id``）；
- 全部命令（下单/撤单/查询/token 管理）默认走 REST ``POST /api/v1/cmd``（GET
  查询走既有 ``/api/v1/*``），与界面/CLI 同一命令面；
- WS 只保留 hello / subscribe / unsubscribe / ping + 事件接收与补发；
- ``subscribe`` 支持 ``filter{account,asset,kind}``（pre-seq 会话级配置）；
- 断线纪律落在本类行为里：重连自动 ``hello`` + ``subscribe``（同 session、
  last_seq 续传）；``gap.advice=replay`` 补发期间不一致态；``full_resync`` 或
  未知 advice → REST 快照校准（三路任一失败保持不一致态、失败原因进 on_resync
  载荷）；一致前 :meth:`place_order` 拒（一致性守卫）；
- 下单分歧窗口（服务端 timeout/unreachable、本地请求超时/传输异常）：自动按键
  查询对账；仍未知 → 抛 :class:`UnknownOutcome`（**不自动补发第二笔**）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import httpx
import websockets

from .errors import (
    CommandError,
    GateDenied,
    InconsistentStateError,
    PlaceOrderError,
    UnknownOutcome,
)
from .idempotency import ClientOrderIdGenerator
from .protocol import (
    Event,
    Req,
    Rsp,
    build_hello_params,
    build_subscribe_params,
    parse_frame,
    validate_filter,
    validate_pattern,
    ws_subprotocols,
)

log = logging.getLogger("powerquant")

#: 分歧窗口错误码（place_order 应答错误码属此 → 成败未知）。
#: 代理层 502/503/504 属请求可能已送达服务端的分歧窗口。
_DIVERGENT_CODES = (
    "timeout",
    "unreachable",
    "http_502",
    "http_503",
    "http_504",
)

#: 选源词表（hello.md_source / REST source 同词表；词表外客户端即拒）。
_MD_SOURCES = ("auto", "local", "official")


class _DefaultLimit:
    """区分 limit 未显式传入与显式 limit=100（repr 与旧签名缺省一致）。"""

    __slots__ = ()

    def __repr__(self) -> str:
        return "100"


_DEFAULT_LIMIT: Any = _DefaultLimit()

#: 仅允许走 WS 的命令（0.2.0 契约：WS 命令面只剩这四条）。
_WS_ONLY_CMDS = frozenset({"hello", "subscribe", "unsubscribe", "ping"})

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


def _ts_ms(value: Any, key: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} 须为非负整数 epoch 毫秒: {value!r}")
    return value


def _cb_name(fn: Any) -> str:
    return getattr(fn, "__qualname__", None) or getattr(fn, "__name__", None) or repr(fn)


EventCallback = Callable[[Event], Awaitable[None]]
ResyncCallback = Callable[[dict[str, Any]], Awaitable[None]]
StateCallback = Callable[[bool], Awaitable[None]]


@dataclass(slots=True)
class PlaceReceipt:
    """place_order 受理回执（受理 ≠ 成交；终态以事件与查询为准）。

    0.2.0 additive：携带原单参数，供 :meth:`PQClient.retry_place_order` 无
    overrides 时完整还原原单。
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


@dataclass(slots=True)
class ClientConfig:
    ws_url: str
    rest_base: str | None = None
    token: str | None = None
    session: str | None = None  # 断线续传/幂等键前缀；None = 自动生成
    request_timeout: float = 15.0
    max_backoff: float = 15.0
    ping_timeout: float = 30.0  # 入站帧静默上限（0 = 关闭静默判死）
    md_source: str | None = None  # hello.md_source 偏好（None/空串 = 不带，落服务端设置默认）


def _rest_base_of(ws_url: str, rest_base: str | None) -> str:
    if rest_base:
        return rest_base.rstrip("/")
    p = urlparse(ws_url)
    scheme = "https" if p.scheme == "wss" else "http"
    return f"{scheme}://{p.netloc}"


class PQClient:
    """单一连接的 PowerQuant 策略客户端（REST 命令 + WS 事件流）。

    用法::

        client = PQClient(cfg)
        client.add_event_handler(on_event)
        await client.start(["fut.tick:rb2705.SHFE"])
        ...
        await client.close()
    """

    def __init__(self, config: ClientConfig) -> None:
        self.cfg = config
        self.md_source = _check_source(config.md_source, "md_source")
        self.rest = _rest_base_of(config.ws_url, config.rest_base)
        #: 事件续传基线键（缺省自动生成，连接实例内稳定）。
        self.session: str = config.session or f"pq-{uuid.uuid4().hex[:8]}"
        self.last_seq: int = 0
        self.topics: list[str] = []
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
        self._inflight: set[asyncio.Task[Any]] = set()
        self._cid = ClientOrderIdGenerator(self.session)
        self._ws: websockets.WebSocketClientProtocol | None = None
        self._reader: asyncio.Task[None] | None = None
        self._running = False
        self._closing = False
        self._closed = False
        self._last_rx = 0.0
        self._replay_remaining = 0
        self._needs_resync = False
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

    async def start(
        self,
        topics: list[str],
        filter: dict[str, Any] | None = None,
        *,
        resync_on_start: bool = True,
    ) -> None:
        """连接 WS → hello → subscribe →（REST 快照校准）→ 就绪。

        启动序（0.2.0）：hello → subscribe 建流 → REST 快照校准 → 成功才置
        ``consistent=True``；校准失败保持不一致态（on_resync 载荷带 failed/partial）。
        ``filter`` 为 pre-seq 会话级订阅过滤（account/asset/kind；切换须重订阅）。
        """
        self.topics = list(topics)
        for t in self.topics:
            validate_pattern(t)
        self.filter = validate_filter(filter) if filter is not None else None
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
        self._closing = True
        self._running = False
        ws = self._ws
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        reader = self._reader
        if reader is not None:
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

    async def _supervise(self) -> None:
        """连接监督：断线指数退避重连（0.5s 起，上限 cfg.max_backoff）。"""
        backoff = 0.5
        while self._running:
            try:
                await self._connect_once()
                backoff = 0.5  # 成功会话后重置
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 —— 监督循环兜底
                log.warning("连接中断：%s（%.1fs 后重连）", exc, backoff)
            self._set_connected(False)
            if not self._running:
                return
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.cfg.max_backoff)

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
                self._last_rx = asyncio.get_running_loop().time()
                # ⓪ 帧泵先行（hello/subscribe 的应答也经泵分发；否则应答滞留 socket）
                pump = asyncio.create_task(self._pump(ws))
                try:
                    # ① hello：0.3.0 不声明身份，只带 md_source（缺省不带）
                    hello_params = build_hello_params(md_source=self.md_source)
                    self.identity = await self._ws_request("hello", hello_params)
                    self._set_connected(True)
                    # ② subscribe：session + last_seq 续传；gap 判定 → 校准
                    await self._do_subscribe(on_connect=True)
                    self._ready = True
                    # ③ 帧泵跑到连接关闭（补发/事件/应答都在泵里推进）
                    await pump
                finally:
                    pump.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await pump
        finally:
            self._ws = None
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
                fut = self._pending.pop(frame.req_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(frame)
                    # 让等待方（如 subscribe 应答后的 gap 处置）先跑一步——
                    # 否则紧随其后的 replay 帧会在 gap 计数建立前被误判为实时帧
                    await asyncio.sleep(0)
                continue
            await self._on_event(frame)

    async def _on_event(self, ev: Event) -> None:
        # 控制面会话可用信号（desktop note_status → hq.channel:<id> push_direct，
        # seq=0/replay=true）；不占补发计数、不进业务回调。
        if ev.topic.startswith("hq.channel:"):
            code = ev.data.get("code")
            if code == "channel_stopped":
                self.silent = True
                self._set_consistent(False)
            elif code == "channel_resumed":
                # 校准完成前保持静默（下单沿用卡 D trading_session_offline 快速失败）
                await self.resync(reason="channel_resumed")
                if self.consistent:
                    self.silent = False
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
                        await self.resync(reason="startup")
                    else:
                        log.info("缺口补发完成（seq=%d）——恢复一致态", self.last_seq)
                        self._set_consistent(True)
            else:
                # 首个实时帧即到：补发窗口已耗尽（服务端按 seq 补发，先到实时帧
                # 说明补发计数与实际不符）——保守转 full_resync 校准
                log.warning("补发计数未满即见实时帧——转 REST 快照校准")
                self._replay_remaining = 0
                await self.resync(reason="replay-short")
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

    async def _do_subscribe(self, *, on_connect: bool) -> dict[str, Any]:
        params = build_subscribe_params(
            self.topics,
            session=self.session,
            filter=self.filter,
            last_seq=self.last_seq,
        )
        rsp = await self._ws_request("subscribe", params)
        await self._handle_gap(rsp.get("gap") or {}, on_connect=on_connect)
        return rsp

    async def _handle_gap(self, gap: dict[str, Any], *, on_connect: bool) -> None:
        """subscribe 应答的 gap 判定处置（replay / full_resync / 无缺口）。"""
        advice = gap.get("advice")
        if not gap or advice == "none":
            if on_connect and self._needs_resync:
                await self.resync(reason="startup")
            else:
                self._set_consistent(True)
            return
        if advice == "replay":
            replayed = int(gap.get("replayed") or 0)
            self._replay_remaining = replayed
            self._set_consistent(False)
            log.info("缺口补发中：%d 帧（不一致态——禁止下单直至补完）", replayed)
            if replayed == 0:
                if self._needs_resync:
                    await self.resync(reason="startup")
                else:
                    self._set_consistent(True)
        elif advice == "full_resync":
            self._set_consistent(False)
            await self.resync(reason="full_resync")
        else:
            log.warning("未知 gap.advice=%r——按 full_resync 保守校准", advice)
            self._set_consistent(False)
            await self.resync(reason="full_resync")

    async def resync(self, *, reason: str) -> dict[str, Any]:
        """REST 快照校准：accounts / positions / orders 三路；任一路失败 →
        ``consistent=False`` 且失败原因进 on_resync 载荷（partial/failed）。
        三路全成才恢复一致态；不再静默吞失败。"""
        snapshot: dict[str, Any] = {"reason": reason, "ts_client": None}
        failed: list[str] = []
        errors: dict[str, str] = {}
        for key, path, field in (
            ("accounts", "/api/v1/accounts", "accounts"),
            ("positions", "/api/v1/positions", "positions"),
            ("orders", "/api/v1/orders", "orders"),
        ):
            try:
                snapshot[key] = (await self._rest_get(path)).get(field, [])
            except Exception as exc:  # noqa: BLE001 —— 逐路记录，不吞
                failed.append(key)
                errors[key] = f"{type(exc).__name__}: {exc}"
                snapshot[key] = []
        snapshot["ts_client"] = int(time.time() * 1000)
        snapshot["partial"] = bool(failed)
        snapshot["failed"] = failed
        snapshot["errors"] = errors
        for fn in list(self._resync_handlers):
            try:
                await self._invoke(fn, snapshot)
            except Exception:  # noqa: BLE001
                log.exception("resync 回调异常（%s）", _cb_name(fn))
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
        return snapshot

    def _set_consistent(self, value: bool) -> None:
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

    def _fail_pending(self, message: str) -> None:
        for req_id, fut in list(self._pending.items()):
            if not fut.done():
                fut.set_exception(ConnectionError(message))
        self._pending.clear()

    # ------------------------------------------------------------- 传输层

    async def _ws_request(self, cmd: str, params: dict[str, Any]) -> dict[str, Any]:
        """内部 WS 命令往返（仅 hello/subscribe/unsubscribe/ping）。"""
        req = Req(cmd=cmd, params=params)
        fut: asyncio.Future[Rsp] = asyncio.get_running_loop().create_future()
        self._pending[req.req_id] = fut
        ws = self._ws
        if ws is None:
            self._pending.pop(req.req_id, None)
            raise ConnectionError("WS 未连接")
        try:
            await ws.send(req.to_json())
            rsp = await asyncio.wait_for(fut, self.cfg.request_timeout)
        except asyncio.TimeoutError:
            self._pending.pop(req.req_id, None)
            raise
        if rsp.ok:
            return rsp.data or {}
        err = rsp.error or {}
        raise CommandError(
            str(err.get("code", "unknown")),
            str(err.get("message", "")),
            cmd=cmd,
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
        rsp = await self._http_send("POST", "/api/v1/cmd", json=body)
        if rsp.status_code == 401:
            raise GateDenied("unauthorized", _err_msg(rsp))
        if rsp.status_code == 403:
            raise GateDenied("forbidden", _err_msg(rsp))
        if rsp.status_code >= 400:
            raise _cmd_error(cmd, f"http_{rsp.status_code}", _err_msg(rsp) or rsp.text)
        try:
            out = rsp.json()
        except ValueError as exc:
            raise _cmd_error(cmd, "malformed", f"应答非 JSON: {rsp.text[:200]}") from exc
        if not isinstance(out, dict) or not out.get("ok"):
            err = (out.get("error") if isinstance(out, dict) else None) or {}
            raise _cmd_error(
                cmd,
                str(err.get("code", "malformed")),
                str(err.get("message", "")),
            )
        data = out.get("data")
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------- 命令面

    async def request(
        self,
        cmd: str,
        params: dict[str, Any] | None = None,
        *,
        transport: str = "rest",
    ) -> dict[str, Any]:
        """通用命令；默认走 REST ``POST /api/v1/cmd``。

        ``transport="ws"`` 仅合法于 hello / subscribe / unsubscribe / ping；
        其余命令本地抛 :class:`CommandError`（不发网络）。
        失败抛 :class:`PlaceOrderError`（place_order）或 :class:`CommandError`。
        """
        if transport not in ("rest", "ws"):
            raise ValueError(f"transport 须为 'rest' 或 'ws'，收到 {transport!r}")
        if transport == "ws":
            if cmd not in _WS_ONLY_CMDS:
                raise CommandError(
                    "malformed",
                    f"命令 {cmd!r} 不允许走 WS（WS 仅保留 hello/subscribe/unsubscribe/ping）",
                    cmd=cmd,
                )
            return await self._ws_request(cmd, params or {})
        return await self._rest_cmd(cmd, params or {})

    async def subscribe(
        self,
        topics: list[str],
        filter: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """订阅 topics（整体替换；内部走 WS，用户无感）。

        ``filter`` 为 pre-seq 会话级过滤（account/asset/kind；字段内 OR、字段间
        AND）；省略 = 不约束。filter 变更即重订阅，会话补发窗清空触发 full_resync。
        """
        self.topics = list(topics)
        for t in self.topics:
            validate_pattern(t)
        self.filter = validate_filter(filter) if filter is not None else None
        return await self._do_subscribe(on_connect=False)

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
        return data

    async def place_order(
        self,
        *,
        account: str,
        inst: str,
        direction: str,
        offset: str = "open",
        order_type: str = "gfd",
        price: float | None = None,
        volume: int,
        client_order_id: str | None = None,
    ) -> PlaceReceipt:
        """幂等下单（默认 REST ``POST /api/v1/cmd``）。

        - ``client_order_id`` 缺省自动生成（``<session>/<yyyymmdd>/<rand6>/<seq:04d>``）；
        - :attr:`consistent` False（缺口补发 / 重同步中）→ 拒
          :class:`InconsistentStateError`（状态一致前禁止下单）；
        - 市价单：``order_type="market"`` 且 ``price=None``（线缆发送 0.0 = 服务端
          参考最新价）；非市价单 ``price=None`` 本地 ValueError；
        - 受理 → :class:`PlaceReceipt`（state=accepted，deduped 标记幂等命中）；
        - 风控/参数/交易会话未连接拒 → :class:`PlaceOrderError`
          （risk_rejected/malformed/trading_session_offline/...）；
          ``trading_session_offline`` = 账户网关未连接前置快速失败（不占幂等键、
          不扣风控预留），按提示自动登录或 ``account_connect`` 后同键重试；
        - 分歧窗口（服务端 timeout/unreachable、代理 502/503/504、本地超时/传输异常）→ 自动按键
          查询对账：确认受理则返回 ``reconciled=True`` 回执；仍未知 →
          :class:`UnknownOutcome`（**不自动补发**；持同一键显式重试安全）。
        - 同键重试时 overrides 不生效（服务端去重返回原单），改价须换 client_order_id。
        """
        self._check_silent("place_order")
        if not self.consistent:
            raise InconsistentStateError(
                "事件流未一致（缺口补发/重同步未完成）——状态一致前禁止下单"
            )
        if price is None:
            if order_type != "market":
                raise ValueError("非市价单须提供 price（市价单 order_type='market' 可 price=None）")
            wire_price = 0.0
        else:
            wire_price = float(price)
        cid = client_order_id or self._cid.next_id()
        params: dict[str, Any] = {
            "account": account,
            "inst": inst,
            "direction": direction,
            "offset": offset,
            "order_type": order_type,
            "price": wire_price,
            "volume": volume,
            "client_order_id": cid,
        }
        return await self._submit_order(params)

    async def _submit_order(self, params: dict[str, Any]) -> PlaceReceipt:
        cid = str(params["client_order_id"])
        account = str(params["account"])
        if not self.consistent:
            raise InconsistentStateError("事件流未一致——状态一致前禁止下单")
        try:
            data = await self._rest_cmd("place_order", params)
        except PlaceOrderError as exc:
            exc.client_order_id = cid
            if exc.code in _DIVERGENT_CODES:
                return await self._reconcile(account, cid, params)
            raise
        except (asyncio.TimeoutError, httpx.TimeoutException, httpx.TransportError):
            log.warning("place_order 本地超时/传输异常——进入分歧窗口按键对账（cid=%s）", cid)
            return await self._reconcile(account, cid, params)
        return _receipt_from(data, params)

    async def retry_place_order(
        self, receipt_or_cid: PlaceReceipt | str, **overrides: Any
    ) -> PlaceReceipt:
        """断线后重试：**必须**持同一 client_order_id（同键重试不会产生第二笔
        柜台单）。传 :class:`PlaceReceipt` 且无 overrides 时完整还原原单参数；
        overrides 覆盖 price/volume/order_type 等。
        同键重试时 overrides 不生效（服务端去重返回原单），改价须换 client_order_id。"""
        allowed = {
            "account",
            "inst",
            "direction",
            "offset",
            "order_type",
            "price",
            "volume",
        }
        bad = set(overrides) - allowed
        if bad:
            raise ValueError(f"retry_place_order 不支持的覆盖字段: {sorted(bad)}")
        if isinstance(receipt_or_cid, PlaceReceipt):
            cid = receipt_or_cid.client_order_id
            base: dict[str, Any] = {
                k: getattr(receipt_or_cid, k)
                for k in (
                    "account",
                    "inst",
                    "direction",
                    "offset",
                    "order_type",
                    "price",
                    "volume",
                )
            }
        else:
            cid = receipt_or_cid
            base = {}
        if not cid:
            raise ValueError("重试须有 client_order_id")
        base.update(overrides)
        if not base.get("offset"):
            base["offset"] = "open"
        if not base.get("order_type"):
            base["order_type"] = "gfd"
        missing = [
            k
            for k in ("account", "inst", "direction", "volume")
            if base.get(k) in (None, "")
        ]
        if base.get("price") is None:
            if base["order_type"] == "market":
                base["price"] = 0.0
            else:
                missing.append("price")
        if missing:
            raise ValueError(
                f"重试缺少原单参数 {missing}——传 PlaceReceipt 或显式传入（空默认不再产生非法单）"
            )
        params = {
            "account": str(base["account"]),
            "inst": str(base["inst"]),
            "direction": str(base["direction"]),
            "offset": str(base["offset"]),
            "order_type": str(base["order_type"]),
            "price": float(base["price"]),
            "volume": int(base["volume"]),
            "client_order_id": str(cid),
        }
        return await self._submit_order(params)

    async def _reconcile(
        self, account: str, cid: str, params: dict[str, Any] | None = None
    ) -> PlaceReceipt:
        """分歧窗口对账：按键查询确认受理形态；仍未知 → UnknownOutcome。"""
        try:
            row = await self.get_order_by_client_id(account, cid)
        except Exception as exc:  # noqa: BLE001 —— 查询失败统一归 UnknownOutcome
            code = getattr(exc, "code", None) or type(exc).__name__
            detail = "按键查询无记录（受理镜像未建）" if code == "empty" else f"按键查询失败（{code}）"
            raise UnknownOutcome(cid, detail) from exc
        state = str(row.get("state", "unknown"))
        if state in _INFORMED_STATES:
            return _receipt_from(
                {
                    "order_ref": row.get("order_ref", ""),
                    "client_order_id": cid,
                    "state": state,
                    "source": row.get("source", ""),
                    "deduped": False,
                },
                params or {"account": account, "client_order_id": cid},
                reconciled=True,
                raw=row,
            )
        raise UnknownOutcome(cid, f"按键查询状态 {state}")

    async def get_order_by_client_id(self, account: str, client_order_id: str) -> dict[str, Any]:
        """按键查询（account 由调用方显式给出，不从键派生）；未知键抛
        CommandError(code=empty)。"""
        return await self._rest_cmd(
            "get_order_by_client_id",
            {"account": account, "client_order_id": client_order_id},
        )

    async def cancel_order(self, order_id: str) -> dict[str, Any]:
        return await self._rest_cmd("cancel_order", {"order_id": order_id})

    async def get_strategies(self) -> list[dict[str, Any]]:
        """连接快照（握手验签连接注册表；行形状 token_id/name/session/...）。"""
        data = await self._rest_cmd("get_strategies")
        return list(data.get("strategies", []))

    # ------------------------------------------------------------- Token 管理（admin 级）

    async def create_token(
        self,
        id: str,
        *,
        name: str | None = None,
        permission: str | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        """新建 token（admin；缺省 permission=readonly；id 新建执法）。"""
        params: dict[str, Any] = {"id": id}
        if name is not None:
            params["name"] = name
        if permission is not None:
            params["permission"] = permission
        if token is not None:
            params["token"] = token
        return await self._rest_cmd("token_create", params)

    async def get_tokens(self) -> list[dict[str, Any]]:
        """列出 token 行（admin；行不含 secret）。"""
        data = await self._rest_cmd("get_tokens")
        return list(data.get("tokens", []))

    async def update_token(
        self,
        id: str,
        *,
        name: str | None = None,
        permission: str | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        """更新 token 名称/权限/轮换密钥（admin；id 不可改）。"""
        params: dict[str, Any] = {"id": id}
        if name is not None:
            params["name"] = name
        if permission is not None:
            params["permission"] = permission
        if token is not None:
            params["token"] = token
        return await self._rest_cmd("token_update", params)

    async def get_token_secret(self, id: str) -> dict[str, Any]:
        """取 token 明文（admin 级唯一出声面；命令 token_secret_get）。"""
        return await self._rest_cmd("token_secret_get", {"id": id})

    async def revoke_token(self, id: str) -> dict[str, Any]:
        """撤销 token（admin；墓碑保留、id 永不复用）。"""
        return await self._rest_cmd("token_revoke", {"id": id})

    async def delete_token(self, id: str) -> dict[str, Any]:
        """物理删除 token（admin；不留墓碑、id 可复用；保留/保护行拒）。"""
        return await self._rest_cmd("token_delete", {"id": id})

    # ------------------------------------------------------------- REST 面

    async def rest_get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """GET 查询（信封 Rsp）；401/403 → :class:`GateDenied`，其余非 2xx /
        ok=false → :class:`CommandError`。静默期间拒交易查询。"""
        self._check_silent()
        return await self._rest_get(path, params)

    async def _rest_get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        rsp = await self._http_send("GET", path, params=params)
        if rsp.status_code == 401:
            raise GateDenied("unauthorized", _err_msg(rsp))
        if rsp.status_code == 403:
            raise GateDenied("forbidden", _err_msg(rsp))
        if rsp.status_code >= 400:
            raise CommandError(
                f"http_{rsp.status_code}", _err_msg(rsp) or rsp.text, cmd=path
            )
        try:
            body = rsp.json()
        except ValueError as exc:
            raise CommandError(
                "malformed", f"应答非 JSON: {rsp.text[:200]}", cmd=path
            ) from exc
        if not isinstance(body, dict) or not body.get("ok"):
            err = (body.get("error") if isinstance(body, dict) else None) or {}
            raise CommandError(
                str(err.get("code", "malformed")),
                str(err.get("message", "")),
                cmd=path,
            )
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def rest_cmd(self, cmd: str, params: dict[str, Any]) -> dict[str, Any]:
        """POST /api/v1/cmd（与界面同一命令面；REST 恒带 Authorization: Bearer）。"""
        return await self._rest_cmd(cmd, params)

    async def get_accounts(self) -> list[dict[str, Any]]:
        return list((await self.rest_get("/api/v1/accounts")).get("accounts", []))

    async def get_positions(self, account: str | None = None) -> list[dict[str, Any]]:
        params = {"account": account} if account else None
        return list((await self.rest_get("/api/v1/positions", params)).get("positions", []))

    async def get_position_details(self, account: str | None = None) -> list[dict[str, Any]]:
        params = {"account": account} if account else None
        return list(
            (await self.rest_get("/api/v1/position_details", params)).get("details", [])
        )

    async def get_orders(
        self,
        account: str | None = None,
        status: str | None = None,
        source: str | None = None,
    ) -> list[dict[str, Any]]:
        params = {
            k: v
            for k, v in {"account": account, "status": status, "source": source}.items()
            if v
        }
        return list((await self.rest_get("/api/v1/orders", params or None)).get("orders", []))

    async def get_order(self, order_id: str) -> dict[str, Any]:
        """按 order_id 查单（REST cmd 直发）；无此单抛 CommandError(code=empty)。"""
        return await self._rest_cmd("get_order", {"order_id": order_id})

    async def get_trades(self, account: str | None = None) -> list[dict[str, Any]]:
        params = {"account": account} if account else None
        return list((await self.rest_get("/api/v1/trades", params)).get("trades", []))

    async def get_account_instruments(
        self, channel: str = "ctp", account: str | None = None
    ) -> list[dict[str, Any]]:
        params = {"channel": channel}
        if account:
            params["account"] = account
        return list(
            (await self.rest_get("/api/v1/account_instruments", params)).get("instruments", [])
        )

    async def quote(self, symbols: str) -> dict[str, Any]:
        return await self.rest_get("/api/v1/quote", {"symbols": symbols})

    async def kline(
        self,
        symbol: str,
        period: str = "M1",
        limit: int | None = _DEFAULT_LIMIT,
        source: str | None = None,
        *,
        begin_date: int | None = None,
        end_date: int | None = None,
        count: int | None = None,
    ) -> dict[str, Any]:
        """历史 K 线范围查询（REST ``GET /api/v1/kline``）。

        - ``limit``：正整数，缺省 100（保持旧缺省行为）；``None`` = 省略该键（不截断）。
        - ``begin_date`` / ``end_date``：epoch 毫秒，非负整数，半开 ``[begin, end)``；
          给值才进查询参数，``begin_date > end_date`` 本地拒。
        - ``source``（auto/local/official）缺省不带（服务端按 auto）。
        - ``count``：**弃用别名**（保留 ≥1 个 minor，见 ``CHANGELOG.md`` 版本政策）；
          未显式传 ``limit`` 时映射为 ``limit`` 发送；与 ``limit`` 显式同传抛
          ``ValueError``。
        - 空结果返回服务端 ``ok`` 空页（``bars: []``、``actual_begin_ts`` /
          ``actual_end_ts`` 为 ``None``），不再抛 ``empty``。
        """
        if limit is _DEFAULT_LIMIT:
            limit = _positive_int(count, "count") if count is not None else 100
        elif count is not None:
            raise ValueError("kline 的 count 已弃用，不能与 limit 同时显式传入（请改用 limit）")
        params: dict[str, str] = {"symbol": symbol, "period": period}
        if limit is not None:
            params["limit"] = str(_positive_int(limit, "limit"))
        if begin_date is not None:
            params["begin_date"] = str(_ts_ms(begin_date, "begin_date"))
        if end_date is not None:
            params["end_date"] = str(_ts_ms(end_date, "end_date"))
        if begin_date is not None and end_date is not None and begin_date > end_date:
            raise ValueError(f"begin_date 不能晚于 end_date: {begin_date} > {end_date}")
        src = _check_source(source, "source")
        if src:
            params["source"] = src
        return await self.rest_get("/api/v1/kline", params)

    # ------------------------------------------------------------- 平仓助手

    async def close_position(
        self,
        account: str,
        inst: str,
        volume: int | None = None,
        *,
        price: float | None = None,
        order_type: str | None = None,
    ) -> PlaceReceipt:
        """平仓助手：查当前持仓自动定方向/offset/手数并下单。

        缺省市价单（``price=None`` → ``order_type="market"``，线缆价 0.0 = 参考
        最新价）；给 ``price`` 时缺省限价 ``gfd``。无持仓/方向未知/手数超可平
        抛 :class:`CommandError`（不发单）。
        """
        rows = [
            r
            for r in await self.get_positions(account)
            if r.get("account") == account and r.get("inst") == inst
        ]
        if not rows:
            raise CommandError("empty", f"无持仓可平 {account}/{inst}", cmd="close_position")
        row = rows[0]
        direction = row.get("direction")
        if direction not in ("buy", "sell"):
            raise CommandError(
                "malformed",
                f"持仓方向未知，无法自动平仓 {account}/{inst}: {direction!r}",
                cmd="close_position",
            )
        total = sum(int(r.get("volume") or 0) for r in rows)
        frozen = sum(int(r.get("frozen") or 0) for r in rows)
        available = max(0, total - frozen)
        if available <= 0:
            raise CommandError("empty", f"无可用持仓可平 {account}/{inst}（冻结 {frozen}）", cmd="close_position")
        vol = available if volume is None else int(volume)
        if vol <= 0:
            raise ValueError("平仓手数须为正整数")
        if vol > available:
            raise CommandError(
                "malformed",
                f"平仓手数 {vol} 超过可平量 {available}（volume={total}, frozen={frozen}）",
                cmd="close_position",
            )
        today = int(row.get("today_position") or 0)
        if "yd_position" in row:
            yd = int(row.get("yd_position") or 0)
        else:
            yd = max(0, total - today)
        if today > 0 and vol <= today:
            offset = "close_today"
        elif yd > 0 and vol <= yd:
            offset = "close_yesterday"
        else:
            offset = "close"
        if order_type is None:
            order_type = "market" if price is None else "gfd"
        close_dir = "sell" if direction == "buy" else "buy"
        return await self.place_order(
            account=account,
            inst=inst,
            direction=close_dir,
            offset=offset,
            order_type=order_type,
            price=price,
            volume=vol,
        )

    async def flatten_all(self) -> list[PlaceReceipt]:
        """Beta：平掉当前查询到的全部可平净持仓（逐仓调 close_position）。
        已知限制：不处理多账户同合约对冲拆分，按下单时柜面持仓/风控结果为准。"""
        receipts: list[PlaceReceipt] = []
        positions = await self.get_positions()
        seen: set[tuple[str, str]] = set()
        for row in positions:
            account = str(row.get("account") or "")
            inst = str(row.get("inst") or "")
            if not account or not inst or (account, inst) in seen:
                continue
            available = int(row.get("volume") or 0) - int(row.get("frozen") or 0)
            if available <= 0:
                continue
            seen.add((account, inst))
            receipts.append(await self.close_position(account, inst, volume=available))
        return receipts


def _cmd_error(cmd: str, code: str, message: str) -> CommandError:
    if cmd == "place_order":
        return PlaceOrderError(code, message)
    return CommandError(code, message, cmd=cmd)


def _receipt_from(
    data: dict[str, Any],
    params: dict[str, Any],
    *,
    reconciled: bool = False,
    raw: dict[str, Any] | None = None,
) -> PlaceReceipt:
    return PlaceReceipt(
        order_ref=str(data.get("order_ref", "")),
        client_order_id=data.get("client_order_id") or params.get("client_order_id"),
        state=str(data.get("state", "accepted")),
        source=str(data.get("source", "")),
        deduped=bool(data.get("deduped", False)),
        reconciled=reconciled,
        raw=raw if raw is not None else data,
        account=params.get("account"),
        inst=params.get("inst"),
        direction=params.get("direction"),
        offset=params.get("offset"),
        order_type=params.get("order_type"),
        price=params.get("price"),
        volume=params.get("volume"),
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
