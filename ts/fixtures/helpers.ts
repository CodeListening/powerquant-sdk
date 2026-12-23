/** 测试假件：假 fetch（信封应答）+ 假 WebSocket（帧泵）。 */

import type { Json } from "../src/errors.js";

export interface FetchCall {
  url: string;
  init: RequestInit;
}

export function okRsp(data: Json, cmd = "x"): Response {
  return jsonRsp({ v: 1, ok: true, cmd, data });
}

export function errRsp(code: string, message: string, cmd = "x"): Response {
  return jsonRsp({ v: 1, ok: false, cmd, error: { code, message } });
}

export function jsonRsp(body: Json, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

export function fakeFetch(
  calls: FetchCall[],
  handler: (call: FetchCall) => Response | Promise<Response>,
): typeof fetch {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const call: FetchCall = { url: String(input), init: init ?? {} };
    calls.push(call);
    return handler(call);
  }) as typeof fetch;
}

/** 让 resync 三路全绿（测试进入可下单一致态的最短路径）。 */
export function snapshotRsp(call: FetchCall): Response {
  if (call.url.includes("/api/v1/accounts")) return okRsp({ accounts: [] }, "accounts");
  if (call.url.includes("/api/v1/positions")) return okRsp({ positions: [] }, "positions");
  if (call.url.includes("/api/v1/orders")) return okRsp({ orders: [] }, "orders");
  return okRsp({}, "x");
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
  onclose: (() => void) | null = null;
  onerror: (() => void) | null = null;
  autoReply: ((cmd: string) => Json) | null = null;

  constructor(readonly url: string, protocols?: string | string[]) {
    this.protocols = protocols === undefined
      ? []
      : Array.isArray(protocols) ? [...protocols] : [protocols];
    queueMicrotask(() => this.onopen?.(new Event("open")));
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
