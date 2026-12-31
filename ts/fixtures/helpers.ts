/** 测试假件：假 fetch（信封应答）+ 假 WebSocket（帧泵）。 */

import type { Json } from "../src/errors.js";

export interface FetchCall {
  url: string;
  init: RequestInit;
}

export function okRsp(data: Json, cmd = ""): Response {
  return jsonRsp({ v: 1, type: "rsp", req_id: "", ok: true, cmd, data });
}

export function errRsp(code: string, message: string, cmd = ""): Response {
  return jsonRsp({ v: 1, type: "rsp", req_id: "", ok: false, cmd, error: { code, message } });
}

export function jsonRsp(body: Json, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

/** 原样返回（不补信封字段）：用于显式注入缺 v/type/req_id/cmd 的坏信封。 */
export function rawJsonRsp(body: Json, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "x-pq-test-raw": "1" },
  });
}

function requestBody(call: FetchCall): Json | null {
  try {
    const out = JSON.parse(String(call.init.body ?? ""));
    return out && typeof out === "object" && !Array.isArray(out) ? (out as Json) : null;
  } catch {
    return null;
  }
}

export function fakeFetch(
  calls: FetchCall[],
  handler: (call: FetchCall) => Response | Promise<Response>,
): typeof fetch {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const call: FetchCall = { url: String(input), init: init ?? {} };
    calls.push(call);
    const rsp = await handler(call);
    // 忠实响应对象（含假 json()/非 JSON）与显式 raw 注入原样返回。
    if (!rsp || typeof rsp.clone !== "function" || !rsp.headers ||
        rsp.headers.get("x-pq-test-raw") === "1" ||
        !(rsp.headers.get("content-type") ?? "").includes("application/json")) {
      return rsp;
    }
    try {
      const body = JSON.parse(await rsp.clone().text()) as Json;
      if (!body || typeof body !== "object" || Array.isArray(body) || !("ok" in body)) {
        return rsp;
      }
      const req = requestBody(call);
      if (body.v === undefined) body.v = 1;
      if (body.type === undefined) body.type = "rsp";
      if (body.req_id === undefined || body.req_id === "") {
        body.req_id = typeof req?.req_id === "string" ? req.req_id : "-";
      }
      if (body.cmd === undefined || body.cmd === "") {
        body.cmd = typeof req?.cmd === "string" ? req.cmd : "x";
      }
      return new Response(JSON.stringify(body), {
        status: rsp.status, statusText: rsp.statusText, headers: rsp.headers,
      });
    } catch {
      return rsp;
    }
  }) as typeof fetch;
}

/** 让 resync 三路全绿（测试进入可下单一致态的最短路径）。 */
export function snapshotRsp(call: FetchCall): Response {
  if (call.url.includes("/api/v1/funds")) return okRsp({ accounts: [] }, "funds");
  if (call.url.includes("/api/v1/positions")) return okRsp({ positions: [] }, "positions");
  if (call.url.includes("/api/v1/orders")) return okRsp({ orders: [] }, "orders");
  let cmd = "x";
  try {
    const parsed = JSON.parse(String(call.init.body ?? "")) as Json;
    if (typeof parsed.cmd === "string") cmd = parsed.cmd;
  } catch {
    // GET/非 JSON 请求保持占位 cmd
  }
  return okRsp({}, cmd);
}

export class FakeWS {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;

