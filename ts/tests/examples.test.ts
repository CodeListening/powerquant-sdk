import test from "node:test";
import assert from "node:assert/strict";

import { FakeWS, bodyOf, fakeFetch, okRsp, syncRsp, type FetchCall } from "../fixtures/helpers.js";
import type { Json } from "../src/errors.js";

class AutoWS extends FakeWS {
  static made: AutoWS[] = [];
  constructor(url: string, protocols?: string | string[]) {
    super(url, protocols);
    AutoWS.made.push(this);
    this.autoReply = (cmd: string): Json =>
      cmd === "hello" ? {} : cmd === "subscribe" ? { gap: { advice: "none" } } : {};
  }
}

async function withBrowserGlobals<T>(
  wsFactory: typeof WebSocket,
  run: () => Promise<T>,
  fetchImpl: typeof fetch = globalThis.fetch,
): Promise<T> {
  const origWS = globalThis.WebSocket;
  const origFetch = globalThis.fetch;
  globalThis.WebSocket = wsFactory;
  globalThis.fetch = fetchImpl;
  try {
    return await run();
  } finally {
    globalThis.WebSocket = origWS;
    globalThis.fetch = origFetch;
  }
}

test("examples/tick-printer.ts 走假 WS 完成 hello/subscribe（平铺 API）", async () => {
  AutoWS.made = [];
  const origSetTimeout = globalThis.setTimeout;
  // 示例是长驻进程，unref 示例内 ping 定时器避免拖住测试进程。
  globalThis.setTimeout = ((fn: (...a: unknown[]) => void, ms?: number, ...a: unknown[]) => {
    const t = origSetTimeout(fn, ms, ...a) as ReturnType<typeof setTimeout> & { unref?: () => void };
    if ((ms ?? 0) >= 1000) t.unref?.(); // 只 unref ping 长定时器，保留 0ms 假响应定时器
    return t;
  }) as typeof setTimeout;
  try {
    await withBrowserGlobals(AutoWS as unknown as typeof WebSocket, async () => {
      await import("../examples/tick-printer.js");
    });
  } finally {
    globalThis.setTimeout = origSetTimeout;
  }
  const ws = AutoWS.made[0];
  assert.ok(ws);
  assert.ok(ws.protocols.includes("pq.v1"));
  assert.ok(ws.protocols.some((p) => p.startsWith("pq-token.")));
  const cmds = ws.sent.map((s) => JSON.parse(s) as Json);
  assert.deepEqual(cmds.map((r) => r.cmd), ["hello", "subscribe"]);
  const params = cmds[1].params as Json;
  assert.equal(params.channel, "md:ctp:default");
  assert.deepEqual(params.topics, ["fut.tick:*"]);
});

test("examples/place-and-cancel.ts 走假 WS+fetch 完成下单/查单/撤单（平铺 API）", async () => {
  AutoWS.made = [];
  const calls: FetchCall[] = [];
  const fetchImpl = fakeFetch(calls, (c) => {
    const sync = syncRsp(c);
    if (sync) return sync;
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") {
      const p = bodyOf(c).params as Json;
      return okRsp({
        accepted: true, order_ref: "r1", client_order_id: p.client_order_id,
        state: "accepted", source: "strategy:test-admin",
      }, cmd);
    }
    if (cmd === "get_order_by_client_id") {
      const p = bodyOf(c).params as Json;
      return okRsp({
        account: p.account, client_order_id: p.client_order_id,
        state: "accepted", order_ref: "r1", source: "strategy:test-admin",
        order_id: "ord-1",
      }, cmd);
    }
    if (cmd === "cancel_order") return okRsp({ cancelled: "ord-1" }, cmd);
    return okRsp({}, cmd);
  });
  await withBrowserGlobals(AutoWS as unknown as typeof WebSocket, async () => {
    await import("../examples/place-and-cancel.js");
  }, fetchImpl);
  const cmds = calls
    .filter((c) => c.url.includes("/api/v1/cmd"))
    .map((c) => String(bodyOf(c).cmd));
  for (const expected of ["sync_init", "sync_confirm", "place_order", "get_order_by_client_id", "cancel_order"]) {
    assert.ok(cmds.includes(expected), `缺命令 ${expected}: ${cmds.join(",")}`);
  }
  const place = calls.find((c) => String(bodyOf(c).cmd) === "place_order")!;
  const params = bodyOf(place).params as Json;
  assert.equal(params.direction, "buy");
  assert.equal(params.order_type, "gfd");
  assert.equal(params.offset, "open");
});
