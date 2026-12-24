"""Mock WS + REST 服务端：脚本化 hello/subscribe/gap/ping 与 REST /api/v1/cmd
及查询面，供 client/strategy 端到端单测（不依赖真实服务）。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import websockets

#: 测试默认凭证明文（REST Bearer 与 WS 子协议共用；admin 级）。
DEFAULT_TEST_TOKEN = "pq_test_token"
READONLY_TEST_TOKEN = "pq_ro_token"
TOKEN_COMMANDS = frozenset(
    {"token_create", "get_tokens", "token_update", "token_secret_get", "token_revoke",
     "token_delete"}
)


def ws_token_protocol(token: str) -> str:
    """客户端报价的 token 子协议段：pq-token.<base64url(token)>（去 = 填充）。"""
    enc = base64.urlsafe_b64encode(token.encode("utf-8")).decode("ascii").rstrip("=")
    return f"pq-token.{enc}"


def decode_ws_token(proto: str) -> str | None:
    if not proto.startswith("pq-token."):
        return None
    body = proto[len("pq-token."):]
    try:
        padded = body + "=" * (-len(body) % 4)
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001
        return None


@dataclass
class SubscribeRecord:
    topics: list[str] = field(default_factory=list)
    session: str | None = None
    last_seq: int | None = None
    filter: dict[str, Any] | None = None


class MockPQServer:
    """单连接 WS + 本地 HTTP REST（同一用例独立 server）。

    用法::

        server = MockPQServer()
        async with server.serve():
            ... 连 server.ws_url / server.rest_url
    """

    def __init__(self) -> None:
        self.ws_url: str = ""
        self.rest_url: str = ""
        self.server: Any = None
        self._http_server: Any = None
        self._http_tasks: set[asyncio.Task[Any]] = set()
        self._closing_event = asyncio.Event()
        self._ws_topics: list[str] = []

        # ---- WS 脚本面
        self.hello_seen: list[dict[str, Any]] = []
        self.subscribe_records: list[SubscribeRecord] = []
        self.unsubscribe_records: list[dict[str, Any]] = []
        self.ws_handshakes: list[dict[str, Any]] = []
        self.ws_paths: list[str] = []
        #: 下一握手强制拒绝（模拟非法/缺失 token → 401）。
        self.reject_next_ws: bool = False
        #: 下一个 subscribe 的 gap 应答（None = 正常无缺口）。
        self.next_gap: dict[str, Any] | None = None
        #: gap=replay 时随应答补发的 replay 帧。
        self.replay_frames: list[dict[str, Any]] = []
        self.received_frames: list[dict[str, Any]] = []
        self._conn: Any = None

        # ---- REST 脚本面 / 数据集
        self.rest_requests: list[dict[str, Any]] = []
        #: 逐次弹出脚本：place_order / get_order_by_client_id
        self.place_order_script: list[dict[str, Any]] = []
        self.key_query_script: list[dict[str, Any]] = []
        #: 其它命令脚本：cmd -> [scripted]；GET 脚本：path -> [scripted]
        self.rest_cmd_script: dict[str, list[dict[str, Any]]] = {}
        self.rest_get_script: dict[str, list[dict[str, Any]]] = {}
        #: HTTP 状态覆盖（GET 用 path，POST cmd 用 "cmd:<cmd>"）+ 挂起命令集合
        self.rest_status: dict[str, int] = {}
        self.hang_cmds: set[str] = set()

        self.accounts: list[dict[str, Any]] = [{"account": "acct1", "available": 100.0}]
        self.positions: list[dict[str, Any]] = []
        self.position_details: list[dict[str, Any]] = []
        self.orders: list[dict[str, Any]] = []
        self.trades: list[dict[str, Any]] = []
        self.instruments: list[dict[str, Any]] = []
        self.strategies: list[dict[str, Any]] = []
        self.quotes: list[dict[str, Any]] = []
        self.bars: list[dict[str, Any]] = []
        self._order_seq = 0

        # ---- 鉴权 / token 状态面
        #: secret -> {id, permission}
        self.tokens: dict[str, dict[str, str]] = {
            DEFAULT_TEST_TOKEN: {"id": "test-admin", "permission": "admin"},
            READONLY_TEST_TOKEN: {"id": "readonly-probe", "permission": "readonly"},
        }
        self.token_rows: dict[str, dict[str, Any]] = {
            "admin": self._token_row("admin", "系统保留", "admin", reserved=True),
            "default": self._token_row("default", "默认", "trade", protected=True),
            "test-admin": self._token_row("test-admin", "测试 admin", "admin"),
            "readonly-probe": self._token_row("readonly-probe", "只读探针", "readonly"),
        }
        self.token_secrets: dict[str, str] = {
            "default": "pq_default_secret",
            "test-admin": DEFAULT_TEST_TOKEN,
            "readonly-probe": READONLY_TEST_TOKEN,
        }
        self.token_tombstones: set[str] = set()

    @staticmethod
    def _token_row(
        id: str,
        name: str,
        permission: str,
        *,
        reserved: bool = False,
        protected: bool = False,
    ) -> dict[str, Any]:
        return {
            "id": id,
            "name": name,
            "permission": permission,
            "created_ms": 1765500000000,
            "last_used_ms": 1765500009000,
            "reserved": reserved,
            "protected": protected,
        }

    def _public_token_rows(self) -> list[dict[str, Any]]:
        return [
            dict(row)
            for tid, row in self.token_rows.items()
            if tid not in self.token_tombstones
        ]

    async def serve(self, host: str = "127.0.0.1", port: int = 0):
        self.server = await websockets.serve(
            self._handler,
            host,
            port,
            subprotocols=["pq.v1"],
            process_request=self._process_ws_request,
        )
        ws_port = self.server.sockets[0].getsockname()[1]
        self.ws_url = f"ws://{host}:{ws_port}/ws"
        self._http_server = await asyncio.start_server(self._http_handler, host, 0)
        http_port = self._http_server.sockets[0].getsockname()[1]
        self.rest_url = f"http://{host}:{http_port}"
        return self

    async def __aenter__(self) -> "MockPQServer":
        await self.serve()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self._closing_event.set()
        for task in list(self._http_tasks):
            task.cancel()
        if self._http_tasks:
            await asyncio.gather(*list(self._http_tasks), return_exceptions=True)
        if self._http_server is not None:
            self._http_server.close()
            with contextlib.suppress(Exception):
                await self._http_server.wait_closed()
            self._http_server = None
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await self.server.wait_closed()
            self.server = None
        await self.drop_connection()

    def close(self) -> None:
        self._closing_event.set()
        for task in list(self._http_tasks):
            task.cancel()
        if self._http_server is not None:
            self._http_server.close()
            self._http_server = None
        if self.server is not None:
            self.server.close()
            self.server = None

    async def push_event(self, frame: dict[str, Any]) -> None:
        """向当前连接推事件帧。/"""
        if self._conn is not None:
            await self._conn.send(json.dumps(frame, ensure_ascii=False))

    async def push_raw(self, raw: str) -> None:
        """向当前连接推原始文本帧（畸形帧测试用）。"""
        if self._conn is not None:
            await self._conn.send(raw)

    async def drop_connection(self) -> None:
        """模拟服务端断开（客户端应自动重连）。"""
        if self._conn is not None:
            conn, self._conn = self._conn, None
            with contextlib.suppress(Exception):
                await conn.close()

    # ------------------------------------------------------------ WS 协议处置

    async def _process_ws_request(self, arg1: Any, arg2: Any) -> Any:
        """握手升级前按子协议验签（缺失/非法 → 401，不进入 hello）。

        兼容 websockets 旧 API ``(path, request_headers)`` 与新 asyncio API
        ``(connection, Request)``（websockets ≥ 14 默认新实现）。
        """
        if hasattr(arg2, "headers"):
            request = arg2
            headers = request.headers
            path = str(getattr(request, "path", "") or "")
        else:
            headers = arg2
            path = arg1 if isinstance(arg1, str) else str(getattr(arg1, "path", "") or "")
        offered_raw = headers.get("Sec-WebSocket-Protocol") or ""
        offered = [p.strip() for p in str(offered_raw).split(",") if p.strip()]
        token = None
        for proto in offered:
            if proto.startswith("pq-token."):
                token = decode_ws_token(proto)
                break
        ok = (
            not self.reject_next_ws
            and "pq.v1" in offered
            and token is not None
            and token in self.tokens
        )
        self.ws_handshakes.append(
            {"path": path, "protocols": offered, "token": token, "ok": ok}
        )
        self.ws_paths.append(path)
        if ok:
            return None
        if self.reject_next_ws:
            self.reject_next_ws = False
        if hasattr(arg2, "headers"):
            try:
                from websockets.datastructures import Headers
                from websockets.http11 import Response

                return Response(
                    401,
                    "Unauthorized",
                    Headers([("Content-Type", "text/plain")]),
                    b"unauthorized",
                )
            except Exception:  # noqa: BLE001 —— 旧版本回退元组响应
                pass
        return (401, [("Content-Type", "text/plain")], b"unauthorized")

    async def _handler(self, ws: Any) -> None:
        self._conn = ws
        self._ws_topics = []
        try:
            async for raw in ws:
                req = json.loads(raw)
                self.received_frames.append(req)
                cmd = req.get("cmd")
                if cmd == "hello":
                    params = req.get("params") or {}
                    self.hello_seen.append(params)
                    await ws.send(
                        json.dumps(
                            {
                                "v": 1,
                                "type": "rsp",
                                "req_id": req["req_id"],
                                "cmd": "hello",
                                "ok": True,
                                "data": {"connected_ms": 1765500000000},
                            }
                        )
                    )
                elif cmd == "subscribe":
                    params = req.get("params") or {}
                    self.subscribe_records.append(
                        SubscribeRecord(
                            topics=list(params.get("topics") or []),
                            session=params.get("session"),
                            last_seq=params.get("last_seq"),
                            filter=params.get("filter"),
                        )
                    )
                    self._ws_topics = list(params.get("topics") or [])
                    gap = self.next_gap
                    self.next_gap = None
                    await ws.send(
                        json.dumps(
                            {
                                "v": 1,
                                "type": "rsp",
                                "req_id": req["req_id"],
                                "cmd": "subscribe",
                                "ok": True,
                                "data": {
                                    "topics": self._ws_topics,
                                    "session": params.get("session"),
                                    "gap": gap,
                                },
                            }
                        )
                    )
                    if gap and gap.get("advice") == "replay":
                        for f in self.replay_frames:
                            await ws.send(json.dumps(f, ensure_ascii=False))
                elif cmd == "unsubscribe":
                    params = req.get("params") or {}
                    removed = list(params.get("topics") or [])
                    self.unsubscribe_records.append({"topics": removed})
                    drop = set(removed)
                    self._ws_topics = [t for t in self._ws_topics if t not in drop]
                    await ws.send(
                        json.dumps(
                            {
                                "v": 1,
                                "type": "rsp",
                                "req_id": req["req_id"],
                                "cmd": "unsubscribe",
                                "ok": True,
                                "data": {"removed": removed, "topics": self._ws_topics},
                            }
                        )
                    )
                elif cmd == "ping":
                    await ws.send(
                        json.dumps(
                            {
                                "v": 1,
                                "type": "rsp",
                                "req_id": req["req_id"],
                                "cmd": "ping",
                                "ok": True,
                                "data": {"pong": True, "ts": 1765500000000},
                            }
                        )
                    )
                else:
                    await ws.send(
                        json.dumps(
                            {
                                "v": 1,
                                "type": "rsp",
                                "req_id": req.get("req_id", "?"),
                                "cmd": str(cmd),
                                "ok": False,
                                "error": {
                                    "code": "malformed",
                                    "message": f"未知/非 WS 命令 {cmd}（WS 仅 hello/subscribe/unsubscribe/ping）",
                                },
                            }
                        )
                    )
        except (websockets.ConnectionClosed, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            if self._conn is ws:
                self._conn = None

    # ------------------------------------------------------------ HTTP 面

    async def _http_handler(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._http_tasks.add(task)
        try:
            request_line = await reader.readline()
            if not request_line:
                return
            parts = request_line.decode("utf-8", "replace").strip().split(" ", 2)
            if len(parts) < 2:
                return
            method, target = parts[0], parts[1]
            headers: dict[str, str] = {}
            while True:
                line = await reader.readline()
                if not line or line in (b"\r\n", b"\n"):
                    break
                k, _, v = line.decode("utf-8", "replace").partition(":")
                headers[k.strip().lower()] = v.strip()
            length = int(headers.get("content-length", "0") or 0)
            raw_body = await reader.readexactly(length) if length > 0 else b""
            body = json.loads(raw_body) if raw_body else None
            parsed = urlparse(target)
            path = parsed.path
            params = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
            self.rest_requests.append(
                {"method": method, "path": path, "params": params, "body": body, "headers": headers}
            )
            auth_token = None
            auth_header = headers.get("authorization", "")
            if auth_header.lower().startswith("bearer "):
                auth_token = auth_header[7:].strip()
            auth = self.tokens.get(auth_token or "")
            if auth is None:
                status, rsp = 401, _rsp(
                    "-", path, {"ok": False, "error": {"code": "unauthorized", "message": "mock 无/坏凭证"}}
                )
            else:
                status, rsp = await self._handle_http(method, path, params, body, auth)
            payload = json.dumps(rsp, ensure_ascii=False).encode("utf-8")
            writer.write(
                f"HTTP/1.1 {status} OK\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                f"Content-Length: {len(payload)}\r\n"
                "Connection: close\r\n\r\n".encode("ascii")
                + payload
            )
            await writer.drain()
        except (asyncio.CancelledError, ConnectionError, ValueError):
            pass
        finally:
            if task is not None:
                self._http_tasks.discard(task)
            with contextlib.suppress(Exception):
                writer.close()

    async def _handle_http(
        self,
        method: str,
        path: str,
        params: dict[str, str],
        body: Any,
        auth: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        if method == "POST" and path == "/api/v1/cmd":
            req = body or {}
            cmd = str(req.get("cmd", ""))
            req_id = req.get("req_id")
            if cmd in TOKEN_COMMANDS and auth.get("permission") != "admin":
                return 403, _rsp(
                    req_id, cmd, {"ok": False, "error": {"code": "forbidden", "message": "admin only"}}
                )
            if cmd in self.hang_cmds:
                # 挂起应答直到客户端超时/关闭或服务端关闭
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._closing_event.wait(), timeout=30)
                return 200, _rsp(req_id, cmd, {"ok": True, "data": {}})
            scripted = await self._script_for_cmd(cmd, req.get("params") or {})
            status = int(scripted.get("status") or 0)
            if not status:
                status = int(self.rest_status.get(f"cmd:{cmd}") or self.rest_status.get(cmd) or 0)
            if status in (401, 403):
                code = "unauthorized" if status == 401 else "forbidden"
                return status, _rsp(
                    req_id, cmd, {"ok": False, "error": {"code": code, "message": "mock denied"}}
                )
            if not status:
                err = scripted.get("error") or {}
                if not scripted.get("ok", True):
                    if err.get("code") == "unauthorized":
                        status = 401
                    elif err.get("code") == "forbidden":
                        status = 403
                if not status:
                    status = 200
            return status, _rsp(req_id, cmd, scripted)

        if method == "GET":
            status = int(self.rest_status.get(path) or 0)
            if path == "/api/v1/tokens" and auth.get("permission") != "admin":
                return 403, _rsp(
                    "-", path, {"ok": False, "error": {"code": "forbidden", "message": "admin only"}}
                )
            if path == "/api/v1/tokens" and not status:
                return 200, _rsp(
                    "-", path, {"ok": True, "data": {"tokens": self._public_token_rows(), "count": len(self._public_token_rows())}}
                )
            cmap = {
                "/api/v1/accounts": "get_accounts",
                "/api/v1/positions": "get_positions",
                "/api/v1/orders": "orders",
                "/api/v1/trades": "trades",
                "/api/v1/position_details": "position_details",
                "/api/v1/account_instruments": "get_account_instruments",
                "/api/v1/quote": "quote",
                "/api/v1/kline": "kline",
            }
            cmd = cmap.get(path, path)
            if status in (401, 403):
                code = "unauthorized" if status == 401 else "forbidden"
                return status, _rsp("-", cmd, {"ok": False, "error": {"code": code, "message": "mock denied"}})
            if self.rest_get_script.get(path):
                scripted = self.rest_get_script[path].pop(0)
            elif path in cmap:
                scripted = {"ok": True, "data": self._default_get_data(path, params)}
            else:
                scripted = {
                    "ok": False,
                    "error": {"code": "malformed", "message": f"未知 GET 路径 {path}"},
                }
            st = int(scripted.get("status") or status or 200)
            if st in (401, 403):
                code = "unauthorized" if st == 401 else "forbidden"
                return st, _rsp("-", cmd, {"ok": False, "error": {"code": code, "message": "mock denied"}})
            return st, _rsp("-", cmd, scripted)

        return 404, _rsp("-", "http", {"ok": False, "error": {"code": "malformed", "message": f"mock 未实现 {method} {path}"}})

    async def _script_for_cmd(self, cmd: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.rest_cmd_script.get(cmd):
            return self.rest_cmd_script[cmd].pop(0)
        if cmd == "place_order":
            if self.place_order_script:
                return self.place_order_script.pop(0)
            self._order_seq += 1
            return {
                "ok": True,
                "data": {
                    "accepted": True,
                    "order_ref": f"acct1/20261220/{self._order_seq:06d}",
                    "client_order_id": params.get("client_order_id"),
                    "state": "accepted",
                    "source": "strategy:test-admin",
                },
            }
        if cmd == "get_order_by_client_id":
            if self.key_query_script:
                return self.key_query_script.pop(0)
            return {"ok": False, "error": {"code": "empty", "message": "未知幂等键"}}
        if cmd == "get_order":
            oid = str(params.get("order_id", ""))
            for row in self.orders:
                if str(row.get("order_id", "")) == oid:
                    return {"ok": True, "data": row}
            return {"ok": False, "error": {"code": "empty", "message": f"未知订单号 {oid}"}}
        if cmd in (
            "cancel_order",
            "get_strategies",
            "get_accounts",
            "get_orders",
            "get_positions",
            "get_trades",
            "get_position_details",
            "get_account_instruments",
            "get_order_by_client_id",
        ):
            return {"ok": True, "data": self._default_cmd_data(cmd, params)}
        if cmd in TOKEN_COMMANDS:
            return self._handle_token_cmd(cmd, params)
        return {"ok": False, "error": {"code": "malformed", "message": f"mock 未知命令 {cmd}"}}

    def _handle_token_cmd(self, cmd: str, params: dict[str, Any]) -> dict[str, Any]:
        if cmd == "get_tokens":
            rows = self._public_token_rows()
            return {"ok": True, "data": {"tokens": rows, "count": len(rows)}}
        tid = str(params.get("id") or "")
        if cmd == "token_create":
            if (
                not tid
                or len(tid) > 64
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", tid)
                or tid in ("admin", "default")
                or tid in self.token_rows
                or tid in self.token_tombstones
            ):
                return {"ok": False, "error": {"code": "malformed", "message": f"非法/重复 id {tid!r}"}}
            permission = str(params.get("permission") or "readonly")
            if permission not in ("readonly", "trade", "admin"):
                return {"ok": False, "error": {"code": "malformed", "message": "permission 词表外"}}
            name = str(params.get("name") if params.get("name") is not None else tid)
            row = self._token_row(tid, name, permission)
            row["created_ms"] = int(time.time() * 1000)
            self.token_rows[tid] = row
            secret = str(params.get("token") or f"pq_{secrets.token_hex(8)}")
            self.token_secrets[tid] = secret
            self.tokens[secret] = {"id": tid, "permission": permission}
            return {
                "ok": True,
                "data": {
                    "id": tid,
                    "name": name,
                    "permission": permission,
                    "created_ms": row["created_ms"],
                },
            }
        if cmd == "token_update":
            if tid == "admin":
                return {"ok": False, "error": {"code": "forbidden", "message": "保留行不可改"}}
            row = self.token_rows.get(tid)
            if row is None or tid in self.token_tombstones:
                return {"ok": False, "error": {"code": "empty", "message": f"无此 token {tid}"}}
            if params.get("name") is not None:
                row["name"] = str(params["name"])
            if params.get("permission") is not None:
                permission = str(params["permission"])
                if permission not in ("readonly", "trade", "admin"):
                    return {"ok": False, "error": {"code": "malformed", "message": "permission 词表外"}}
                row["permission"] = permission
                if tid in self.token_secrets:
                    self.tokens[self.token_secrets[tid]]["permission"] = permission
            if params.get("token") is not None:
                old = self.token_secrets.get(tid)
                if old:
                    self.tokens.pop(old, None)
                new_secret = str(params["token"])
                self.token_secrets[tid] = new_secret
                self.tokens[new_secret] = {"id": tid, "permission": str(row["permission"])}
            return {
                "ok": True,
                "data": {
                    "id": tid,
                    "name": row["name"],
                    "permission": row["permission"],
                    "updated_ms": int(time.time() * 1000),
                },
            }
        if cmd == "token_secret_get":
            if tid == "admin":
                return {"ok": False, "error": {"code": "forbidden", "message": "保留行不可看 secret"}}
            secret = self.token_secrets.get(tid)
            if secret is None:
                return {"ok": False, "error": {"code": "empty", "message": f"无备份 {tid}"}}
            return {"ok": True, "data": {"id": tid, "token": secret}}
        if cmd == "token_revoke":
            if tid == "admin" or tid == "default":
                return {"ok": False, "error": {"code": "forbidden", "message": "保护/保留行不可删"}}
            if tid not in self.token_rows or tid in self.token_tombstones:
                return {"ok": False, "error": {"code": "empty", "message": f"无此 token {tid}"}}
            self.token_tombstones.add(tid)
            secret = self.token_secrets.pop(tid, None)
            if secret:
                self.tokens.pop(secret, None)
            return {"ok": True, "data": {"revoked": tid}}
        if cmd == "token_delete":
            if tid == "admin" or tid == "default":
                return {"ok": False, "error": {"code": "forbidden", "message": "保护/保留行不可删"}}
            if tid not in self.token_rows:
                return {"ok": False, "error": {"code": "malformed", "message": f"无此 token {tid}"}}
            self.token_rows.pop(tid, None)
            self.token_tombstones.discard(tid)
            secret = self.token_secrets.pop(tid, None)
            if secret:
                self.tokens.pop(secret, None)
            return {"ok": True, "data": {"deleted": tid}}
        return {"ok": False, "error": {"code": "malformed", "message": f"未知 token 命令 {cmd}"}}

    def _default_cmd_data(self, cmd: str, params: dict[str, Any]) -> dict[str, Any]:
        account = params.get("account")
        if cmd == "cancel_order":
            return {"cancelled": params.get("order_id")}
        if cmd == "get_strategies":
            return {"strategies": list(self.strategies)}
        if cmd == "get_accounts":
            return {"accounts": list(self.accounts)}
        if cmd == "get_orders":
            rows = [r for r in self.orders if not account or r.get("account") == account]
            status = params.get("status")
            if status:
                rows = [r for r in rows if r.get("status") == status]
            source = params.get("source")
            if source:
                rows = [r for r in rows if r.get("source") == source]
            return {"orders": rows, "count": len(rows)}
        if cmd == "get_positions":
            rows = [r for r in self.positions if not account or r.get("account") == account]
            return {"positions": rows, "count": len(rows)}
        if cmd == "get_trades":
            rows = [r for r in self.trades if not account or r.get("account") == account]
            return {"trades": rows, "count": len(rows)}
        if cmd == "get_position_details":
            rows = [r for r in self.position_details if not account or r.get("account") == account]
            return {"details": rows, "count": len(rows)}
        if cmd == "get_account_instruments":
            return {
                "channel": params.get("channel"),
                "account": params.get("account"),
                "count": len(self.instruments),
                "instruments": list(self.instruments),
            }
        return {}

    def _default_get_data(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        account = params.get("account")
        if path == "/api/v1/accounts":
            return {"accounts": list(self.accounts)}
        if path == "/api/v1/positions":
            rows = [r for r in self.positions if not account or r.get("account") == account]
            return {"positions": rows, "count": len(rows)}
        if path == "/api/v1/orders":
            rows = [r for r in self.orders if not account or r.get("account") == account]
            status = params.get("status")
            if status:
                rows = [r for r in rows if r.get("status") == status]
            source = params.get("source")
            if source:
                rows = [r for r in rows if r.get("source") == source]
            return {"orders": rows, "count": len(rows)}
        if path == "/api/v1/trades":
            rows = [r for r in self.trades if not account or r.get("account") == account]
            return {"trades": rows, "count": len(rows)}
        if path == "/api/v1/position_details":
            rows = [r for r in self.position_details if not account or r.get("account") == account]
            return {"details": rows, "count": len(rows)}
        if path == "/api/v1/account_instruments":
            return {
                "channel": params.get("channel", ""),
                "account": account,
                "count": len(self.instruments),
                "instruments": list(self.instruments),
            }
        if path == "/api/v1/quote":
            return {"quotes": list(self.quotes)}
        if path == "/api/v1/kline":
            bars = list(self.bars)
            actual_begin = bars[0].get("ts") if bars else None
            actual_end = bars[-1].get("ts") if bars else None
            return {
                "symbol": params.get("symbol", ""),
                "period": params.get("period", "M1"),
                "actual_begin_ts": actual_begin,
                "actual_end_ts": actual_end,
                "bars": bars,
                "meta": {
                    "source": "memory",
                    "actual_begin_ts": actual_begin,
                    "actual_end_ts": actual_end,
                    "gaps": [],
                    "remote": None,
                },
            }
        return {}


def _rsp(req_id: Any, cmd: str, scripted: dict[str, Any]) -> dict[str, Any]:
    ok = bool(scripted.get("ok", True))
    out: dict[str, Any] = {
        "v": 1,
        "type": "rsp",
        "req_id": req_id,
        "cmd": cmd,
        "ok": ok,
    }
    if ok:
        out["data"] = scripted.get("data", {})
    else:
        out["error"] = scripted.get("error") or {"code": "unknown", "message": ""}
    return out


@contextlib.asynccontextmanager
async def running_server():
    server = MockPQServer()
    await server.serve()
    try:
        yield server
    finally:
        await server.aclose()