  readyState = 1;
  sent: string[] = [];
  closed = false;
  protocols: string[];
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent<string>) => void) | null = null;
  onclose: ((ev?: { code?: number; reason?: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  autoReply: ((cmd: string) => Json) | null = null;

  constructor(
    readonly url: string,
    protocols?: string | string[],
    readonly mode: "open" | "reject" = "open",
  ) {
    this.protocols = protocols === undefined
      ? []
      : Array.isArray(protocols) ? [...protocols] : [protocols];
    queueMicrotask(() => {
      if (this.mode === "reject") {
        // 握手被拒且不可读（浏览器不暴露 HTTP 状态）→ 无法 onopen
        this.readyState = 3;
        this.onerror?.();
        this.onclose?.();
        return;
      }
      this.onopen?.(new Event("open"));
    });
  }

  send(data: string): void {
    this.sent.push(data);
    const req = JSON.parse(data) as Json;
    if (this.autoReply) {
      const payload = this.autoReply(String(req.cmd));
      setTimeout(() => this.reply(payload, true, String(req.cmd)), 0);
    }
  }

  close(): void {
    this.closed = true;
    this.readyState = 3;
    this.onclose?.();
  }

  /** 以指定关闭码/原因触发 onclose（如 1008 need_login）。 */
  closeWith(code: number, reason: string): void {
    this.closed = true;
    this.readyState = 3;
    this.onclose?.({ code, reason });
  }

  emit(frame: Json): void {
    this.onmessage?.({ data: JSON.stringify(frame) } as MessageEvent<string>);
  }

  lastReq(): Json {
    return JSON.parse(this.sent[this.sent.length - 1] ?? "{}") as Json;
  }

  /** 按最近一条请求回一个 rsp（事件帧可另用 emit）。 */
  reply(data: Json, ok = true, cmd = "x"): void {
    const req = this.lastReq();
    this.emit({ v: 1, type: "rsp", req_id: req.req_id, cmd, ok, data });
  }

  replyError(code: string, message: string, cmd = "x"): void {
    const req = this.lastReq();
    this.emit({ v: 1, type: "rsp", req_id: req.req_id, cmd, ok: false, error: { code, message } });
  }
}

export function timeoutError(): Error {
  const e = new Error("模拟请求超时");
  e.name = "TimeoutError";
  return e;
}

export function bodyOf(call: FetchCall): Json {
  return JSON.parse(String(call.init.body ?? "{}")) as Json;
}

export function paramsOf(call: FetchCall): Json {
  return (bodyOf(call).params ?? {}) as Json;
}

let syncTicketSeq = 0;

/** W-8 票据门假件：只收有效字符串票；对象/数字/null/空白按 ticket_missing 拒。
 *  W-9：任意 source 自报字段先 malformed 拒，零副作用。 */
export function ticketGateRsp(c: FetchCall): Response | undefined {
  if (bodyOf(c).cmd !== "place_order") return undefined;
  const p = paramsOf(c);
  if ("source" in p) {
    const msg = "place_order 不再接受 source 自报字段；来源由服务端按凭证绑定";
    return jsonRsp({
      v: 1, type: "rsp", req_id: bodyOf(c).req_id, cmd: "place_order", ok: false,
      error: {
        code: "malformed", message: msg,
        details: { account: p.account ?? "", op: "place_order", reason: msg },
      },
    });
  }
  const raw = p.sync_ticket;
  if (typeof raw === "string" && raw.startsWith("signed-")) {
    return okRsp({
      accepted: true, order_ref: `ref-${String(p.client_order_id ?? "1")}`,
      client_order_id: p.client_order_id ?? null, state: "accepted", source: "strategy:test",
    }, "place_order");
  }
  return jsonRsp({
    v: 1, type: "rsp", req_id: bodyOf(c).req_id, cmd: "place_order", ok: false,
    error: {
      code: "inconsistent", message: "下单缺少 sync_ticket",
      details: { cause: "ticket_missing", reason: "ticket_missing", op: "place_order" },
    },
  });
}

export function syncRsp(c: FetchCall): Response | undefined {
  const cmd = bodyOf(c).cmd;
  const { session, transport } = paramsOf(c);
  const meta = { session, watermark_seq: 11, epoch: 2 };
  if (cmd === "sync_init") return okRsp({
    ...meta, transport, snapshot: { accounts: [], positions: [], orders: [], trades: [] },
  }, cmd);
  if (cmd === "sync_confirm") return okRsp({
    consistent: true,
    sync_ticket: {
      ...meta, ticket_id: `signed-${++syncTicketSeq}`, expires_at: Date.now() + 300000,
    },
  }, cmd);
  return undefined;
}
