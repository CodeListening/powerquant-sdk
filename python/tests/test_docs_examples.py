"""公开面/文档/示例契约测试：版本单点、__all__ 与 api.md 对齐、示例可编译、README 上手。"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import powerquant
from powerquant import (
    ClientConfig,
    CommandError,
    GateDenied,
    PERIODS,
    PlaceOrderError,
    PlaceReceipt,
    PQClient,
    Strategy,
)

ROOT = Path(__file__).resolve().parents[1]


def test_version_single_source_matches_pyproject() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
    assert m and m.group(1) == powerquant.__version__ == "0.4.0"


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
    e = CommandError("malformed", "bad", cmd="get_orders")
    assert (e.code, e.message, e.cmd) == ("malformed", "bad", "get_orders")
    po = PlaceOrderError("risk_rejected", "[gate] no", "cid-1")
    assert (po.code, po.message, po.client_order_id, po.cmd) == (
        "risk_rejected",
        "[gate] no",
        "cid-1",
        "place_order",
    )
    gd = GateDenied("forbidden", "denied")
    assert (gd.code, gd.message) == ("forbidden", "denied")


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
    assert list(inspect.signature(PQClient.rest_get).parameters) == ["self", "path", "params"]
    sig = inspect.signature(PQClient.request)
    assert sig.parameters["transport"].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["transport"].default == "rest"
    sig_po = inspect.signature(PQClient.place_order)
    assert sig_po.parameters["price"].default is None
    assert "order_type" in sig_po.parameters
    sig_cp = inspect.signature(PQClient.close_position)
    assert list(sig_cp.parameters)[:4] == ["self", "account", "inst", "volume"]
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


def test_strategy_annotations_complete() -> None:
    import typing

    assert typing.get_type_hints(Strategy.place_order)["return"] is PlaceReceipt
    assert typing.get_type_hints(Strategy.retry)["return"] is PlaceReceipt
    cfg_fields = set(ClientConfig.__dataclass_fields__)
    assert {"ws_url", "rest_base", "token", "session", "ping_timeout", "md_source"} <= cfg_fields
    assert "strategy_id" not in cfg_fields and "instance_id" not in cfg_fields
    assert "account" in PlaceReceipt.__dataclass_fields__
    # Strategy 类属性：session / filter；无 strategy_id
    assert hasattr(Strategy, "session") and hasattr(Strategy, "filter")
    assert not hasattr(Strategy, "strategy_id")
    assert not hasattr(Strategy, "instance_id")
