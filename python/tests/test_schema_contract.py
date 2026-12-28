"""契约校验：SDK 构造帧对 `docs/strategy-api/schema/` JSON Schema
逐份校验——「SDK 由 schema 校验（或生成）」的落地面。

``tests`` 直跑形态（不安装包）会缺 powerquant——conftest 已把 src 加 sys.path。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

from powerquant import Req  # noqa: E402
from powerquant.client import PlaceReceipt  # noqa: E402

def _find_schema_dir() -> Path:
    """定位本仓 `docs/strategy-api/schema/` 目录。"""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "docs" / "strategy-api" / "schema"
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("docs/strategy-api/schema not found")


SCHEMA_DIR = _find_schema_dir()


def load_schema(name: str) -> dict:
    return json.loads((SCHEMA_DIR / name).read_text(encoding="utf-8"))


def test_place_order_request_matches_schemas() -> None:
    req = Req(
        cmd="place_order",
        params={
            "account": "acct1",
            "inst": "rb2705.SHFE",
            "direction": "buy",
            "offset": "open",
            "order_type": "gfd",
            "price": 3200.0,
            "volume": 1,
            "sync_ticket": "session:0:example",
            "client_order_id": "ma-cross/20261214/0001",
        },
    )
    frame = json.loads(req.to_json())
    jsonschema.validate(frame, load_schema("envelope.req.json"))
    jsonschema.validate(frame["params"], load_schema("place_order.params.json"))
    frame["params"]["sync_ticket"] = {"ticket_id": "session:0:example"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(frame["params"], load_schema("place_order.params.json"))
    del frame["params"]["sync_ticket"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(frame["params"], load_schema("place_order.params.json"))


def test_place_order_receipt_matches_rsp_schema() -> None:
    data = {
        "accepted": True,
        "order_ref": "acct1/20261214/000001",
        "client_order_id": "ma-cross/20261214/0001",
        "state": "accepted",
        "source": "strategy:ma-cross",
    }
    jsonschema.validate(data, load_schema("place_order.rsp.json"))
    receipt = PlaceReceipt(
        order_ref=data["order_ref"], client_order_id=data["client_order_id"],
        state=data["state"], source=data["source"],
    )
    assert receipt.order_ref == data["order_ref"]


def test_order_row_schema_accepts_gateway_echo_shape() -> None:
    order_row = {
        "order_id": "stub:acct1:s-1",
        "order_ref": "acct1/20261214/000001",
        "account": "acct1",
        "inst": "au2612.SHFE",
        "direction": "buy",
        "offset": "open",
        "order_type": "gfd",
        "price": 920.0,
        "volume": 2,
        "traded_volume": 0,
        "avg_trade_price": None,
        "status": "submitted",
        "source": "strategy:ma-cross",
        "channel": "stub",
        "ts": 1765500000121,
        "client_order_id": "ma-cross/20261214/0001",
    }
    jsonschema.validate(order_row, load_schema("order.json"))


def test_schemas_dir_complete() -> None:
    expected = {
        "envelope.req.json",
        "envelope.rsp.json",
        "envelope.event.json",
        "hello.params.json",
        "subscribe.params.json",
        "place_order.params.json",
        "place_order.rsp.json",
        "sync_init.params.json",
        "sync_confirm.params.json",
        "sync_confirm.rsp.json",
        "order.json",
    }
    actual = {p.name for p in SCHEMA_DIR.glob("*.json")}
    assert expected <= actual, f"缺 schema: {expected - actual}"
