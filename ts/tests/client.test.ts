import test from "node:test";
import assert from "node:assert/strict";

import {
  PQClient, type PQClientOptions, type PlaceReceipt,
} from "../src/client.js";
import {
  CommandError, GateDeniedError, InconsistentStateError, PlaceOrderError, PQError,
  UnknownOutcomeError, type Json,
} from "../src/errors.js";
import { Strategy } from "../src/strategy.js";
import {
  FakeWS, bodyOf, fakeFetch, jsonRsp, okRsp, paramsOf,
  snapshotRsp, timeoutError, type FetchCall,
} from "../fixtures/helpers.js";

type ResponseFn = () => Response;

function handler(overrides: Record<string, Response | ResponseFn> = {}) {
  const pick = (key: string, fallback: Response): Response => {
    const v = overrides[key];
    return typeof v === "function" ? v() : (v ?? fallback);
  };
  return (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/accounts")) return pick("accounts", okRsp({ accounts: [] }));
    if (c.url.includes("/api/v1/positions")) return pick("positions", okRsp({ positions: [] }));
    if (c.url.includes("/api/v1/orders")) return pick("orders", okRsp({ orders: [] }));
    if (c.url.includes("/api/v1/cmd")) {
      const cmd = String(bodyOf(c).cmd);
      return pick(cmd, okRsp({ state: "accepted" }, cmd));
    }
    return snapshotRsp(c);
  };
}

function makeClient(
  h: (c: FetchCall) => Response | Promise<Response> = handler(),
  extra: Partial<PQClientOptions> = {},
) {
  const calls: FetchCall[] = [];
  const client = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "s/i-1",
    fetchImpl: fakeFetch(calls, h),
    ...extra,
  });
  return { client, calls };
}

async function ready(
  h: (c: FetchCall) => Response | Promise<Response> = handler(),
  extra: Partial<PQClientOptions> = {},
) {
  const made = makeClient(h, extra);
  await made.client.resync("test");
  return made;
}

const ORDER = { account: "a", inst: "au2612.SHFE", direction: "buy", price: 300, volume: 1 };

// ------------------------------------------------------------ 下单主路径

test("placeOrder 成功（REST 假件）并落原单参数", async () => {
  const { client, calls } = await ready(handler({
    place_order: okRsp({ order_ref: "r1", client_order_id: "cid-1", state: "accepted", source: "manual" }, "place_order"),
  }));
  const r = await client.placeOrder({ ...ORDER, clientOrderId: "cid-1" });
  assert.equal(r.orderRef, "r1");
  assert.equal(r.clientOrderId, "cid-1");
  assert.equal(r.state, "accepted");
  assert.equal(r.reconciled, false);
  assert.equal(r.account, "a");
  assert.equal(r.orderType, "gfd");
  const cmdCall = calls.find((c) => bodyOf(c).cmd === "place_order");
  assert.ok(cmdCall);
  assert.equal(cmdCall.url, "http://127.0.0.1:9600/api/v1/cmd");
  assert.equal(paramsOf(cmdCall).order_type, "gfd");
  assert.equal(paramsOf(cmdCall).client_order_id, "cid-1");
  client.close();
});

test("deduped 回执标记透出；市价单 price=null 映射为服务端 0", async () => {
  const { client, calls } = await ready(handler({
    place_order: okRsp({ order_ref: "r2", state: "accepted", deduped: true }, "place_order"),
  }));
  const r = await client.placeOrder({ ...ORDER, price: null, orderType: "market", clientOrderId: "cid-2" });
  assert.equal(r.deduped, true);
  assert.equal(r.price, null);
  const params = paramsOf(calls.find((c) => bodyOf(c).cmd === "place_order")!);
  assert.equal(params.price, 0);
  assert.equal(params.order_type, "market");
  client.close();
});

test("风控拒绝抛 PlaceOrderError（code/clientOrderId）", async () => {
  const { client } = await ready(handler({
    place_order: jsonRsp({ v: 1, ok: false, error: { code: "risk_rejected", message: "[gate] 超限" } }),
  }));
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, clientOrderId: "cid-3" }),
    (e: unknown) => e instanceof PlaceOrderError && e.code === "risk_rejected" && e.clientOrderId === "cid-3",
  );
  client.close();
});

