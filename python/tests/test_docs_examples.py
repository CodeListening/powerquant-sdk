"""公开面/文档/示例契约测试：版本单点、__all__ 与 api.md 对齐、示例可编译、README 上手。"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import powerquant
from powerquant import (
    ChannelRequiredError,
    ClientConfig,
    CommandError,
    GateDenied,
    PlaceOrderError,
    PlaceOrderInconsistentError,
    PlaceReceipt,
    PQClient,
    PQError,
    Strategy,
    SyncInconsistentError,
    UnsupportedFeature,
)
from powerquant.protocol import PERIODS

ROOT = Path(__file__).resolve().parents[1]


def test_version_single_source_matches_pyproject() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
    assert m and m.group(1) == powerquant.__version__ == "0.5.0"


def test_py_typed_marker_and_changelog() -> None:
    assert (ROOT / "src" / "powerquant" / "py.typed").is_file()
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## 0.4.0" in changelog and "BREAKING" in changelog
    assert "## 0.3.0" in changelog
    assert "## 0.2.0" in changelog


def test_all_symbols_import_star_and_getattr() -> None:
    expected = set(powerquant.__all__)
    ns: dict = {}
    exec("from powerquant import *", ns)
    imported = set(ns) - {"__builtins__"}
    assert imported == expected
    for name in expected:
        assert getattr(powerquant, name) is not None


def test_error_hierarchy() -> None:
    assert issubclass(CommandError, powerquant.PQError)
    assert issubclass(PlaceOrderError, CommandError)
    assert issubclass(GateDenied, CommandError)
    assert issubclass(UnsupportedFeature, CommandError)
    sl = powerquant.SubscriptionLimitError(
        "subscription_limit", "[subscription_limit] 超限", cmd="md_subscribe",
        details={
            "limit_type": "subscription", "limit": 50, "used_symbols": 49,
            "requested_new_symbols": 2, "policy_version": 3,
        },
        suggestion="先退订",
    )
    assert issubclass(powerquant.SubscriptionLimitError, CommandError)
    assert (sl.code, sl.cmd, sl.limit_type, sl.limit, sl.used_symbols,
            sl.requested_new_symbols, sl.policy_version, sl.suggestion) == (
        "subscription_limit", "md_subscribe", "subscription", 50, 49, 2, 3, "先退订",
    )
    sl_bare = powerquant.SubscriptionLimitError("subscription_limit", "x")
    assert (sl_bare.limit_type, sl_bare.limit, sl_bare.used_symbols,
            sl_bare.requested_new_symbols, sl_bare.policy_version,
            sl_bare.details, sl_bare.suggestion) == (None, None, None, None, None, None, None)
    gd_reason = GateDenied("forbidden", "denied", details={"reason": "scope_denied"})
    assert gd_reason.reason == "scope_denied" and gd_reason.details == {"reason": "scope_denied"}
    assert GateDenied("unauthorized", "x").reason is None
    assert issubclass(ChannelRequiredError, PQError)
    assert not issubclass(ChannelRequiredError, ValueError)
    assert not issubclass(ChannelRequiredError, CommandError)
    assert issubclass(PlaceOrderInconsistentError, PlaceOrderError)
    assert not issubclass(PlaceOrderInconsistentError, SyncInconsistentError)
    e = CommandError("malformed", "bad", cmd="get_orders")
    assert (e.code, e.message, e.cmd, e.details, e.suggestion) == (
        "malformed", "bad", "get_orders", None, None,
    )
    po = PlaceOrderError("risk_rejected", "[gate] no", "cid-1")
    assert (po.code, po.message, po.client_order_id, po.cmd) == (
        "risk_rejected",
        "[gate] no",
        "cid-1",
        "place_order",
    )
    gd = GateDenied("forbidden", "denied", details={"op": "place_order"}, suggestion="换 token")
    assert (gd.code, gd.message, gd.cmd) == ("forbidden", "denied", None)
    assert (gd.details, gd.suggestion) == ({"op": "place_order"}, "换 token")


def test_root_exports_remove_low_level_surface() -> None:
    removed = (
        "BarGenerator",
        "ClientOrderIdGenerator",
        "ENVELOPE_VERSION",
        "ERROR_CODES",
        "PERIODS",
        "TOPIC_ASSETS",
        "TOPIC_KINDS",
        "build_hello_params",
        "build_subscribe_params",
        "parse_frame",
        "validate_filter",
        "validate_pattern",
        "validate_topic",
        "ws_subprotocols",
    )
    for name in removed:
        assert name not in powerquant.__all__ and not hasattr(powerquant, name), name


def test_api_md_public_symbols_match_all() -> None:
    text = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    marker = "## 公开符号"
    idx = text.index(marker)
    section = text[idx:].split("\n", 1)[1]
    # 到下一个二级标题（若有）为止
    section = re.split(r"\n## ", section, maxsplit=1)[0]
    listed = set(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", section))
    assert listed == set(powerquant.__all__), (
        f"api.md 与 __all__ 漂移: only_doc={listed - set(powerquant.__all__)} "
        f"only_all={set(powerquant.__all__) - listed}"
    )


def test_public_signatures_align_docs() -> None:
    for removed in (
        "request", "rest_get", "rest_cmd", "get_strategies", "sync_init", "sync_confirm",
        "get_security_list", "start",
        "create_token", "get_tokens", "update_token", "get_token_secret", "revoke_token", "delete_token",
    ):
        assert not hasattr(PQClient, removed), f"PQClient 仍暴露 W-7 删除/私有方法 {removed}"
    sig_connect = inspect.signature(PQClient.connect)
    assert list(sig_connect.parameters) == ["self", "topics", "filter", "resync_on_start", "channel"]
    for acct_method in (
        "get_accounts", "get_funds", "get_positions", "get_position_details",
        "get_orders", "get_order", "get_trades", "get_account_instruments",
        "get_order_by_client_id", "cancel_order", "resync",
    ):
        params = list(inspect.signature(getattr(PQClient, acct_method)).parameters.values())
        acct_p = params[1]
        assert acct_p.name == "account" and acct_p.default is inspect.Parameter.empty, (
            f"{acct_method} 第一参数须为必填 account"
        )
    assert list(inspect.signature(PQClient.get_instruments).parameters)[1:] == [
        "channel", "market", "kind", "q", "limit", "offset",
    ]
    sig_po = inspect.signature(PQClient.place_order)
    assert sig_po.parameters["price"].default is None
    assert sig_po.parameters["offset"].default is inspect.Parameter.empty
    assert "sync_ticket" not in sig_po.parameters
    assert "order_type" in sig_po.parameters
    sig_retry = inspect.signature(PQClient.retry_place_order)
    assert list(sig_retry.parameters) == ["self", "context"]
    for removed in ("futures_order", "stock_order", "close_position", "flatten_all"):
        assert not hasattr(PQClient, removed), f"PQClient 仍暴露 {removed}"
    for removed in ("place_order", "futures_order", "stock_order", "retry"):
        assert not hasattr(Strategy, removed), f"Strategy 仍转发 {removed}"
    assert PERIODS == (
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


def test_examples_compile_and_import_public_symbols() -> None:
    ex_dir = ROOT / "examples"
    files = sorted(ex_dir.glob("*.py"))
    assert {p.name for p in files} >= {
        "ma_cross_demo.py",
        "tick_printer.py",
        "place_and_cancel.py",
        "two_strategies_demo.py",
        "readonly_gate.py",
    }
    all_symbols = set(powerquant.__all__)
    for p in files:
        src = p.read_text(encoding="utf-8")
        compile(src, str(p), "exec")  # 语法/导入名可编译
        for m in re.finditer(
            r"from powerquant import ([^\n]+)", src
        ):
            names = [n.strip() for n in m.group(1).strip("()").split(",") if n.strip()]
            for n in names:
                assert n in all_symbols, f"{p.name} 导入非公开符号 {n}"
    gate = (ex_dir / "readonly_gate.py").read_text(encoding="utf-8")
    assert "except GateDenied" in gate
    assert "PlaceOrderError" not in gate
    assert "REST" in gate


def test_guide_lists_all_examples() -> None:
    guide = (ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
    for p in sorted((ROOT / "examples").glob("*.py")):
        assert p.name in guide, f"guide.md 示例表漏 {p.name}"


def test_readme_code_block_compiles_and_no_wait_call() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert ".wait()" not in readme
    blocks = re.findall(r"```python\n(.*?)```", readme, re.S)
    assert blocks, "README 缺 Python 上手示例"
    for i, code in enumerate(blocks):
        compile(code, f"README-python-{i}", "exec")
    assert "asyncio.run" in blocks[0]
    # 测试命令跨平台写法（Windows 与 POSIX 都给出）
    assert ".venv/Scripts/python" in readme and ".venv/bin/python" in readme


def test_docs_no_stale_retry_or_channels() -> None:
    api = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
    for doc in (api, guide):
        assert "CommandError" in doc
        assert "<prefix>/<yyyymmdd>/<rand6>/<seq:04d>" in doc or "<session>/<yyyymmdd>/<rand6>/<seq:04d>" in doc
    assert "先建流、后快照、成功才一致" in guide
    assert "REST 快照校准" in guide and "on_start" in guide
    assert "partial" in guide and "failed" in guide
    doc01 = (ROOT / "docs" / "01-行情订阅策略.md").read_text(encoding="utf-8")
    assert "self.place_order" not in doc01
    assert "self.client.place_order" in doc01
    example = (ROOT / "examples" / "place_and_cancel.py").read_text(encoding="utf-8")
    assert "self.place_order" not in example


def test_strategy_annotations_complete() -> None:
    import typing

    assert typing.get_type_hints(PQClient.place_order)["return"] is PlaceReceipt
    assert typing.get_type_hints(PQClient.retry_place_order)["return"] is PlaceReceipt
    cfg_fields = set(ClientConfig.__dataclass_fields__)
    assert {"ws_url", "rest_base", "token", "session", "ping_timeout"} <= cfg_fields
    assert "strategy_id" not in cfg_fields and "instance_id" not in cfg_fields
    assert "account" in PlaceReceipt.__dataclass_fields__
    assert "RetryContext" in powerquant.__all__
    # Strategy 类属性：session / filter；无 strategy_id；不转发交易命令
    assert hasattr(Strategy, "session") and hasattr(Strategy, "filter")
    assert not hasattr(Strategy, "strategy_id")
    assert not hasattr(Strategy, "instance_id")
    for removed in ("place_order", "futures_order", "stock_order", "retry"):
        assert not hasattr(Strategy, removed)
