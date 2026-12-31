"""信封 v1 协议面（与契约同形，零发明）。

- Req `{v, req_id, cmd, params}` / Rsp `{v, type:"rsp", req_id, cmd, ok, data|error}`
  / Event `{v, type:"event", topic, ts, seq, data[, replay]}`。
- topic 词表：市场 `{asset}.{kind}:{symbol}[:{period}]`（tick/bar）；
  交易/账户 `{kind}:{symbol|account}`（order/trade/position/account，单段 head
  无 asset 前缀，旧形带前缀拒收）；通配 ``*`` 只允许订阅面最后一段整段（与服务端同源）。
- 错误码词表 additive-only（与契约同源）。
"""

from __future__ import annotations

import base64
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("powerquant")

ENVELOPE_VERSION = 1

#: topic asset 段词表（与契约词表同源）。
TOPIC_ASSETS: tuple[str, ...] = ("fut", "stock", "idx", "fund", "opt", "cont", "combo")
#: topic kind 段词表（与契约词表同源）。
TOPIC_KINDS: tuple[str, ...] = ("tick", "bar", "order", "trade", "position", "account")
#: 交易/账户类 topic kind（单段 head、无 asset 前缀；与契约词表同源）。
_TOPIC_TRADE_KINDS: tuple[str, ...] = ("order", "trade", "position", "account")

#: K 线周期词表（canonical 14 档）。
PERIODS: tuple[str, ...] = (
    "M1",
    "M2",
    "M3",
    "M4",
    "M5",
    "M10",
    "M15",
    "M30",
    "M45",
    "H1",
    "H2",
    "H3",
    "H4",
    "D1",
)

#: 错误码词表（additive-only；未知码消费方按告警处置）。
ERROR_CODES: tuple[str, ...] = (
    "unreachable",
    "timeout",
    "malformed",
    "risk_rejected",
    "write_mode",
    "whitelist",
    "meta_missing",
    "empty",
    "confirmation_required",
    "rate_limited",
    "account_invalid",
    "trading_session_offline",
    "unauthorized",
    "forbidden",
    "unsupported",
    "inconsistent",
    "subscription_limit",
)


def new_req_id() -> str:
    """请求 id（uuid4 短形）。"""
    return uuid.uuid4().hex[:12]


#: subscribe.filter 合法键（字段内 OR、字段间 AND；未知键 fail-closed）。
FILTER_KEYS: tuple[str, ...] = ("account", "asset", "kind")
#: subscribe.filter.asset / kind 取值词表（与 topic 词表同源）。
FILTER_ASSETS: tuple[str, ...] = TOPIC_ASSETS
FILTER_KINDS: tuple[str, ...] = TOPIC_KINDS

#: WS 子协议：应用协议名 + token 段前缀。
WS_PROTOCOL = "pq.v1"
WS_TOKEN_PREFIX = "pq-token."


def validate_filter(value: Any) -> dict[str, list[str]]:
    """subscribe.filter 执法（字段内 OR / 字段间 AND）。

    - 必须是对象，键仅 account / asset / kind（未知键 fail-closed）；
    - 每个值为非空字符串数组（空数组 = malformed；要全收请省略该字段）；
    - asset / kind 取值须在 topic 词表内。
    """
    if not isinstance(value, dict):
        raise ValueError("filter 须为对象（account/asset/kind）")
    unknown = [k for k in value if k not in FILTER_KEYS]
    if unknown:
        raise ValueError(f"filter 未知键: {unknown}")
    out: dict[str, list[str]] = {}
    for key, vals in value.items():
        if not isinstance(vals, (list, tuple)) or not vals:
            raise ValueError(f"filter.{key} 须为非空字符串数组")
        items: list[str] = []
        for v in vals:
            if not isinstance(v, str) or not v:
                raise ValueError(f"filter.{key} 元素须为非空字符串: {v!r}")
            items.append(v)
        if key == "asset":
            bad = [v for v in items if v not in FILTER_ASSETS]
            if bad:
                raise ValueError(f"filter.asset 词表外: {bad}")
        elif key == "kind":
            bad = [v for v in items if v not in FILTER_KINDS]
            if bad:
                raise ValueError(f"filter.kind 词表外: {bad}")
        out[key] = items
    return out


