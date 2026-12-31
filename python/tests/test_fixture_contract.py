"""共享契约 fixture 消费：101 cases + 14 错误 details 样本（Python 侧）。

只读桌面镜像的 ``fixtures/contract/strategy-api-cases.json``（与桌面逐字节同步），
校验夹具自身的数据/错误互斥、键集合、值、类型、禁键、req_id/cmd 与传输归类，并用
SDK 错误解析/分类路径消费 14 个样本；含删键/加禁键/换 op/篡改 HTTP 四个负断言红测。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

from powerquant.errors import (  # noqa: E402
    CommandError,
    PlaceOrderError,
    PlaceOrderInconsistentError,
    ProtocolError,
    SubscriptionLimitError,
    UnsupportedFeature,
    rsp_error_payload,
)
from powerquant.client import _cmd_error  # noqa: E402
from powerquant.models import (  # noqa: E402
    MdPermissionPolicy,
    MdPermissionPolicyView,
    MdPermissionSummary,
    validate_md_permission_policy,
)

WS_SESSION_COMMANDS = {"hello", "subscribe", "unsubscribe", "ping"}
REST_FORBIDDEN_COMMANDS = {"hello", "subscribe", "unsubscribe"}  # REST 有 ping，无这三条
VALID_CODES = {
    "unreachable", "timeout", "malformed", "risk_rejected", "write_mode", "whitelist",
    "meta_missing", "empty", "confirmation_required", "rate_limited", "account_invalid",
    "trading_session_offline", "unauthorized", "forbidden", "unsupported", "inconsistent",
    "subscription_limit",
}
DATA_EXPECT_KEYS = {
    "expect_data_keys", "expect_data_keys_exact", "expect_data_absent",
    "expect_data_values", "expect_pointer_keys_exact", "expect_data_note_contains",
}
ERROR_EXPECT_KEYS = {
    "expect_code", "expect_msg_contains", "expect_msg_contains_all", "expect_msg_not_contains",
    "expect_details_keys", "expect_details_keys_exact", "expect_details_absent",
    "expect_details_values",
}


def _find_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "fixtures" / "contract" / "strategy-api-cases.json").is_file():
            return parent
    raise FileNotFoundError("fixtures/contract/strategy-api-cases.json not found")


ROOT = _find_root()
FIXTURE_PATH = ROOT / "fixtures" / "contract" / "strategy-api-cases.json"
SCHEMA_DIR = ROOT / "docs" / "strategy-api" / "schema"


def _json_type_ok(value: object) -> bool:
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return value == value  # NaN 不合法
    if isinstance(value, list):
        return all(_json_type_ok(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _json_type_ok(v) for k, v in value.items())
    return False


def _load() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def _expected_http_status(code: str) -> int:
    return {"unauthorized": 401, "forbidden": 403}.get(code, 200)


def validate_case(case: dict) -> None:
    """校验单条 case 的期望自洽性（类型/互斥/键集合/禁键/值/transport/HTTP）。"""
    assert isinstance(case.get("id"), str) and case["id"], "case 缺 id"
    frame = case.get("frame")
    assert isinstance(frame, dict), f"{case['id']} frame 非对象"
    assert frame.get("v") == 1 and type(frame.get("v")) is int, f"{case['id']} v 非 1"
    kind = case.get("kind")
    if kind == "event":
        assert frame.get("type") == "event", f"{case['id']} 事件 type 错"
        assert "req_id" not in frame and "cmd" not in frame and "params" not in frame
        assert isinstance(frame.get("topic"), str) and frame["topic"]
        assert type(frame.get("ts")) is int and type(frame.get("seq")) is int
        assert isinstance(frame.get("data"), dict)
        assert case.get("expect_ok") is None
        assert not (set(case) & ERROR_EXPECT_KEYS), f"{case['id']} 事件不应带错误期望"
        assert not (set(case) & DATA_EXPECT_KEYS), f"{case['id']} 事件不应带 data 期望"
        return
    assert kind is None, f"{case['id']} 未知 kind={kind!r}"
    assert "type" not in frame, f"{case['id']} 请求帧不应带 type"
    assert isinstance(frame.get("req_id"), str) and frame["req_id"], f"{case['id']} req_id 非字符串"
    cmd = frame.get("cmd")
    assert isinstance(cmd, str) and cmd, f"{case['id']} cmd 非字符串"
    params = frame.get("params")
    if not isinstance(params, dict):
        # 显式畸形参数向量（rejects-non-object）：须标失败且码为 malformed
        assert case.get("expect_ok") is False and case.get("expect_code") == "malformed", (
            f"{case['id']} 非对象 params 仅允许用于 malformed 失败向量"
        )
    assert isinstance(case.get("expect_ok"), bool), f"{case['id']} expect_ok 非布尔"
    has_data = bool(set(case) & DATA_EXPECT_KEYS)
    has_err = bool(set(case) & ERROR_EXPECT_KEYS)
    # 数据/错误期望互斥
    assert not (has_data and has_err), f"{case['id']} data/error 期望同时出现"
    transport = case.get("expect_transport")
    if transport == "ws":
        assert cmd in WS_SESSION_COMMANDS, f"{case['id']} ws 传输却用 {cmd}"
    elif transport == "rest":
        assert cmd not in REST_FORBIDDEN_COMMANDS, f"{case['id']} rest 传输却用 {cmd}"
    elif transport is not None:
        raise AssertionError(f"{case['id']} transport 非法: {transport!r}")

    if case["expect_ok"]:
        assert not has_err, f"{case['id']} 成功 case 不应带错误期望"
        keys = list(case.get("expect_data_keys", []))
        exact = case.get("expect_data_keys_exact")
        if exact is not None:
            assert isinstance(exact, list) and len(exact) == len(set(exact))
            assert set(exact) == set(keys), f"{case['id']} 精确 data 键与必含键不一致"
        present = set(exact if exact is not None else keys)
        absent = set(case.get("expect_data_absent", []))
        assert not (present & absent), f"{case['id']} 禁键出现在 data 键集: {present & absent}"
        values = case.get("expect_data_values", {})
        assert isinstance(values, dict) and _json_type_ok(values)
        assert set(values) <= present, f"{case['id']} 值断言键不在 data 键集: {set(values) - present}"
        for pointer, keys_at in (case.get("expect_pointer_keys_exact") or {}).items():
            assert isinstance(pointer, str) and pointer.startswith("/"), f"{case['id']} 指针非法"
            assert pointer.lstrip("/").split("/")[0] in present, f"{case['id']} 指针对象不在 data"
            assert isinstance(keys_at, list) and len(keys_at) == len(set(keys_at))
        if "expect_http_status" in case:
            assert case["expect_http_status"] == 200, f"{case['id']} 成功 case HTTP 非 200"
        return

    assert not has_data, f"{case['id']} 失败 case 不应带 data 期望"
    code = case.get("expect_code")
    assert isinstance(code, str) and code in VALID_CODES, f"{case['id']} expect_code 非法: {code!r}"
    keys_raw = case.get("expect_details_keys")
    exact = case.get("expect_details_keys_exact")
    if exact is not None:
        assert isinstance(exact, list) and len(exact) == len(set(exact))
        if keys_raw is not None:
            assert set(exact) == set(keys_raw), f"{case['id']} 精确 details 键与必含键不一致"
        present = set(exact)
    elif keys_raw is not None:
        assert isinstance(keys_raw, list), f"{case['id']} details 键期望非数组"
        present = set(keys_raw)
    else:
        present = set()  # 部分 malformed 向量不约束 details 键
    absent = set(case.get("expect_details_absent", []))
    assert not (present & absent), f"{case['id']} 禁键出现在 details 键集: {present & absent}"
    values = case.get("expect_details_values", {})
    assert isinstance(values, dict) and _json_type_ok(values)
    assert set(values) <= present, f"{case['id']} 值断言键不在 details 键集: {set(values) - present}"
    if "op" in values:
        assert values["op"] == cmd, f"{case['id']} details.op 与请求 cmd 不一致"
    if "expect_http_status" in case:
        assert case["expect_http_status"] == _expected_http_status(code), (
            f"{case['id']} HTTP 状态与错误码 {code} 不一致"
        )


def check_error_sample(sample: dict) -> dict:
    """消费单条 14 样本：SDK 解析/分类结果须与样本期望逐项一致；返回 details。"""
    frame = sample.get("frame")
    assert isinstance(frame, dict)
    assert frame.get("v") == 1 and type(frame.get("v")) is int
    assert frame.get("type") == "rsp"
    assert isinstance(frame.get("req_id"), str) and frame["req_id"]
    cmd = frame.get("cmd")
    assert isinstance(cmd, str) and cmd
    # 样本是命令面失败应答：传输归 REST（不得是 WS 会话专属命令）
    assert cmd not in REST_FORBIDDEN_COMMANDS, f"样本 {cmd} 不应是 WS 专属命令"
    assert frame.get("ok") is False
    # 数据/错误互斥
    assert "data" not in frame, "失败信封不得带 data"
    assert isinstance(frame.get("error"), dict), "失败信封缺 error 对象"
    jsonschema.validate(frame, json.loads((SCHEMA_DIR / "envelope.rsp.json").read_text("utf-8")))

    payload = rsp_error_payload(frame)
    raw_err = frame["error"]
    assert isinstance(raw_err.get("code"), str) and raw_err["code"]
    assert isinstance(raw_err.get("message"), str)
    assert payload["code"] == raw_err["code"] == sample["expect_code"]
    if "suggestion" in raw_err:
        assert isinstance(raw_err["suggestion"], str)
        assert payload["suggestion"] == raw_err["suggestion"]
    details = payload["details"]
    assert isinstance(details, dict), "样本缺 details 对象"
    expected_keys = set(sample.get("expect_details_keys", []))
    assert expected_keys == set(details), (
        f"details 键集合不符: 缺 {expected_keys - set(details)} 多 {set(details) - expected_keys}"
    )
    forbidden = set(sample.get("expect_details_forbidden", []))
    assert not (forbidden & set(details)), f"出现禁键: {forbidden & set(details)}"
    assert _json_type_ok(details)
    if "op" in details:
        assert details["op"] == cmd, "details.op 与样本 cmd 不一致"

    # SDK 分类：保留错误类型与原始对象
    exc = _cmd_error(
        cmd, payload["code"], payload["message"],
        details=details, suggestion=payload["suggestion"],
    )
    assert isinstance(exc, CommandError)
    assert exc.code == raw_err["code"]
    assert exc.message == raw_err["message"]
    assert exc.details == details
    assert exc.suggestion == payload["suggestion"]
    if raw_err["code"] == "subscription_limit":
        assert isinstance(exc, SubscriptionLimitError)
    elif raw_err["code"] == "inconsistent" and cmd == "place_order":
        assert isinstance(exc, (PlaceOrderInconsistentError, PlaceOrderError))
    elif raw_err["code"] == "unsupported":
        assert isinstance(exc, UnsupportedFeature)
    else:
        assert not isinstance(exc, UnsupportedFeature)
        assert not isinstance(exc, SubscriptionLimitError)
    return details


def test_fixture_cases_101_self_consistent() -> None:
    data = _load()
    cases = data["cases"]
    assert len(cases) == 101
    ids = [c["id"] for c in cases]
    assert len(set(ids)) == 101, "case id 重复"
    events = [c for c in cases if c.get("kind") == "event"]
    assert len(events) == 3 and len(cases) - len(events) == 98
    req_schema = json.loads((SCHEMA_DIR / "envelope.req.json").read_text("utf-8"))
    evt_schema = json.loads((SCHEMA_DIR / "envelope.event.json").read_text("utf-8"))
    cmds = set()
    for case in cases:
        validate_case(case)
        if case.get("kind") == "event":
            jsonschema.validate(case["frame"], evt_schema)
        else:
            cmds.add(case["frame"]["cmd"])
            if isinstance(case["frame"].get("params"), dict):
                jsonschema.validate(case["frame"], req_schema)
    assert len(cmds) == 31, f"请求命令数应为 31，实际 {len(cmds)}"
    # transport 标签仅用于两类实际可达传输
    assert {c.get("expect_transport") for c in cases if "expect_transport" in c} == {"rest", "ws"}


def test_fixture_error_detail_samples_14_consumed_by_sdk() -> None:
    data = _load()
    samples = data["rsp_error_details_samples"]
    assert len(samples) == 14
    seen_codes = set()
    for s in samples:
        details = check_error_sample(s)
        seen_codes.add(s["expect_code"])
        if "expect_details_forbidden" in s:
            assert set(s["expect_details_forbidden"]).isdisjoint(details)
    assert {"unauthorized", "forbidden", "unreachable", "rate_limited", "subscription_limit"} <= seen_codes
    # 样本覆盖 §4.3 精确错误矩阵的完整键集
    assert any(s["frame"]["cmd"] == "md_subscribe" and s["expect_code"] == "forbidden" for s in samples)


def test_fixture_dto_cases_lock_policy_and_six_key_summary() -> None:
    data = _load()
    by_id = {c["id"]: c for c in data["cases"]}
    # 13 键策略视图：policy 必对象（不得 null）、pending 可空、source 三值
    ok = by_id["md-permission-policy-ok"]
    values = ok["expect_data_values"]
    assert values["policy"] is not None
    assert set(values["policy"]) == set(MdPermissionPolicy.__required_keys__)
    assert all(type(v) is int for v in values["policy"].values())
    assert values["pending"] is None
    assert values["source"] in ("server", "cache", "default")
    assert "qps_burst" in ok["expect_data_absent"]
    assert set(ok["expect_data_keys_exact"]) == set(MdPermissionPolicyView.__required_keys__)
    # 用 fixture 值填满 SDK 严格校验（缺键值以合法标量补齐，仅验 policy/pending/source 形状）
    filled = {
        "policy": values["policy"], "pending": values["pending"], "source": values["source"],
        "policy_version": values["policy_version"], "qps_per_sec": values["qps_per_sec"],
        "day": "20261229", "day_used": 0, "day_limit": values["day_limit"],
        "subscription_symbol_limit": values["subscription_symbol_limit"],
        "used_symbols": values["used_symbols"], "last_fetch_ms": None,
        "last_fetch_ok": values["last_fetch_ok"], "last_reject_reason": values["last_reject_reason"],
    }
    assert set(filled) == set(MdPermissionPolicyView.__required_keys__)
    validate_md_permission_policy(filled)  # 通过即 fixture 值与严格 DTO 兼容
    with pytest.raises(ProtocolError):
        validate_md_permission_policy({**filled, "policy": None})
    with pytest.raises(ProtocolError):
        validate_md_permission_policy({**filled, "source": "policy_file"})
    for src in ("server", "cache", "default"):
        validate_md_permission_policy({**filled, "source": src})

    # 6 键摘要单独验（pointer 精确键 + 值类型），不借 13 键测试
    summary_keys = list(MdPermissionSummary.__required_keys__)
    assert set(summary_keys) == {
        "policy_version", "qps_per_sec", "day_limit", "day_used",
        "subscription_symbol_limit", "used_symbols",
    }
    for cid in ("md-status-policy-six-keys", "md-status-no-policy-zero-summary"):
        case = by_id[cid]
        assert set(case["expect_pointer_keys_exact"]["/md_permission"]) == set(summary_keys)
        summary = case["expect_data_values"]["md_permission"]
        assert set(summary) == set(summary_keys)
        assert all(type(v) is int for v in summary.values())
    assert set(by_id["md-status-policy-six-keys"]["expect_data_values"]["md_permission"].items()) >= {
        ("policy_version", 1), ("qps_per_sec", 4), ("day_limit", 123),
    }
    assert all(v == 0 for v in by_id["md-status-no-policy-zero-summary"]["expect_data_values"]["md_permission"].values())


def test_negative_mutants_turn_red() -> None:
    """负断言红测：删键、加禁键、换 op、篡改 HTTP 各一例。"""
    data = _load()
    samples = data["rsp_error_details_samples"]
    scope = next(s for s in samples if s["expect_code"] == "forbidden"
                 and set(s.get("expect_details_forbidden", [])) & {"kind", "retry_after_ms"})

    # 1) 删键：删掉 details 中期望键
    deleted = copy.deepcopy(scope)
    dropped = deleted["frame"]["error"]["details"].pop(
        next(iter(k for k in deleted["expect_details_keys"] if k in deleted["frame"]["error"]["details"]))
    )
    assert dropped is not None
    with pytest.raises(AssertionError):
        check_error_sample(deleted)

    # 2) 加禁键：给 details 添入 expect_details_forbidden 中的键
    forbidden_key = next(iter(scope["expect_details_forbidden"]))
    added = copy.deepcopy(scope)
    added["frame"]["error"]["details"][forbidden_key] = 1
    with pytest.raises(AssertionError):
        check_error_sample(added)

    # 3) 换 op：details.op 与 frame.cmd 不一致
    swapped = copy.deepcopy(scope)
    swapped["frame"]["error"]["details"]["op"] = "md_unsubscribe"  # cmd 仍 md_subscribe
    assert swapped["frame"]["cmd"] != swapped["frame"]["error"]["details"]["op"]
    with pytest.raises(AssertionError):
        check_error_sample(swapped)

    # 4) 篡改 HTTP：403 forbidden case 的 expect_http_status 改成 200
    bad_status = copy.deepcopy(data["cases"])
    case = next(c for c in bad_status if c.get("expect_code") == "forbidden"
                and c.get("expect_http_status") == 403)
    case["expect_http_status"] = 200
    with pytest.raises(AssertionError):
        validate_case(case)
