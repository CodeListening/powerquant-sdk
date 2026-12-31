"""协议面测试：信封解析、topic 执法、错误码词表镜像。"""

from __future__ import annotations

import json

import pytest

from powerquant.errors import rsp_error_payload
from powerquant.protocol import (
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


def test_req_roundtrip_matches_envelope_schema_shape() -> None:
    req = Req(cmd="place_order", params={"inst": "au2612.SHFE"})
    obj = json.loads(req.to_json())
    assert obj["v"] == ENVELOPE_VERSION == 1
    assert set(obj) == {"v", "req_id", "cmd", "params"}
    assert obj["req_id"]


def test_parse_frame_rsp_and_event() -> None:
    rsp = parse_frame(
        json.dumps(
            {
                "v": 1,
                "type": "rsp",
                "req_id": "r1",
                "cmd": "ping",
                "ok": True,
                "data": {"pong": True},
            }
        )
    )
    assert isinstance(rsp, Rsp) and rsp.ok and rsp.data == {"pong": True}

    ev = parse_frame(
        json.dumps(
            {
                "v": 1,
                "type": "event",
                "topic": "fut.tick:au2612.SHFE",
                "ts": 1765500000121,
                "seq": 42,
                "data": {"last": 920.02},
                "replay": True,
            }
        )
    )
    assert isinstance(ev, Event)
    assert ev.replay is True
    assert ev.kind == "tick"
    assert ev.symbol == "au2612.SHFE"


def test_parse_frame_heartbeat_and_garbage() -> None:
    hb = parse_frame(
        json.dumps(
            {"v": 1, "type": "rsp", "req_id": "-", "cmd": "ping", "ok": True, "data": {"hb": True, "ts": 1}}
        )
    )
    assert isinstance(hb, Rsp) and hb.is_heartbeat
    assert parse_frame("not-json") is None
    assert parse_frame(json.dumps({"v": 2, "type": "rsp", "req_id": "x", "cmd": "y", "ok": True})) is None
    assert parse_frame(json.dumps({"v": 1})) is None


def test_topic_validate_publish_vs_pattern() -> None:
    validate_topic("fut.tick:au2612.SHFE")
    validate_topic("order:au2612.SHFE")
    validate_topic("fut.bar:MA705.CZCE:M1")
    with pytest.raises(ValueError):
        validate_topic("fut.depth:au2612.SHFE")  # kind 词表外
    with pytest.raises(ValueError):
        validate_topic("dog.tick:au2612.SHFE")  # asset 词表外
    with pytest.raises(ValueError):
        validate_topic("fut.tick:*")  # 发布面禁通配
    with pytest.raises(ValueError):
        validate_topic("fut.tick:")  # 空 symbol
    with pytest.raises(ValueError, match="交易类 topic 须无 asset 前缀"):
        validate_topic("stock.order:au2612.SHFE")  # 旧形带 asset 前缀拒收
    with pytest.raises(ValueError):
        validate_topic("order:au2612.SHFE:M1")  # 交易类无 period

    validate_pattern("fut.tick:*")
    validate_pattern("fut.*")
    validate_pattern("*")
    validate_pattern("order:*")
    validate_pattern("trade:rb2705.SHFE")
    with pytest.raises(ValueError):
        validate_pattern("fut.tick:au*")  # 通配只许末段整段
    with pytest.raises(ValueError):
        validate_pattern("dog.tick:*")
    with pytest.raises(ValueError, match="交易类 topic 须无 asset 前缀"):
        validate_pattern("stock.order:*")


def test_validate_pattern_contract_table_matches_ts_and_hub() -> None:
    """对照表：与 TS validatePattern / 服务端 hub 词表逐项一致（ValueError）。"""
    valid = (
        "*",
        "fut.*",
        "fut.tick:*",
        "fut.bar:au2612.SHFE:*",
        "fut.tick:au2612.SHFE",
        "order:*",
        "trade:rb2705.SHFE",
        "position:*",
        "account:acct1",
    )
    invalid = (
        "",
        "fut.tick:au 2612",
        "fut.tick:au*",
        "fut.bar:au2612*:*",
        "fut.bar:*:M1",
        "fut.bar:*:*",
        "fut.*:x",
        "fut.*:*",
        "*.*:x",
        "*.tick:*",
        "dog.tick:*",
        "dog.*",
        "fut.depth:*",
        "order:au*",
        "order:au2612.SHFE:M1",
        "fut.tick:",
        "fut.tick:au2612.SHFE:M1:extra",
    )
    for p in valid:
        validate_pattern(p)
    for p in invalid:
        with pytest.raises(ValueError):
            validate_pattern(p)
    with pytest.raises(ValueError, match="交易类 topic 须无 asset 前缀"):
        validate_pattern("stock.order:*")


def test_error_code_vocab_is_additive_mirror() -> None:
    """词表镜像契约错误码词表（additive-only；新增码追加不删改）。"""
    base = (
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
    )
    for token in base:
        assert token in ERROR_CODES
    # R10：subscription_limit（容量上限，非时间限流）追加进词表，长度 17
    assert len(ERROR_CODES) == 17
    assert ERROR_CODES.count("subscription_limit") == 1
    assert set(TOPIC_ASSETS) == {"fut", "stock", "idx", "fund", "opt", "cont", "combo"}
    assert set(TOPIC_KINDS) == {"tick", "bar", "order", "trade", "position", "account"}


def test_periods_mirror_canonical_14() -> None:
    assert PERIODS == (
        "M1", "M2", "M3", "M4", "M5", "M10", "M15",
        "M30", "M45", "H1", "H2", "H3", "H4", "D1",
    )


def test_parse_frame_malformed_fields_logged_and_rejected(caplog) -> None:
    bad = [
        "not-json",
        json.dumps([]),
        json.dumps({"v": 1, "type": "event", "topic": "fut.tick:x", "ts": "oops",
                    "seq": 1, "data": {}}),
        json.dumps({"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 1.5,
                    "seq": 1, "data": {}}),
        json.dumps({"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 1,
                    "seq": "x", "data": {}}),
        json.dumps({"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 1,
                    "seq": 1, "data": [1, 2]}),
        json.dumps({"v": 1, "type": "event", "topic": 123, "ts": 1,
                    "seq": 1, "data": {}}),
        json.dumps({"v": 1, "type": "rsp", "req_id": "r", "cmd": "x", "ok": True,
                    "data": [1]}),
        json.dumps({"v": 1, "type": "rsp", "req_id": "r", "cmd": "x", "ok": True,
                    "error": "bad"}),
        json.dumps({"v": 1, "type": "mystery", "x": 1}),
    ]
    with caplog.at_level("WARNING", logger="powerquant"):
        for raw in bad:
            assert parse_frame(raw) is None
    assert sum("丢弃畸形帧" in r.getMessage() for r in caplog.records) == len(bad)
    # 好帧仍正常解析
    good = parse_frame(
        json.dumps({"v": 1, "type": "event", "topic": "fut.tick:x", "ts": 1,
                    "seq": 2, "data": {"last": 1.0}})
    )
    assert isinstance(good, Event) and good.seq == 2


def test_build_hello_params_only_manifest() -> None:
    assert build_hello_params() == {}
    manifest = {"id": "demo-plugin", "version": "1.0.0"}
    assert build_hello_params(manifest=manifest) == {"manifest": manifest}
    assert build_hello_params(manifest=None) == {}


def test_build_subscribe_params_filter_and_last_seq() -> None:
    assert build_subscribe_params(["fut.tick:*"], "s/1") == {
        "topics": ["fut.tick:*"],
        "session": "s/1",
    }
    assert build_subscribe_params(
        ["order:*"],
        "s/1",
        filter={"account": ["acct1"], "asset": ["fut"], "kind": ["order", "trade"]},
        last_seq=12,
    ) == {
        "topics": ["order:*"],
        "session": "s/1",
        "filter": {"account": ["acct1"], "asset": ["fut"], "kind": ["order", "trade"]},
        "last_seq": 12,
    }
    # 空 filter 对象视为不约束（省略该键）；last_seq=0 不带
    assert build_subscribe_params(["*"], "s", filter={}, last_seq=0) == {
        "topics": ["*"],
        "session": "s",
    }
    # 旧身份字段永不生成
    p = build_subscribe_params(["fut.tick:*"], "s", last_seq=3, channel="ctp")
    assert "strategy_id" not in p and "instance_id" not in p
    assert p["channel"] == "ctp"


def test_validate_filter_fail_closed() -> None:
    assert validate_filter({"account": ["acct1"]}) == {"account": ["acct1"]}
    assert validate_filter({"asset": ["fut", "stock"]}) == {"asset": ["fut", "stock"]}
    for bad in (
        [],
        "x",
        {"account": []},
        {"account": ["acct1"], "bogus": ["x"]},
        {"account": "acct1"},
        {"account": [""]},
        {"account": [1]},
        {"asset": ["dog"]},
        {"kind": ["depth"]},
    ):
        with pytest.raises(ValueError):
            validate_filter(bad)


def test_rsp_error_payload_normalizes_fields() -> None:
    assert rsp_error_payload({"error": {
        "code": "unsupported", "message": "m",
        "details": {"op": "get_detail"}, "suggestion": "换通道",
    }}) == {
        "code": "unsupported", "message": "m",
        "details": {"op": "get_detail"}, "suggestion": "换通道",
    }
    assert rsp_error_payload({"error": {"code": 1, "details": [], "suggestion": 2}}) == {
        "code": "unknown", "message": "", "details": None, "suggestion": None,
    }
    assert rsp_error_payload({}) == {
        "code": "unknown", "message": "", "details": None, "suggestion": None,
    }


def test_ws_subprotocols_base64url_no_padding() -> None:
    assert ws_subprotocols(None) == ["pq.v1"]
    assert ws_subprotocols("t1") == ["pq.v1", "pq-token.dDE"]
    # 含非 ASCII 也不在 base64url 中出现 = / + 且无 = 填充
    protos = ws_subprotocols("pq_abc+/=")
    assert protos[0] == "pq.v1"
    assert protos[1].startswith("pq-token.")
    body = protos[1][len("pq-token."):]
    assert "=" not in body and "+" not in body and "/" not in body