test("交易会话未连接抛 PlaceOrderError(trading_session_offline)", async () => {
  const { client } = await ready(handler({
    place_order: jsonRsp({
      v: 1,
      ok: false,
      error: {
        code: "trading_session_offline",
        message: "交易会话未连接：账户 a 网关当前状态为 disconnected",
      },
    }),
  }));
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, clientOrderId: "cid-offline" }),
    (e: unknown) =>
      e instanceof PlaceOrderError &&
      e.code === "trading_session_offline" &&
      e.clientOrderId === "cid-offline",
  );
  client.close();
});

test("本地超时→按键对账确认受理（reconciled=true）", async () => {
  let n = 0;
  const h = (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/accounts") || c.url.includes("/api/v1/positions")) return okRsp({});
    if (c.url.includes("/api/v1/orders")) return okRsp({ orders: [] });
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") { n += 1; if (n === 1) throw timeoutError(); }
    if (cmd === "get_order_by_client_id") {
      return okRsp({ state: "accepted", order_ref: "recon-1", source: "manual" }, cmd);
    }
    return okRsp({}, cmd);
  };
  const { client, calls } = await ready(h);
  const r = await client.placeOrder({ ...ORDER, clientOrderId: "cid-4" });
  assert.equal(r.reconciled, true);
  assert.equal(r.orderRef, "recon-1");
  const lookup = calls.find((c) => bodyOf(c).cmd === "get_order_by_client_id");
  assert.ok(lookup);
  assert.deepEqual(paramsOf(lookup), { account: "a", client_order_id: "cid-4" });
  client.close();
});

test("对账仍未知→UnknownOutcomeError（不自动补发第二笔）", async () => {
  let n = 0;
  const h = (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/accounts") || c.url.includes("/api/v1/positions")) return okRsp({});
    if (c.url.includes("/api/v1/orders")) return okRsp({ orders: [] });
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") { n += 1; if (n === 1) throw timeoutError(); }
    if (cmd === "get_order_by_client_id") {
      return jsonRsp({ v: 1, ok: false, error: { code: "empty", message: "无记录" } });
    }
    return okRsp({}, cmd);
  };
  const { client, calls } = await ready(h);
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, clientOrderId: "cid-5" }),
    (e: unknown) => e instanceof UnknownOutcomeError && e.clientOrderId === "cid-5" && e.detail.includes("按键查询无记录"),
  );
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, 1);
  client.close();
});

test("代理 502/503/504 进对账路径（不当作下单成功）", async () => {
  for (const status of [502, 503, 504]) {
    let n = 0;
    const h = (c: FetchCall): Response => {
      if (c.url.includes("/api/v1/accounts") || c.url.includes("/api/v1/positions")) return okRsp({});
      if (c.url.includes("/api/v1/orders")) return okRsp({ orders: [] });
      const cmd = String(bodyOf(c).cmd);
      if (cmd === "place_order") {
        n += 1;
        if (n === 1) return jsonRsp({ error: { message: "bad gateway" } }, status);
      }
      if (cmd === "get_order_by_client_id") {
        return okRsp({ state: "accepted", order_ref: "proxy-1", source: "manual" }, cmd);
      }
      return okRsp({}, cmd);
    };
    const { client, calls } = await ready(h);
    const r = await client.placeOrder({ ...ORDER, clientOrderId: `cid-${status}` });
    assert.equal(r.reconciled, true);
    assert.equal(r.orderRef, "proxy-1");
    assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, 1);
    assert.equal(calls.filter((c) => bodyOf(c).cmd === "get_order_by_client_id").length, 1);
    await client.close();
  }
});

test("retryPlaceOrder 无 overrides 可还原原单（同键）", async () => {
  const { client, calls } = await ready(handler({
    place_order: () => okRsp({ order_ref: "r6", state: "accepted" }, "place_order"),
  }));
  const first: PlaceReceipt = await client.placeOrder({ ...ORDER, offset: "close", orderType: "fak", price: 301, volume: 2, clientOrderId: "cid-6" });
  const second = await client.retryPlaceOrder(first);
  const bodies = calls.filter((c) => bodyOf(c).cmd === "place_order").map(bodyOf);
  assert.equal(bodies.length, 2);
  assert.deepEqual(bodies[0].params, bodies[1].params);
  assert.notEqual(bodies[0].req_id, bodies[1].req_id);
  assert.equal(second.orderRef, "r6");
  const overridden = await client.retryPlaceOrder(first, { price: 302 });
  assert.equal(paramsOf(calls.filter((c) => bodyOf(c).cmd === "place_order")[2]).price, 302);
  assert.equal(paramsOf(calls.filter((c) => bodyOf(c).cmd === "place_order")[2]).client_order_id, "cid-6");
  assert.equal(overridden.price, 302);
  client.close();
});