def build_hello_params(
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 hello 参数（不声明身份、不带选源偏好；仅插件 manifest）。"""
    params: dict[str, Any] = {}
    if manifest is not None:
        params["manifest"] = manifest
    return params


def build_subscribe_params(
    topics: list[str],
    session: str | None = None,
    *,
    filter: dict[str, Any] | None = None,
    last_seq: int | None = None,
    channel: str | None = None,
) -> dict[str, Any]:
    """构造 subscribe 参数（topics 整体替换；filter 为 pre-seq 会话级配置）。"""
    params: dict[str, Any] = {"topics": list(topics)}
    if session is not None:
        params["session"] = session
    if filter:
        params["filter"] = validate_filter(filter)
    if last_seq is not None and last_seq > 0:
        params["last_seq"] = int(last_seq)
    if channel:
        params["channel"] = channel
    return params


def b64url_no_pad(text: str) -> str:
    """base64url 编码（去 `=` 填充；RFC 6455 token 字符集安全）。"""
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def ws_subprotocols(token: str | None = None) -> list[str]:
    """WS 鉴权子协议报价：恒含 pq.v1；有 token 时附 pq-token.<base64url(token)>。"""
    protocols = [WS_PROTOCOL]
    if token:
        protocols.append(f"{WS_TOKEN_PREFIX}{b64url_no_pad(token)}")
    return protocols


@dataclass(slots=True)
class Req:
    """请求信封。"""

    cmd: str
    params: dict[str, Any] = field(default_factory=dict)
    req_id: str = field(default_factory=new_req_id)
    v: int = ENVELOPE_VERSION

    def to_json(self) -> str:
        return json.dumps(
            {"v": self.v, "req_id": self.req_id, "cmd": self.cmd, "params": self.params},
            ensure_ascii=False,
        )


@dataclass(slots=True)
class Rsp:
    """应答信封（心跳帧 req_id == "-" 不占事件序）。"""

    req_id: str
    cmd: str
    ok: bool
    data: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    v: int = ENVELOPE_VERSION

    @property
    def is_heartbeat(self) -> bool:
        """服务端应用层心跳帧（Rsp{req_id:"-", cmd:"ping", data:{hb:true}}）。"""
        return self.req_id == "-" and self.cmd == "ping"


@dataclass(slots=True)
class Event:
    """事件信封（per-connection / per-session 单调 seq；回放帧 replay=True）。"""

    topic: str
    ts: int
    seq: int
    data: dict[str, Any]
    replay: bool = False
    v: int = ENVELOPE_VERSION

    @property
    def kind(self) -> str:
        """kind 段（tick/bar/order/trade/position/account）。"""
        head = self.topic.split(":", 1)[0]
        return head.split(".", 1)[1] if "." in head else head

    @property
    def symbol(self) -> str:
        """symbol 段（bar 主题为 ``<symbol>:<period>`` 的 symbol 部分）。"""
        _, _, rest = self.topic.partition(":")
        return rest.split(":", 1)[0]


_SHORT_STOCK_TYPES = {"stock1": "stock-local1", "stock2": "stock-local2", "stock3": "market01", "stock4": "qmt"}
_PUBLIC_MD_REFS = {f"{k}:default": f"{v}:default" for k, v in _SHORT_STOCK_TYPES.items()}
_ACTIVE_MD_TYPES = frozenset({"ctp", "pq", "stock-local1", "stock-local2", "market01", "qmt"})
_LEGACY_MD_REFS = {
    "pq-official": "pq:default",
    "pq:pq-official": "pq:default",
    "official": "pq:default",
    "pq:official": "pq:default",
    "ctp-default": "ctp:default",
    "ctp:ctp-default": "ctp:default",
}


def channel_source_key(raw: str) -> str:
    """桌面 ``instance_key_str`` 同源归一：剥 md: → 短类型展开 → canonical_channel_ref（二次 trim/剥 md:/别名）→ 活跃裸类型补 default。"""
    t = raw.strip()
    inner = t[3:] if t.startswith("md:") else t
    head, sep, label = inner.partition(":")
    if head in _SHORT_STOCK_TYPES:
        inner = f"{_SHORT_STOCK_TYPES[head]}:{label}" if sep else f"{_SHORT_STOCK_TYPES[head]}:default"
    inner2 = inner.strip()
    inner2 = inner2[3:] if inner2.startswith("md:") else inner2
    pub = inner2[3:] if inner2.startswith("md:") else inner2
    mapped = _PUBLIC_MD_REFS.get(pub) or _LEGACY_MD_REFS.get(inner2, inner2)
    cid = f"md:{mapped}" if ":" in mapped else mapped
    if ":" not in cid and cid in _ACTIVE_MD_TYPES:
        return f"md:{cid}:default"
    return cid


def control_envelope(raw: Any) -> tuple[str, str] | None:
    """原始 JSON 直投控制严格形状：合法返回 ``(topic 通道后缀, code)``，否则 None（调用方一律吞掉控制主题）。"""
    if not isinstance(raw, dict) or raw.get("type") != "event":
        return None
    topic = raw.get("topic")
    if not isinstance(topic, str) or not topic.startswith("hq.channel:"):
        return None
    seq = raw.get("seq")
    data = raw.get("data")
    ch = topic[len("hq.channel:"):]
    if (
        not ch
        or "seq" not in raw
        or isinstance(seq, bool)
        or not isinstance(seq, int)
        or seq != 0
        or raw.get("replay") is not True
        or not isinstance(data, dict)
    ):
        return None
    code = data.get("code")
    data_ch = data.get("channel")
    if code not in ("channel_stopped", "channel_resumed") or not isinstance(data_ch, str) or not data_ch.strip():
        return None
    # 重复 md: 前缀非合法三段 gateway id（桌面 session.rs resolve_md_channel 拒收）。
    if ch.strip().startswith("md:md:") or data_ch.strip().startswith("md:md:"):
        return None
    if channel_source_key(ch) != channel_source_key(data_ch):
        return None
    return ch, code


def _bad_frame(reason: str) -> None:
    log.warning("丢弃畸形帧：%s", reason)


def _int_field(raw: dict[str, Any], key: str) -> int | None:
    val = raw.get(key, 0)
    if isinstance(val, bool) or not isinstance(val, int):
        _bad_frame(f"{key} 非整数: {val!r}")
        return None
    return val


def parse_frame(text: str | bytes) -> Rsp | Event | None:
    """入站帧解析（fail-visible：坏帧记日志返回 None，不崩帧泵）。"""
    try:
        raw = json.loads(text)
    except (ValueError, TypeError) as exc:
        _bad_frame(f"非 JSON: {exc}")
        return None
    if not isinstance(raw, dict) or raw.get("v") != ENVELOPE_VERSION:
        _bad_frame("信封非对象或 v 不匹配")
        return None
    kind = raw.get("type")
    if kind == "rsp":
        data = raw.get("data")
        if data is not None and not isinstance(data, dict):
            _bad_frame(f"rsp.data 非对象: {data!r}")
            return None
        error = raw.get("error")
        if error is not None and not isinstance(error, dict):
            _bad_frame(f"rsp.error 非对象: {error!r}")
            return None
        return Rsp(
            req_id=str(raw.get("req_id", "")),
            cmd=str(raw.get("cmd", "")),
            ok=bool(raw.get("ok")),
            data=data,
            error=error,
            v=raw["v"],
        )
    if kind == "event":
        topic = raw.get("topic")
        if not isinstance(topic, str):
            _bad_frame(f"event.topic 非字符串: {topic!r}")
            return None
        ts = _int_field(raw, "ts")
        if ts is None:
            return None
        seq = _int_field(raw, "seq")
        if seq is None:
            return None
        data = raw.get("data")
        if not isinstance(data, dict):
            _bad_frame(f"event.data 非对象: {data!r}")
            return None
        return Event(
            topic=topic,
            ts=ts,
            seq=seq,
            data=data,
            replay=bool(raw.get("replay", False)),
            v=raw["v"],
        )
    _bad_frame(f"未知 type: {kind!r}")
    return None


def validate_topic(topic: str) -> None:
    """发布面 topic 执法（与服务端同口径；违规抛 ValueError）。"""
    if not topic:
        raise ValueError("topic 不能为空")
    if any(ch.isspace() for ch in topic):
        raise ValueError("topic 不允许空白字符")
    if "*" in topic:
        raise ValueError("发布 topic 不允许通配（通配仅订阅面）")
    head, sep, rest = topic.partition(":")
    if not sep or not rest:
        raise ValueError("topic 缺少 symbol 段（{asset}.{kind}:{symbol} 或 order:{symbol}）")
    if "." not in head:
        if head not in _TOPIC_TRADE_KINDS:
            raise ValueError("topic head 段须为 {asset}.{kind}（交易类为 order/trade/position/account 单段 head）")
        parts = rest.split(":")
        if len(parts) != 1 or not parts[0]:
            raise ValueError("交易类 topic rest 段须恰 1 段非空（无 period）")
        return
    parts_head = head.split(".")
    if len(parts_head) != 2 or not all(parts_head):
        raise ValueError("topic head 段须为 {asset}.{kind}")
    asset, kind = parts_head
    if kind in _TOPIC_TRADE_KINDS:
        raise ValueError(
            f"交易类 topic 须无 asset 前缀（形如 order:{{symbol}}）: {topic!r}"
        )
    if asset not in TOPIC_ASSETS:
        raise ValueError(f"asset 段词表外: {asset!r}")
    if kind not in TOPIC_KINDS:
        raise ValueError(f"kind 段词表外: {kind!r}")
    rest_parts = rest.split(":")
    if len(rest_parts) > 2 or any(not p for p in rest_parts):
        raise ValueError("rest 段须为 {symbol}[:{period}] 非空")


def validate_pattern(pattern: str) -> None:
    """订阅面 pattern 执法：通配 ``*`` 只允许最后一段整段。"""
    if not pattern:
        raise ValueError("pattern 不能为空")
    if any(ch.isspace() for ch in pattern):
        raise ValueError("pattern 不允许空白字符")
    head, sep, rest = pattern.partition(":")
    if not sep:
        # 纯 head 通配形态（`*` / `fut.*`）
        if pattern == "*":
            return
        if pattern.endswith(".*"):
            asset = pattern[:-2]
            if asset and asset in TOPIC_ASSETS:
                return
        raise ValueError("pattern 缺少 symbol 段（{asset}.{kind}:{symbol} 或通配）")
    if "." not in head:
        if head not in _TOPIC_TRADE_KINDS:
            raise ValueError("pattern head 段须为 {asset}.{kind}（交易类为 order/trade/position/account 单段 head）")
        parts = rest.split(":")
        if len(parts) != 1 or not parts[0]:
            raise ValueError("交易类 topic rest 段须恰 1 段非空（无 period）")
        if "*" in parts[0] and parts[0] != "*":
            raise ValueError("通配 * 只允许作为最后一段整段")
        return
    parts = rest.split(":")
    if len(parts) > 2 or any(not p for p in parts):
        raise ValueError("rest 段须为 {symbol}[:{period}] 非空")
    for i, part in enumerate(parts):
        # 与 TS/服务端词表一致：尾段整段 * 合法（含 fut.bar:<symbol>:* 的周期位）。
        if "*" in part and (i != len(parts) - 1 or part != "*"):
            raise ValueError("通配 * 只允许作为最后一段整段")
    parts_head = head.split(".")
    if len(parts_head) != 2 or not all(parts_head):
        raise ValueError("pattern head 段须为 {asset}.{kind}")
    asset, kind = parts_head
    if kind in _TOPIC_TRADE_KINDS:
        raise ValueError(
            f"交易类 topic 须无 asset 前缀（形如 order:{{symbol}}）: {pattern!r}"
        )
    if asset == "*" or kind == "*":
        raise ValueError("head 段通配 * 仅允许无 rest 的 fut.* 形")
    if asset not in TOPIC_ASSETS:
        raise ValueError(f"asset 段词表外: {asset!r}")
    if kind not in TOPIC_KINDS:
        raise ValueError(f"kind 段词表外: {kind!r}")
