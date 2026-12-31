/** 交易会话静默（channel_stopped / channel_resumed）等价语义测试。 */

import test from "node:test";
import assert from "node:assert/strict";

import { PQClient, type PQClientOptions } from "../src/client.js";
import { CommandError, PlaceOrderError, type Json } from "../src/errors.js";
import { FakeWS, fakeFetch, okRsp, snapshotRsp, syncRsp, type FetchCall } from "../fixtures/helpers.js";

const ORDER = { account: "a", inst: "au2612.SHFE", direction: "buy", offset: "open", price: 300, volume: 1 };

function channelFrame(code: string, channel = "ctp"): Json {
  return {
    v: 1,
    type: "event",
    topic: `hq.channel:${channel}`,
    ts: 1,
    seq: 0,
    replay: true,
    data: {
      code,
      channel,
      status: code === "channel_stopped" ? "disconnected" : "connected",
      error: null,
    },
  };
}

async function waitFor(pred: () => boolean, timeoutMs = 1000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!pred()) {
    if (Date.now() > deadline) throw new Error("waitFor 超时");
    await new Promise((r) => setTimeout(r, 10));
  }
}

function wsClient(extra: Partial<PQClientOptions> = {}) {
  const wsList: FakeWS[] = [];
  const calls: FetchCall[] = [];
  const factory = (url: string, protocols?: string | string[]): WebSocket => {
    const ws = new FakeWS(url, protocols);
    ws.autoReply = (cmd: string): Json => {
      if (cmd === "hello") return { connected_ms: 1765500000000 };
      if (cmd === "subscribe") return {};
      return { pong: true };
    };
    wsList.push(ws);
    return ws as unknown as WebSocket;
  };
  const client = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "silent-session",
    fetchImpl: fakeFetch(calls, (c) => {
      const sync = syncRsp(c);
      if (sync) return sync;
      if (c.url.includes("/api/v1/cmd")) {
        const body = JSON.parse(String(c.init.body)) as Json;
        const cmd = String(body.cmd);
        const p = (body.params ?? {}) as Json;
        if (cmd === "place_order") {
          return okRsp({
            accepted: true, order_ref: "r1", client_order_id: p.client_order_id,
            state: "accepted", source: "strategy:test",
          }, cmd);
        }
        if (cmd === "get_order_by_client_id") {
          return okRsp({
            account: p.account, client_order_id: p.client_order_id,
            order_ref: "r1", state: "accepted", source: "strategy:test",
          }, cmd);
        }
        return okRsp({}, cmd);
      }
      return snapshotRsp(c);
    }),
    webSocketFactory: factory,
    pingTimeoutMs: 0,
    ...extra,
  });
  return { client, calls, wsList };
}

test("channel_stopped → 静默仅心跳；channel_resumed → 校准后恢复交易", async () => {
  const { client, calls, wsList } = wsClient({ token: "t1" });
  const snapshots: import("../src/models.js").ResyncResult[] = [];
  client.addResyncHandler((s) => { snapshots.push(s); });
  await client.connect(["order:*"]);
  await client.subscribe(["fut.tick:*"], null, "md:ctp:default");
  const ws = wsList[0];

  ws.emit(channelFrame("channel_stopped"));
  assert.equal(client.silent, true);
  assert.equal(client.consistent, false);
  assert.equal(ws.closed, false);
  await (client as any).wsRequest("ping", {});
  assert.equal(ws.lastReq().cmd, "ping");

  const before = calls.length;
  await assert.rejects(
    () => client.placeOrder(ORDER),
    (e: unknown) => e instanceof PlaceOrderError && e.code === "trading_session_offline",
  );
  await assert.rejects(
    () => client.getOrders("acct1"),
    (e: unknown) => e instanceof CommandError && e.code === "trading_session_offline",
  );
  assert.equal(calls.length, before, "静默期间不发下单/交易查询");

  ws.emit(channelFrame("channel_resumed"));
  await waitFor(() => !client.silent && client.consistent);
  assert.ok(snapshots.some((s) => s.reason === "channel_resumed"));
  const r = await client.placeOrder(ORDER);
  assert.equal(r.state, "accepted");
  assert.equal(wsList.length, 1, "WS 不断");
  await client.close();
});

test("登录登出循环下 WS 不断、静默可反复切换", async () => {
  const { client, wsList } = wsClient({ token: "t1" });
  await client.connect(["order:*"]);
  await client.subscribe(["fut.tick:*"], null, "md:ctp:default");
  const ws = wsList[0];
  for (let i = 0; i < 3; i += 1) {
    ws.emit(channelFrame("channel_stopped"));
    assert.equal(client.silent, true);
    ws.emit(channelFrame("channel_resumed"));
    await waitFor(() => !client.silent && client.consistent);
    assert.equal(ws.closed, false);
  }
  assert.equal(wsList.length, 1);
  await client.close();
});