test("cancelOrder 走 REST cmd 同信封", async () => {
  const { client, calls } = await ready();
  const data = await client.cancelOrder("oid-1");
  assert.equal(data.cancelled, undefined); // 假件缺省 data={}
  const call = calls.find((c) => bodyOf(c).cmd === "cancel_order")!;
  assert.deepEqual(paramsOf(call), { order_id: "oid-1" });
  assert.equal(String(bodyOf(call).v), "1");
  client.close();
});

// ------------------------------------------------------------ 鉴权 / 一致性 / 便捷面

test("401/403 → GateDeniedError（带 code/message）", async () => {
  const a = makeClient(() => jsonRsp({ error: { message: "无凭证" } }, 401));
  await assert.rejects(
    () => a.client.getAccounts(),
    (e: unknown) => e instanceof GateDeniedError && e.code === "unauthorized" && e.message === "无凭证",
  );
  const b = makeClient(() => jsonRsp({ error: { message: "只读" } }, 403));
  await assert.rejects(
    () => b.client.getAccounts(),
    (e: unknown) => e instanceof GateDeniedError && e.code === "forbidden",
  );
  a.client.close(); b.client.close();
});

test("token 非空 → REST Bearer；空 token → 不带头", async () => {
  const withToken = makeClient(snapshotRsp, { token: "sekret" });
  await withToken.client.getAccounts();
  const h = withToken.calls[0].init.headers as Headers;
  assert.equal(h.get("authorization"), "Bearer sekret");
  await withToken.client.restCmd("get_strategies", {});
  const post = withToken.calls.find((c) => bodyOf(c).cmd === "get_strategies")!;
  assert.equal((post.init.headers as Headers).get("authorization"), "Bearer sekret");
  const without = makeClient(snapshotRsp);
  await without.client.getAccounts();
  assert.equal((without.calls[0].init.headers as Headers).get("authorization"), null);
  withToken.client.close(); without.client.close();
});

test("缺省 session 自动生成且实例间不同；旧选项移除", () => {
  const a = new PQClient({ baseUrl: "http://127.0.0.1:9600" });
  const b = new PQClient({ baseUrl: "http://127.0.0.1:9600" });
  assert.match(a.session, /^pq-[0-9a-f]{8}$/);
  assert.notEqual(a.session, b.session);
  assert.equal("strategyId" in a, false);
  assert.equal("instanceId" in a, false);
  a.close(); b.close();
});

test("resync 三路任一失败 → consistent=false 且 placeOrder 本地拦截", async () => {
  const h = (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/orders")) return jsonRsp({ error: { code: "unknown", message: "挂了" } }, 500);
    return snapshotRsp(c);
  };
  const { client } = makeClient(h);
  const snapshots: Json[] = [];
  client.addResyncHandler((s) => { snapshots.push(s); });
  await client.resync("test");
  assert.equal(client.consistent, false);
  assert.equal(snapshots[0].partial, true);
  assert.deepEqual(snapshots[0].failed, ["orders"]);
  const errs = snapshots[0].errors as Json;
  assert.ok(String(errs.orders).includes("HTTP 500"));
  await assert.rejects(() => client.placeOrder(ORDER), InconsistentStateError);
  await client.close();
});

test("closePosition 无持仓抛 CommandError；有持仓市价反向平仓", async () => {
  const empty = await ready();
  await assert.rejects(
    () => empty.client.closePosition({ account: "a", inst: "au2612.SHFE" }),
    (e: unknown) => e instanceof CommandError && e.code === "empty",
  );
  empty.client.close();

  const h = handler({
    positions: () => okRsp({ positions: [{ account: "a", inst: "au2612.SHFE", direction: "buy", volume: 3 }] }),
    place_order: () => okRsp({ order_ref: "flat-1", state: "accepted" }, "place_order"),
  });
  const { client, calls } = await ready(h);
  const r = await client.closePosition({ account: "a", inst: "au2612.SHFE", volume: 2 });
  const params = paramsOf(calls.find((c) => bodyOf(c).cmd === "place_order")!);
  assert.equal(params.direction, "sell");
  assert.equal(params.offset, "close");
  assert.equal(params.order_type, "market");
  assert.equal(params.volume, 2);
  assert.equal(r.orderType, "market");
  client.close();
});

