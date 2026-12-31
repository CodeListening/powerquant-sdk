"""W-7：双包 canonical DTO 键集合/必填边界一致性守卫 + 公开出口收敛断言。"""
from __future__ import annotations

import re
from pathlib import Path

import powerquant.models as pm
from powerquant import PQClient

_ROOT = Path(__file__).resolve().parents[2]


def _ts_interfaces() -> dict[str, tuple[set[str], set[str]]]:
    src = (_ROOT / "ts" / "src" / "models.ts").read_text(encoding="utf-8")
    out: dict[str, tuple[set[str], set[str]]] = {}
    for m in re.finditer(r"export interface (\w+)\s*\{([\s\S]*?)\n\}", src):
        req: set[str] = set()
        opt: set[str] = set()
        for line in m.group(2).splitlines():
            s = line.strip()
            if not s or s.startswith(("//", "*")):
                continue
            mm = re.match(r"^([A-Za-z_]\w*)(\?)?\s*:", s)
            if mm:
                (opt if mm.group(2) else req).add(mm.group(1))
        out[m.group(1)] = (req, opt)
    return out


def test_w7_canonical_dto_keys_match_between_python_and_ts() -> None:
    ts = _ts_interfaces()
    names = [
        "Tick", "Bar", "Instrument", "Order", "Trade", "Position", "PositionRow",
        "PositionSnapshot", "PositionDetail", "Account", "AccountView", "RowMargin",
        "RowCommission", "AccountInstrument", "SecurityRow", "DiscoverChannel",
        "DiscoverAccount", "TradingRules", "DiscoverPermissions", "OrderMirror",
        "MdPermissionPolicy", "MdPermissionPolicyView", "MdPermissionSummary",
    ]
    for name in names:
        cls = getattr(pm, name)
        tr, to = ts[name]
        assert set(cls.__required_keys__) == tr, f"{name} 必填键漂移"
        assert set(cls.__optional_keys__) == to, f"{name} 可选键漂移"
    # Tick 五档平铺、不 reshape
    assert "bid_price1" in pm.Tick.__required_keys__
    assert "bid_prices" not in pm.Tick.__optional_keys__ | pm.Tick.__required_keys__
    # Instrument 关键字键 class 用 wire 原名
    assert "class" in pm.Instrument.__required_keys__


def test_w7_public_client_surface_removed_and_named_ops_present() -> None:
    for gone in (
        "request", "rest_get", "rest_cmd", "start", "sync_init", "sync_confirm",
        "get_strategies", "create_token", "get_tokens", "update_token",
        "get_token_secret", "revoke_token", "delete_token", "get_security_list",
    ):
        assert not hasattr(PQClient, gone), f"PQClient 仍暴露 {gone}"
    for present in (
        "connect", "close", "place_order", "retry_place_order", "cancel_order",
        "get_order", "get_order_by_client_id", "get_orders", "get_positions",
        "get_position_details", "get_trades", "get_funds", "get_accounts",
        "get_account_instruments", "get_instruments", "discover", "resync",
        "watch_market", "get_trader_status", "get_risk_status",
        "get_md_permission_policy",
    ):
        assert callable(getattr(PQClient, present, None)), f"缺具名操作 {present}"
    import powerquant
    assert "TradingRules" in powerquant.__all__ and "MarketWatch" in powerquant.__all__
    for name in (
        "SubscriptionLimitError", "MdPermissionPolicy",
        "MdPermissionPolicyView", "MdPermissionSummary",
    ):
        assert name in powerquant.__all__, f"根导出缺 {name}"


def test_r10_permission_dtos_mirror_ts_interfaces() -> None:
    ts = _ts_interfaces()
    assert set(ts["MdPermissionPolicy"][0]) == {
        "policy_version", "qps_per_sec", "daily_limit",
        "subscription_symbol_limit", "effective_at_ms",
    }
    assert set(ts["MdPermissionPolicyView"][0]) == {
        "policy", "pending", "source", "policy_version", "qps_per_sec", "day",
        "day_used", "day_limit", "subscription_symbol_limit", "used_symbols",
        "last_fetch_ms", "last_fetch_ok", "last_reject_reason",
    }
    assert set(ts["MdPermissionSummary"][0]) == {
        "policy_version", "qps_per_sec", "day_limit", "day_used",
        "subscription_symbol_limit", "used_symbols",
    }
    for name in ("MdPermissionPolicy", "MdPermissionPolicyView", "MdPermissionSummary"):
        assert ts[name][1] == set(), f"{name} TS 不应有可选键"
        clsobj = getattr(pm, name)
        assert set(clsobj.__required_keys__) == ts[name][0]
