"""严格 DTO 契约：`get_md_permission_policy` 13 键视图与 6 键用量摘要分验（批 D）。

只读消费共享 fixture，不新增/修改 fixture 用例，不影响 101 例计数。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from powerquant.errors import ProtocolError
from powerquant.models import MdPermissionSummary, validate_md_permission_policy

POLICY_KEYS = (
    "policy_version", "qps_per_sec", "daily_limit",
    "subscription_symbol_limit", "effective_at_ms",
)
VIEW_KEYS = (
    "policy", "pending", "source", "policy_version", "qps_per_sec", "day",
    "day_used", "day_limit", "subscription_symbol_limit", "used_symbols",
    "last_fetch_ms", "last_fetch_ok", "last_reject_reason",
)
SUMMARY_KEYS = {
    "policy_version", "qps_per_sec", "day_limit", "day_used",
    "subscription_symbol_limit", "used_symbols",
}


def _policy() -> dict:
    return {
        "policy_version": 1, "qps_per_sec": 4, "daily_limit": 123,
        "subscription_symbol_limit": 50, "effective_at_ms": 1700000000000,
    }


def _view() -> dict:
    return {
        "policy": _policy(), "pending": None, "source": "server",
        "policy_version": 1, "qps_per_sec": 4, "day": "20261229",
        "day_used": 0, "day_limit": 123, "subscription_symbol_limit": 50,
        "used_symbols": 2, "last_fetch_ms": None, "last_fetch_ok": True,
        "last_reject_reason": None,
    }


def _load_fixture_cases() -> list[dict]:
    for parent in Path(__file__).resolve().parents:
        p = parent / "fixtures" / "contract" / "strategy-api-cases.json"
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))["cases"]
    raise FileNotFoundError("fixtures/contract/strategy-api-cases.json not found")


def test_policy_five_integer_keys() -> None:
    base = {**_view(), "pending": _policy()}
    # 正控：五种 source / pending 同形 / null 字段组合
    for src in ("server", "cache", "default"):
        ok = {**_view(), "source": src, "pending": _policy(), "last_fetch_ms": 123}
        assert validate_md_permission_policy(ok) is ok

    def bad(mutate, label: str) -> None:
        d = copy.deepcopy(base)
        mutate(d)
        try:
            validate_md_permission_policy(d)
        except ProtocolError:
            return
        raise AssertionError(f"应拒绝但通过了: {label}")

    # policy 为 null / 缺键 / 非对象
    bad(lambda d: d.update(policy=None), "policy=None")
    bad(lambda d: d.pop("policy"), "缺 policy")
    for v in ("x", 1, [], True):
        bad(lambda d, v=v: d.update(policy=v), f"policy={v!r}")

    # policy / pending 五键逐字段：缺键、错型、布尔、非整数
    for k in POLICY_KEYS:
        for field in ("policy", "pending"):
            bad(lambda d, f=field, k=k: d[f].pop(k), f"{field} 缺 {k}")
            for wrong in ("1", None, 1.5, True, False):
                bad(lambda d, f=field, k=k, w=wrong: d[f].update({k: w}),
                    f"{field}.{k}={wrong!r}")
    # pending 缺键 / 非对象（None 合法已在上证）
    bad(lambda d: d.pop("pending"), "缺 pending")
    for v in ("x", 1, [], True):
        bad(lambda d, v=v: d.update(pending=v), f"pending={v!r}")

    # 扩展字段保留透传（不做公开五键裁剪）
    ext = _view()
    ext["policy"]["qps_burst"] = 8
    ext["policy"]["future_key"] = "keep"
    ext["top_extra"] = {"a": 1}
    out = validate_md_permission_policy(ext)
    assert out["policy"]["qps_burst"] == 8 and out["policy"]["future_key"] == "keep"
    assert out["top_extra"] == {"a": 1}

    # source 非法 / 缺键 / 非字符串
    bad(lambda d: d.pop("source"), "缺 source")
    for s in ("policy_file", "SERVER", "", None, 1, True, ["server"]):
        bad(lambda d, s=s: d.update(source=s), f"source={s!r}")

    # 其余 13 键视图必需键逐一删键拒绝；整数键拒 bool
    for k in VIEW_KEYS:
        bad(lambda d, k=k: d.pop(k), f"视图缺 {k}")
    for k in ("policy_version", "qps_per_sec", "day_used", "day_limit",
              "subscription_symbol_limit", "used_symbols"):
        bad(lambda d, k=k: d.update({k: True}), f"{k}=True")
        bad(lambda d, k=k: d.update({k: 1.5}), f"{k}=1.5")
    bad(lambda d: d.update(day=123), "day=123")
    bad(lambda d: d.update(last_fetch_ok=1), "last_fetch_ok=1")
    bad(lambda d: d.update(last_fetch_ms=True), "last_fetch_ms=True")
    bad(lambda d: d.update(last_reject_reason=1), "last_reject_reason=1")
    with pytest.raises(ProtocolError):
        validate_md_permission_policy(None)
    with pytest.raises(ProtocolError):
        validate_md_permission_policy([])


def test_md_permission_summary_six_keys_separate_from_13_view() -> None:
    # 6 键摘要与 13 键视图键集不同（day_limit vs daily_limit，且无 policy/source）
    assert set(MdPermissionSummary.__required_keys__) == SUMMARY_KEYS
    cases = _load_fixture_cases()
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids))  # 不新增/重复 fixture ID，既有计数不受影响
    by_id = {c["id"]: c for c in cases}

    filled = {**_view(), **by_id["md-permission-policy-ok"]["expect_data_values"]}
    validate_md_permission_policy(filled)

    for cid in ("md-status-policy-six-keys", "md-status-no-policy-zero-summary"):
        case = by_id[cid]
        assert set(case["expect_pointer_keys_exact"]["/md_permission"]) == SUMMARY_KEYS
        summary = case["expect_data_values"]["md_permission"]
        assert set(summary) == SUMMARY_KEYS
        assert all(type(v) is int for v in summary.values())
        # 6 键摘要不能冒充 13 键视图通过严格校验
        with pytest.raises(ProtocolError):
            validate_md_permission_policy(summary)