test("查询便捷面键位与服务端一致（position_details → details）", async () => {
  const h = (c: FetchCall): Response => {
    if (c.url.includes("/position_details")) return okRsp({ details: [{ inst: "au2612.SHFE" }] }, "position_details");
    if (c.url.includes("/account_instruments")) return okRsp({ instruments: [], channel: "ctp" }, "get_account_instruments");
    if (c.url.includes("/api/v1/cmd")) return okRsp({ order_id: "oid-9", strategies: [{ id: "s" }] }, "get_order");
    return snapshotRsp(c);
  };
  const { client } = makeClient(h);
  assert.equal((await client.getPositionDetails("a")).length, 1);
  assert.equal((await client.getAccountInstruments()).channel, "ctp");
  const orderRow = (await client.getOrder("oid-9")) as { order_id: string };
  assert.equal(orderRow.order_id, "oid-9");
  assert.equal((await client.getStrategies()).length, 1);
  client.close();
});

test("getOrders 可选 source 透传服务端过滤参数（缺省不带）", async () => {
  const { client, calls } = await ready();
  await client.getOrders("acct1", "submitted", "strategy:strat-b");
  const withSource = new URL(
    calls.filter((c) => c.url.includes("/api/v1/orders")).pop()!.url,
  );
  assert.equal(withSource.searchParams.get("account"), "acct1");
  assert.equal(withSource.searchParams.get("status"), "submitted");
  assert.equal(withSource.searchParams.get("source"), "strategy:strat-b");
  await client.getOrders("acct1", "submitted");
  const plain = new URL(
    calls.filter((c) => c.url.includes("/api/v1/orders")).pop()!.url,
  );
  assert.equal(plain.searchParams.get("source"), null);
  client.close();
});

test("kline 参数形：limit 缺省 100 / 位置参 / null|undefined 省略 / begin_date/end_date / 校验", async () => {
  const { client, calls } = await ready();
  const klineCalls = () => calls.filter((c) => c.url.includes("/api/v1/kline"));
  const lastKline = () => new URL(klineCalls().pop()!.url);
  await client.kline("au2612.SHFE");
  let u = lastKline();
  assert.equal(u.searchParams.get("symbol"), "au2612.SHFE");
  assert.equal(u.searchParams.get("period"), "M1");
  assert.equal(u.searchParams.get("limit"), "100");
  assert.equal(u.searchParams.has("source"), false);
  assert.equal(u.searchParams.has("begin_date"), false);
  assert.equal(u.searchParams.has("end_date"), false);
  // 位置参：第 3=limit、第 4=source、第 5/6=beginDate/endDate（wire begin_date/end_date）
  await client.kline("au2612.SHFE", "M5", 50, "official", 1000, 2000);
  u = lastKline();
  assert.equal(u.searchParams.get("period"), "M5");
  assert.equal(u.searchParams.get("limit"), "50");
  assert.equal(u.searchParams.get("source"), "official");
  assert.equal(u.searchParams.get("begin_date"), "1000");
  assert.equal(u.searchParams.get("end_date"), "2000");
  assert.equal(u.searchParams.has("count"), false);
  // limit=null / 显式 undefined → 省略 limit 键（不截断）
  await client.kline("au2612.SHFE", "M1", null);
  assert.equal(lastKline().searchParams.has("limit"), false);
  await client.kline("au2612.SHFE", "M1", undefined);
  assert.equal(lastKline().searchParams.has("limit"), false);
  // beginDate/endDate 只给一边
  await client.kline("au2612.SHFE", "M1", 100, undefined, 1234);
  u = lastKline();
  assert.equal(u.searchParams.get("begin_date"), "1234");
  assert.equal(u.searchParams.has("end_date"), false);
  // 违规先拒且不发网络（PQError）
  const before = klineCalls().length;
  for (const bad of [0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY]) {
    await assert.rejects(() => client.kline("au2612.SHFE", "M1", bad), PQError);
  }
  for (const bad of [-1, 1.5, Number.NaN]) {
    await assert.rejects(() => client.kline("au2612.SHFE", "M1", 10, undefined, bad), PQError);
    await assert.rejects(() => client.kline("au2612.SHFE", "M1", 10, undefined, 0, bad), PQError);
  }
  await assert.rejects(() => client.kline("au2612.SHFE", "M1", 10, undefined, 2000, 1000), PQError);
  await assert.rejects(() => client.kline("au2612.SHFE", "M1", 10, "bogus"), PQError);
  assert.equal(klineCalls().length, before);
  client.close();
});

test("request() 缺省 REST；transport=ws 仅四个连接命令", async () => {
  const { client, calls } = await ready();
  await client.request("get_strategies", {});
  assert.ok(calls.some((c) => bodyOf(c).cmd === "get_strategies"));
  await assert.rejects(
    () => client.request("place_order", {}, { transport: "ws" }),
    (e: unknown) => e instanceof CommandError && e.code === "malformed",
  );
  client.close();
});

// ------------------------------------------------------------ WS 事件流

function wsClient(extra: Partial<PQClientOptions> = {}, gap?: Json) {
  const wsList: FakeWS[] = [];
  const factory = (url: string, protocols?: string | string[]): WebSocket => {
    const ws = new FakeWS(url, protocols);
    ws.autoReply = (cmd: string): Json => {
      if (cmd === "hello") return { connected_ms: 1765500000000 };
      if (cmd === "subscribe") return gap ? { gap } : {};
      return {};
    };
    wsList.push(ws);
    return ws as unknown as WebSocket;
  };
  const made = makeClient(snapshotRsp, { webSocketFactory: factory, pingTimeoutMs: 0, ...extra });
  return { ...made, wsList };
}

test("connect → hello/subscribe → 子协议鉴权（无 ?token=）；unsubscribe 走 WS", async () => {
  const { client, wsList } = wsClient({ token: "t1" });
  await client.connect(["fut.tick:*"]);
  assert.equal(client.consistent, true);
  const ws = wsList[0];
  assert.equal(ws.url.includes("token="), false);
  assert.equal(ws.url, "http://127.0.0.1:9600/ws".replace("http://", "ws://"));
  assert.deepEqual(ws.protocols, ["pq.v1", "pq-token.dDE"]);
  // hello 只带 md_source（此处缺省不带），不声明身份
  const helloReq = JSON.parse(ws.sent[0]) as Json;
  assert.equal(helloReq.cmd, "hello");
  assert.deepEqual(helloReq.params, {});
  assert.equal("strategy_id" in (helloReq.params as Json), false);
  assert.equal("instance_id" in (helloReq.params as Json), false);
  assert.equal(String(ws.lastReq().cmd), "subscribe");
  assert.deepEqual(ws.lastReq().params as Json, { topics: ["fut.tick:*"], session: "s/i-1" });
  await client.unsubscribe(["fut.tick:*"]);
  assert.equal(String(ws.lastReq().cmd), "unsubscribe");
  client.close();
});

test("Node 运行时凭证不进 URL：wss 推导 URL 零 token，凭证在 pq-token.* 子协议", async () => {
  const seen: { url: string; protocols?: string | string[] }[] = [];
  const client = new PQClient({
    baseUrl: "https://node.example:9600",
    token: "trade-secret",
    session: "node/i-1",
    fetchImpl: fakeFetch([], snapshotRsp),
    pingTimeoutMs: 0,
    webSocketFactory: (url, protocols) => {
      seen.push({ url, protocols });
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd) => (cmd === "hello" ? {} : {});
      return ws as unknown as WebSocket;
    },
  });
  await client.connect(["fut.tick:*"]);
  assert.equal(seen.length, 1);
  assert.equal(seen[0].url, "wss://node.example:9600/ws");
  assert.equal(seen[0].url.includes("trade-secret"), false);
  assert.equal(seen[0].url.includes("token"), false);
  assert.deepEqual(seen[0].protocols, ["pq.v1", "pq-token.dHJhZGUtc2VjcmV0"]);
  await client.close();
});

test("浏览器模式行为不变：无 token 只报价 pq.v1，URL 不带凭证", async () => {
  const { client, wsList } = wsClient();
  await client.connect(["fut.tick:*"]);
  assert.equal(wsList[0].url, "ws://127.0.0.1:9600/ws");
  assert.equal(wsList[0].url.includes("token"), false);
  assert.deepEqual(wsList[0].protocols, ["pq.v1"]);
  client.close();
});

test("wsUrl 夹带 token 查询参数 → 构造期拒；普通查询参数保留", () => {
  const base = { baseUrl: "http://127.0.0.1:9600" };
  for (const bad of [
    "ws://127.0.0.1:9600/ws?token=sekret",
    "ws://127.0.0.1:9600/ws?access_token=sekret",
    "wss://remote.example/ws?TOKEN=sekret",
  ]) {
    assert.throws(() => new PQClient({ ...base, wsUrl: bad }), PQError, bad);
  }
  const ok = new PQClient({ ...base, wsUrl: "ws://127.0.0.1:9600/ws?channel=ctp" });
  assert.equal(ok.wsUrl, "ws://127.0.0.1:9600/ws?channel=ctp");
  ok.close();
});

test("baseUrl 查询串不进 WS URL（token 只走子协议）", () => {
  const c = new PQClient({ baseUrl: "http://127.0.0.1:9600?token=sekret", token: "t1" });
  assert.equal(c.wsUrl, "ws://127.0.0.1:9600/ws");
  c.close();
});

test("hello 仅 md_source；subscribe filter 透传与省略", async () => {
  const { client, wsList } = wsClient({ token: "t1", mdSource: "official" });
  await client.connect(["order:*"], { account: ["acct1"], asset: ["fut"], kind: ["order", "trade"] });
  const ws = wsList[0];
  const helloReq = JSON.parse(ws.sent[0]) as Json;
  assert.deepEqual(helloReq.params, { md_source: "official" });
  const subReq = JSON.parse(ws.sent[1]) as Json;
  assert.deepEqual(subReq.params, {
    topics: ["order:*"],
    session: "s/i-1",
    filter: { account: ["acct1"], asset: ["fut"], kind: ["order", "trade"] },
  });
  await client.subscribe(["fut.tick:*"], { kind: ["order"] });
  assert.deepEqual((ws.lastReq().params as Json).filter, { kind: ["order"] });
  await client.subscribe(["fut.tick:*"]);
  assert.equal("filter" in (ws.lastReq().params as Json), false);
  assert.equal(client.filter, null);
  // 非法 filter 在本地拒（空数组/未知键/词表外）且不发 subscribe
  const sentBefore = ws.sent.length;
  for (const bad of [
    { account: [] },
    { bogus: ["x"] },
    { asset: ["dog"] },
    { kind: ["depth"] },
  ]) {
    await assert.rejects(() => client.subscribe(["order:*"], bad as never));
  }
  assert.equal(ws.sent.length, sentBefore);
  client.close();
});

test("token 管理方法（admin 级）发正确命令并解析应答", async () => {
  const { client, calls } = makeClient(handler({
    token_create: okRsp({ id: "ma-cross", name: "均线", permission: "trade", created_ms: 1 }, "token_create"),
    get_tokens: okRsp({ tokens: [{ id: "ma-cross" }, { id: "default" }], count: 2 }, "get_tokens"),
    token_update: okRsp({ id: "ma-cross", name: "改名", permission: "readonly", updated_ms: 2 }, "token_update"),
    token_secret_get: okRsp({ id: "ma-cross", token: "pq_abc" }, "token_secret_get"),
    token_revoke: okRsp({ revoked: "ma-cross" }, "token_revoke"),
    token_delete: okRsp({ deleted: "ma-cross" }, "token_delete"),
  }), { token: "admin-secret" });
  const created = await client.createToken({ id: "ma-cross", name: "均线", permission: "trade" });
  assert.equal(created.id, "ma-cross");
  assert.deepEqual(paramsOf(calls.find((c) => bodyOf(c).cmd === "token_create")!), {
    id: "ma-cross", name: "均线", permission: "trade",
  });
  const rows = await client.getTokens();
  assert.equal(rows.length, 2);
  assert.deepEqual(paramsOf(calls.find((c) => bodyOf(c).cmd === "get_tokens")!), {});
  const updated = await client.updateToken({ id: "ma-cross", name: "改名", permission: "readonly" });
  assert.equal(updated.name, "改名");
  assert.deepEqual(paramsOf(calls.find((c) => bodyOf(c).cmd === "token_update")!), {
    id: "ma-cross", name: "改名", permission: "readonly",
  });
  const secret = await client.getTokenSecret("ma-cross");
  assert.equal(secret.token, "pq_abc");
  assert.deepEqual(paramsOf(calls.find((c) => bodyOf(c).cmd === "token_secret_get")!), { id: "ma-cross" });
  const revoked = await client.revokeToken("ma-cross");
  assert.equal(revoked.revoked, "ma-cross");
  assert.deepEqual(paramsOf(calls.find((c) => bodyOf(c).cmd === "token_revoke")!), { id: "ma-cross" });
  const deleted = await client.deleteToken("ma-cross");
  assert.equal(deleted.deleted, "ma-cross");
  assert.deepEqual(paramsOf(calls.find((c) => bodyOf(c).cmd === "token_delete")!), { id: "ma-cross" });
  // REST 恒带 Bearer（含 POST 命令面）
  for (const c of calls) {
    assert.equal((c.init.headers as Headers).get("authorization"), "Bearer admin-secret");
  }
  await client.close();
});

test("gap replay：补发期间禁止下单，replay 帧收满恢复", async () => {
  const { client, wsList } = wsClient({}, { advice: "replay", replayed: 1 });
  await client.connect(["fut.tick:*"]);
  assert.equal(client.consistent, false);
  await assert.rejects(() => client.placeOrder(ORDER), InconsistentStateError);
  wsList[0].emit({ v: 1, type: "event", topic: "fut.tick:au2612.SHFE", ts: 1, seq: 7, data: {}, replay: true });
  assert.equal(client.consistent, true);
  assert.equal(client.lastSeq, 7);
  client.close();
});

test("gap advice=none：无缺口且非 null，置 consistent 且不发 REST 校准", async () => {
  const { client, calls } = wsClient({}, { advice: "none" });
  const snapshots: Json[] = [];
  client.addResyncHandler((s) => { snapshots.push(s); });
  await client.connect(["fut.tick:*"]);
  assert.equal(client.consistent, true);
  assert.equal(calls.length, 0);
  assert.equal(snapshots.length, 0);
  client.close();
});

test("gap full_resync：REST 快照校准后才置 consistent", async () => {
  const { client, wsList } = wsClient({}, { advice: "full_resync" });
  const snapshots: Json[] = [];
  client.addResyncHandler((s) => { snapshots.push(s); });
  await client.connect(["order:*"]);
  assert.equal(client.consistent, true);
  assert.equal(snapshots.length, 1);
  assert.equal(snapshots[0].reason, "full_resync");
  assert.equal(snapshots[0].partial, false);
  assert.deepEqual(snapshots[0].failed, []);
  assert.ok(Array.isArray(snapshots[0].accounts));
  assert.ok(wsList.length === 1);
  await client.close();
});

test("gap 未知 advice：先置不一致，REST 快照校准后才恢复一致", async () => {
  let release!: () => void;
  const gate = new Promise<void>((r) => { release = r; });
  const calls: FetchCall[] = [];
  const fetchImpl = fakeFetch(calls, async (c) => {
    await gate;
    return snapshotRsp(c);
  });
  const client = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "s/i-1",
    fetchImpl, pingTimeoutMs: 0,
    webSocketFactory: (url: string, protocols?: string | string[]) => {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd: string): Json => {
        if (cmd === "hello") return { connected_ms: 1765500000000 };
        if (cmd === "subscribe") return { gap: { advice: "whatever-new" } };
        return {};
      };
      return ws as unknown as WebSocket;
    },
  });
  const connecting = client.connect(["fut.tick:*"]);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(client.consistent, false);
  assert.equal(calls.length, 3);
  release();
  await connecting;
  assert.equal(client.consistent, true);
  await client.close();
});

test("close() 中止在途 placeOrder、等待收敛且不进对账", async () => {
  const calls: FetchCall[] = [];
  let started!: () => void;
  const startedP = new Promise<void>((r) => { started = r; });
  let aborted = false;
  const fetchImpl = fakeFetch(calls, (c) => {
    if (c.url.includes("/api/v1/cmd")) {
      started();
      const signal = c.init.signal!;
      return new Promise<Response>((_, reject) => {
        signal.addEventListener("abort", () => {
          aborted = true;
          reject(signal.reason ?? new Error("aborted"));
        });
      });
    }
    return snapshotRsp(c);
  });
  const client = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "s/i-1",
    fetchImpl, pingTimeoutMs: 0,
  });
  await client.resync("test");
  const p = client.placeOrder({ ...ORDER, clientOrderId: "cid-close" });
  await startedP;
  await client.close();
  assert.equal(aborted, true);
  await assert.rejects(
    () => p,
    (e: unknown) => e instanceof PlaceOrderError && e.code === "unreachable",
  );
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "get_order_by_client_id").length, 0);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, 1);
});

test("close() 后 restCmd 拒绝且不发网络", async () => {
  const { client, calls } = await ready();
  await client.close();
  const before = calls.length;
  await assert.rejects(
    () => client.restCmd("cancel_order", { order_id: "oid" }),
    (e: unknown) => e instanceof CommandError && e.code === "unreachable",
  );
  assert.equal(calls.length, before);
});

test("回调异常兜底不拖垮帧泵", async () => {
  const { client, wsList } = wsClient();
  let seen = 0;
  client.addEventHandler(() => { throw new Error("boom"); });
  client.addEventHandler(() => { seen += 1; });
  await client.connect(["fut.tick:*"]);
  wsList[0].emit({ v: 1, type: "event", topic: "fut.tick:x", ts: 1, seq: 1, data: {} });
  assert.equal(seen, 1);
  client.close();
});

test("ping 超时判死（短阈值，假时钟）", async () => {
  const { client, wsList } = wsClient({ pingTimeoutMs: 25 });
  await client.connect(["fut.tick:*"]);
  assert.equal(client.consistent, true);
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(client.consistent, false);
  assert.equal(wsList[0].closed, true);
  client.close();
});

// ------------------------------------------------------------ Strategy 薄镜像

test("重连只用 subscribe.session + last_seq（+当前 filter）；hello 不带身份", async () => {
  const { client, wsList } = wsClient({ token: "t1" });
  await client.connect(["fut.tick:*"], { account: ["acct1"] });
  wsList[0].emit({ v: 1, type: "event", topic: "fut.tick:x", ts: 1, seq: 10, data: {} });
  assert.equal(client.lastSeq, 10);
  wsList[0].close(); // 触发自动重连（500ms 后）
  await new Promise((r) => setTimeout(r, 650));
  assert.ok(wsList.length >= 2, "应已重连");
  const ws2 = wsList[wsList.length - 1];
  // 重连仍走子协议鉴权：URL 零 token，凭证只在握手子协议。
  assert.equal(ws2.url.includes("token"), false);
  assert.deepEqual(ws2.protocols, ["pq.v1", "pq-token.dDE"]);
  const helloReq = JSON.parse(ws2.sent[0]) as Json;
  assert.equal(helloReq.cmd, "hello");
  assert.deepEqual(helloReq.params, {});
  const subReq = JSON.parse(ws2.sent[1]) as Json;
  assert.equal(subReq.cmd, "subscribe");
  assert.deepEqual(subReq.params, {
    topics: ["fut.tick:*"],
    session: "s/i-1",
    filter: { account: ["acct1"] },
    last_seq: 10,
  });
  client.close();
});

test("Strategy run/startInTask/stop 保证收尾", async () => {
  const calls: FetchCall[] = [];
  const fetchImpl = fakeFetch(calls, snapshotRsp);
  class Demo extends Strategy {
    session = "demo/i-1";
    started = 0;
    stopped = 0;
    onStart(): void { this.started += 1; }
    onStop(): void { this.stopped += 1; }
  }
  const s = new Demo();
  const task = s.startInTask({
    baseUrl: "http://127.0.0.1:9600",
    fetchImpl,
    webSocketFactory: (url: string, protocols?: string | string[]) => {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd: string) => (cmd === "hello" ? {} : {});
      return ws as unknown as WebSocket;
    },
    pingTimeoutMs: 0,
  });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(s.started, 1);
  assert.equal(s.consistent, true);
  await s.stop();
  await task;
  assert.equal(s.stopped, 1);
  assert.equal(s.client, null);
});

test("Strategy 事件分发：交易/账户单段 head 与市场 topic 正确路由", async () => {
  const wsList: FakeWS[] = [];
  class Demo extends Strategy {
    session = "demo/i-1";
    seen: string[] = [];
    onTick(): void { this.seen.push("tick"); }
    onOrder(): void { this.seen.push("order"); }
    onTrade(): void { this.seen.push("trade"); }
    onPosition(): void { this.seen.push("position"); }
    onAccount(): void { this.seen.push("account"); }
  }
  const s = new Demo();
  const task = s.startInTask({
    baseUrl: "http://127.0.0.1:9600",
    fetchImpl: fakeFetch([], snapshotRsp),
    webSocketFactory: (url: string, protocols?: string | string[]) => {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd: string) => (cmd === "hello" ? {} : {});
      wsList.push(ws);
      return ws as unknown as WebSocket;
    },
    pingTimeoutMs: 0,
  });
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(s.consistent, true);
  const ws = wsList[0];
  const events: [string, number][] = [
    ["order:au2612.SHFE", 1],
    ["trade:au2612.SHFE", 2],
    ["position:acct1", 3],
    ["account:acct1", 4],
    ["fut.tick:au2612.SHFE", 5],
  ];
  for (const [topic, seq] of events) {
    ws.emit({ v: 1, type: "event", topic, ts: 1, seq, data: {} });
  }
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(s.seen, ["order", "trade", "position", "account", "tick"]);
  await s.stop();
  await task;
});

test("unsubscribe() 无参：显式发送当前全部 topics 并清空本地状态", async () => {
  const { client, wsList } = wsClient({ token: "t1" });
  await client.connect(["order:*", "trade:*"]);
  await client.unsubscribe();
  const req = wsList[0].lastReq();
  assert.equal(String(req.cmd), "unsubscribe");
  assert.deepEqual(req.params, { topics: ["order:*", "trade:*"] });
  await client.close();
});
