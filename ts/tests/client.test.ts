import test from "node:test";
import assert from "node:assert/strict";

import {
  PQClient, type PQClientOptions, type PlaceReceipt,
} from "../src/client.js";
import {
  ChannelRequiredError, CommandError, GateDeniedError, InconsistentStateError,
  PlaceOrderError, PlaceOrderInconsistentError, PQError, SubscriptionLimitError,
  SyncInconsistentError, ProtocolError, UnknownOutcomeError, UnsupportedFeatureError, type Json,
} from "../src/errors.js";
import { Strategy } from "../src/strategy.js";
import type { ResyncResult } from "../src/models.js";
import {
  FakeWS, bodyOf, errRsp, fakeFetch, jsonRsp, okRsp, paramsOf, rawJsonRsp,
  snapshotRsp, syncRsp, ticketGateRsp, timeoutError, type FetchCall,
} from "../fixtures/helpers.js";

type ResponseFn = () => Response;

function handler(overrides: Record<string, Response | ResponseFn> = {}) {
  const pick = (key: string, fallback: Response | ResponseFn): Response => {
    const v = overrides[key];
    if (typeof v === "function") return v();
    return v ?? (typeof fallback === "function" ? fallback() : fallback);
  };
  return (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/funds")) return pick("funds", okRsp({ accounts: [] }));
    if (c.url.includes("/api/v1/positions")) return pick("positions", okRsp({ positions: [] }));
    if (c.url.includes("/api/v1/orders")) return pick("orders", okRsp({ orders: [] }));
    if (c.url.includes("/api/v1/cmd")) {
      const cmd = String(bodyOf(c).cmd);
      if (cmd === "place_order") {
        const p = paramsOf(c);
        return pick(cmd, () => okRsp({
          accepted: true,
          order_ref: `ref-${String(p.client_order_id ?? "1")}`,
          client_order_id: p.client_order_id ?? null,
          state: "accepted",
          source: "strategy:test",
        }, cmd));
      }
      return pick(cmd, okRsp({}, cmd));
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
  const made = makeClient((c) => syncRsp(c) ?? h(c), extra);
  await made.client.resync("acct1", "test");
  return made;
}

const ORDER = { account: "a", inst: "au2612.SHFE", direction: "buy", offset: "open", price: 300, volume: 1 };

function fullOrder(over: Json = {}): Json {
  return {
    order_id: "oid-1", order_ref: "ref-1", account: "acct1", inst: "au2612.SHFE",
    direction: "buy", offset: "open", order_type: "gfd", price: 300, volume: 1,
    traded_volume: 0, avg_trade_price: null, status: "reported", source: "manual",
    channel: "ctp", ts: 1, updated_ts: 1, ...over,
  };
}

function fullPosDetail(over: Json = {}): Json {
  return {
    account: "acct1", inst: "au2612.SHFE", direction: "buy", hedge: null, trade_id: "t1",
    volume: 1, open_price: 300, open_date: "20261228", trade_type: "0",
    position_profit_by_date: 0, position_profit_by_trade: 0, close_profit_by_date: 0,
    close_profit_by_trade: 0, margin: 10, exchange_margin: 10, last_settlement_price: 300,
    settlement_price: 300, trading_day: "20261228", comb_inst: "", ...over,
  };
}

function fullAcctInst(over: Json = {}): Json {
  return {
    symbol: "au2612.SHFE", name: "沪金2612", exchange: "SHFE", product_class: "futures",
    product_id: "au", expire_date: "202612", margin: { long_by_money: 0.1, short_by_money: 0.1 },
    commission: { open_by_money: null, open_by_volume: null, close_by_money: null, close_by_volume: null, close_today_by_money: null, close_today_by_volume: null, strike_by_money: null, strike_by_volume: null, source: null },
    ...over,
  };
}

function fullDiscCh(over: Json = {}): Json {
  return {
    id: "stock-local1:default", type: "stock-local1", label: "default", display_name: "default",
    status: "ready", connected: true, requires_login: false, ops: ["get_bars"], ops_count: 1,
    caps_count: 1, latency_ms: null, last_data_ts: null, ...over,
  };
}

// ------------------------------------------------------------ 下单主路径

test("placeOrder 单一入口：offset 显式必填、无糖衣/手传票", async () => {
  const { client, calls } = await ready();
  const before = calls.length;
  for (const removed of ["futuresOrder", "stockOrder", "closePosition", "flattenAll"]) {
    assert.equal(removed in client, false, `仍暴露 ${removed}`);
  }
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, offset: undefined as unknown as string | null }),
    (e: unknown) => e instanceof PQError && e.message.includes("offset"),
  );
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, offset: "  " }),
    (e: unknown) => e instanceof PQError && e.message.includes("offset"),
  );
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, direction: " " }),
    (e: unknown) => e instanceof PQError && e.message.includes("direction"),
  );
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, syncTicket: "signed" } as unknown as typeof ORDER),
    (e: unknown) => e instanceof PQError && e.message.includes("syncTicket"),
  );
  assert.equal(calls.length, before);
  await client.close();
});

test("placeOrder 价格语义：仅显式 market 空价补 0；非市价缺价/空价签票前拒；限价零价合法", async () => {
  const { client, calls } = await ready();
  const before = calls.length;
  for (const bad of [
    { ...ORDER, orderType: undefined, price: null },
    { ...ORDER, orderType: "gfd", price: null },
    { ...ORDER, orderType: "gfd", price: undefined },
    { ...ORDER, orderType: "fak", price: null },
  ]) {
    await assert.rejects(
      () => client.placeOrder(bad as never),
      (e: unknown) => e instanceof PQError && e.message.includes("price"),
    );
  }
  assert.equal(calls.length, before); // 非法在签票前拒绝，零请求
  await client.placeOrder({ ...ORDER, offset: "open", orderType: "gfd", price: 0, clientOrderId: "zero-lim" });
  const zero = paramsOf(calls.filter((c) => bodyOf(c).cmd === "place_order").at(-1)!);
  assert.equal(zero.order_type, "gfd");
  assert.equal(zero.price, 0);
  const market = await client.placeOrder({
    ...ORDER, offset: "open", orderType: "market", price: null, clientOrderId: "mkt-1",
  });
  const mktWire = paramsOf(calls.filter((c) => bodyOf(c).cmd === "place_order").at(-1)!);
  assert.equal(mktWire.order_type, "market");
  assert.equal(mktWire.price, 0);
  await client.retryPlaceOrder(market.context);
  const mktRetry = paramsOf(calls.filter((c) => bodyOf(c).cmd === "place_order").at(-1)!);
  assert.equal(mktRetry.order_type, "market");
  assert.equal(mktRetry.price, 0);
  await client.retryPlaceOrder((await client.placeOrder({
    ...ORDER, offset: "open", orderType: "gfd", price: 0, clientOrderId: "zero-lim-2",
  })).context);
  const zeroRetry = paramsOf(calls.filter((c) => bodyOf(c).cmd === "place_order").at(-1)!);
  assert.equal(zeroRetry.order_type, "gfd");
  assert.equal(zeroRetry.price, 0);
  client.close();
});

test("clientOrderId 空白/超长显式值在首次签票前拒（零请求）；U+0085/UTF-8 字节边界；省略自动生成", async () => {
  const { client, calls } = await ready();
  for (const bad of [
    "", "   ", " lead", "trail ", "a b", "a\tb", "\u0085", "x".repeat(129),
    "中".repeat(43), 123,
  ]) {
    const before = calls.length;
    await assert.rejects(
      () => client.placeOrder({ ...ORDER, clientOrderId: bad as never }),
      (e: unknown) => e instanceof PQError,
    );
    assert.equal(calls.length, before);
  }
  const auto = await client.placeOrder({ ...ORDER });
  assert.ok(auto.clientOrderId);
  const ok = await client.placeOrder({ ...ORDER, clientOrderId: "k".repeat(128) });
  assert.equal(ok.clientOrderId, "k".repeat(128));
  const okZh = await client.placeOrder({ ...ORDER, clientOrderId: "中".repeat(42) + "ab" });
  assert.equal(okZh.clientOrderId, "中".repeat(42) + "ab");
  const retried = await client.retryPlaceOrder(ok.context);
  assert.equal(retried.clientOrderId, "k".repeat(128));
  client.close();
});

test("自动键对空白/超长/多字节 session 清洗截断哈希，通过同校验且可重试", async () => {
  const enc = new TextEncoder();
  for (const session of ["desk one", "x".repeat(110), "中".repeat(43), "a\u0085b"]) {
    const made = await ready(handler(), { session });
    const r = await made.client.placeOrder({ ...ORDER });
    const cid = String(r.clientOrderId ?? "");
    assert.ok(enc.encode(cid).length >= 1 && enc.encode(cid).length <= 128);
    assert.equal(/[\s\u0085]/.test(cid), false);
    assert.equal(cid.split("/").at(-1), "0001");
    const retried = await made.client.retryPlaceOrder(r.context);
    assert.equal(retried.clientOrderId, cid);
    made.client.close();
  }
});

test("自动键序号 9999→10000 仍 ≤128 字节且首单/同键重试通过", async () => {
  const enc = new TextEncoder();
  const made = await ready(handler(), { session: "x".repeat(110) });
  const gen = (made.client as unknown as { _cid: () => string })._cid;
  for (let i = 0; i < 9998; i += 1) gen();
  const first = await made.client.placeOrder({ ...ORDER });
  const second = await made.client.placeOrder({ ...ORDER });
  assert.ok(String(first.clientOrderId).endsWith("/9999"));
  assert.ok(String(second.clientOrderId).endsWith("/10000"));
  for (let i = 0; i < 89999; i += 1) gen();
  const larger = await made.client.placeOrder({ ...ORDER });
  assert.ok(String(larger.clientOrderId).endsWith("/100000"));
  for (const cid of [first.clientOrderId, second.clientOrderId, larger.clientOrderId]) {
    const bytes = enc.encode(String(cid)).length;
    assert.ok(bytes >= 1 && bytes <= 128);
  }
  for (const r of [first, second, larger]) {
    const retried = await made.client.retryPlaceOrder(r.context);
    assert.equal(retried.clientOrderId, r.clientOrderId);
  }
  made.client.close();
});

test("placeOrder offset=null 省略 wire 键（股票口径）、显式透传、复用签票流程", async () => {
  const { client, calls } = await ready();
  const r = await client.placeOrder({
    account: "set1", inst: "600519.SH", direction: "buy", offset: null, price: 1500, volume: 100,
  });
  const first = paramsOf(calls.find((c) => bodyOf(c).cmd === "place_order")!);
  assert.equal("offset" in first, false);
  assert.equal(first.volume, 100);
  assert.equal(first.order_type, "gfd");
  assert.match(String(first.sync_ticket), /^signed-/);
  assert.equal(r.offset, null);
  assert.equal("syncTicket" in first, false);
  await client.placeOrder({
    account: "set1", inst: "600519.SH", direction: "sell", offset: "close", price: 1510, volume: 100,
  });
  const orders = calls.filter((c) => bodyOf(c).cmd === "place_order");
  assert.equal(orders.length, 2);
  assert.equal(paramsOf(orders[1]).offset, "close");
  assert.match(String(paramsOf(orders[1]).sync_ticket), /^signed-/);
  assert.notEqual(paramsOf(orders[1]).sync_ticket, paramsOf(orders[0]).sync_ticket);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "sync_init").length, 2);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "sync_confirm").length, 2);
  await client.placeOrder({ ...ORDER });
  const lp = paramsOf(calls.filter((c) => bodyOf(c).cmd === "place_order")[2]!);
  assert.equal(lp.offset, "open");
  assert.equal(lp.order_type, "gfd");
  client.close();
});

test("placeOrder 成功（REST 假件）并落原单参数", async () => {
  const { client, calls } = await ready(handler({
    place_order: okRsp({
      accepted: true, order_ref: "r1", client_order_id: "cid-1",
      state: "accepted", source: "manual",
    }, "place_order"),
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
    place_order: okRsp({
      accepted: true, order_ref: "r2", client_order_id: "cid-2",
      state: "accepted", source: "strategy:test", deduped: true,
    }, "place_order"),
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
    if (c.url.includes("/api/v1/funds")) return okRsp({ accounts: [] });
    if (c.url.includes("/api/v1/positions")) return okRsp({ positions: [] });
    if (c.url.includes("/api/v1/orders")) return okRsp({ orders: [] });
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") { n += 1; if (n === 1) throw timeoutError(); }
    if (cmd === "get_order_by_client_id") {
      const p = paramsOf(c);
      return okRsp({
        account: p.account, client_order_id: p.client_order_id,
        state: "accepted", order_ref: "recon-1", source: "manual",
      }, cmd);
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
    if (c.url.includes("/api/v1/funds")) return okRsp({ accounts: [] });
    if (c.url.includes("/api/v1/positions")) return okRsp({ positions: [] });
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
      if (c.url.includes("/api/v1/funds")) return okRsp({ accounts: [] });
    if (c.url.includes("/api/v1/positions")) return okRsp({ positions: [] });
      if (c.url.includes("/api/v1/orders")) return okRsp({ orders: [] });
      const cmd = String(bodyOf(c).cmd);
      if (cmd === "place_order") {
        n += 1;
        if (n === 1) return jsonRsp({ error: { message: "bad gateway" } }, status);
      }
      if (cmd === "get_order_by_client_id") {
        const p = paramsOf(c);
        return okRsp({
          account: p.account, client_order_id: p.client_order_id,
          state: "accepted", order_ref: "proxy-1", source: "manual",
        }, cmd);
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

test("retryPlaceOrder 仅还原原单上下文（同键同参）；拒绝覆盖参数与仅键", async () => {
  const { client, calls } = await ready();
  const first: PlaceReceipt = await client.placeOrder({
    ...ORDER, offset: "close", orderType: "fak", price: 301, volume: 2, clientOrderId: "cid-6",
  });
  assert.deepEqual(first.context, {
    account: "a", clientOrderId: "cid-6", inst: "au2612.SHFE", direction: "buy",
    offset: "close", orderType: "fak", price: 301, volume: 2,
  });
  const beforeConfirms = calls.filter((c) => bodyOf(c).cmd === "sync_confirm").length;
  const second = await client.retryPlaceOrder(first.context);
  const bodies = calls.filter((c) => bodyOf(c).cmd === "place_order").map(bodyOf);
  assert.equal(bodies.length, 2);
  const strip = (p: Json) => {
    const out = { ...p };
    delete out.sync_ticket;
    return out;
  };
  assert.deepEqual(strip(bodies[0].params as Json), strip(bodies[1].params as Json));
  assert.notEqual((bodies[0].params as Json).sync_ticket, (bodies[1].params as Json).sync_ticket);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "sync_confirm").length, beforeConfirms + 1);
  assert.notEqual(bodies[0].req_id, bodies[1].req_id);
  assert.equal(second.orderRef, "ref-cid-6");
  assert.equal(second.context, first.context);
  // 回执字段可改但不影响已捕获上下文；上下文冻结不可改键
  (first as { clientOrderId: string | null }).clientOrderId = "mutated";
  assert.equal(first.context.clientOrderId, "cid-6");
  assert.throws(() => {
    (first.context as { clientOrderId: string }).clientOrderId = "changed";
  });
  assert.equal(first.context.clientOrderId, "cid-6");
  const n = calls.length;
  await assert.rejects(
    () => (client.retryPlaceOrder as unknown as (c: unknown, o: unknown) => Promise<PlaceReceipt>)(
      first.context, { price: 302 },
    ),
    (e: unknown) => e instanceof PQError && e.message.includes("覆盖参数"),
  );
  await assert.rejects(
    () => client.retryPlaceOrder("cid-6" as never),
    (e: unknown) => e instanceof PQError,
  );
  await assert.rejects(
    () => client.retryPlaceOrder(first as never),
    (e: unknown) => e instanceof PQError,
  );
  // 新造/复制/改键/换账户/改价上下文均被拒且零请求
  const copy = { ...first.context };
  const changedKey = Object.freeze({ ...first.context, clientOrderId: "other-key" });
  const changedAccount = Object.freeze({ ...first.context, account: "acct2" });
  const changedPrice = Object.freeze({ ...first.context, price: 1 });
  for (const bad of [copy, changedKey, changedAccount, changedPrice]) {
    await assert.rejects(() => client.retryPlaceOrder(bad), (e: unknown) => e instanceof PQError);
  }
  assert.equal(calls.length, n);
  client.close();
});

test("TS 八键校验：自有键/原型污染/改键副本被拒且零请求", async () => {
  const { client, calls } = await ready();
  const r = await client.placeOrder({ ...ORDER, clientOrderId: "ctx-orig" });
  const n = calls.length;
  const proto = { volume: 1 };
  const crafted = Object.assign(Object.create(proto), {
    account: "a", clientOrderId: "ctx-orig", inst: "au2612.SHFE", direction: "buy",
    offset: "open", orderType: "gfd", price: 300, unexpected: true,
  });
  await assert.rejects(() => client.retryPlaceOrder(crafted), (e: unknown) => e instanceof PQError);
  const changedKey = Object.freeze({ ...r.context, clientOrderId: "ctx-other" });
  const changedAcct = Object.freeze({ ...r.context, account: "b" });
  const changedPrice = Object.freeze({ ...r.context, price: 1 });
  for (const bad of [changedKey, changedAcct, changedPrice]) {
    await assert.rejects(() => client.retryPlaceOrder(bad), (e: unknown) => e instanceof PQError);
  }
  assert.equal(calls.length, n);
  client.close();
});

function stripTicket(p: Json): Json {
  const out: Json = { ...p };
  delete out.sync_ticket;
  return out;
}

test("丢应答→首次对账不可用→UnknownOutcome 原上下文→同键重试强制重签去重不重单", async () => {
  let placeCount = 0;
  let orderSeq = 0;
  let firstQueryFails = true;
  let signConfirmFails = false;
  const idem = new Map<string, { params: Json; ref: string }>();
  const h = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    const sync = syncRsp(c);
    if (sync) return sync;
    if (c.url.includes("/api/v1/cmd") && cmd === "place_order") {
      placeCount += 1;
      const p = paramsOf(c);
      const key = `${String(p.account)}/${String(p.client_order_id)}`;
      const existing = idem.get(key);
      const orderParams = stripTicket(p);
      if (existing) {
        if (JSON.stringify(stripTicket(existing.params)) !== JSON.stringify(orderParams)) {
          return errRsp("malformed", "client_order_id 撞键", cmd);
        }
        return okRsp({
          accepted: true, order_ref: existing.ref, client_order_id: p.client_order_id,
          state: "accepted", source: "strategy:test", deduped: true,
        }, cmd);
      }
      orderSeq += 1;
      const ref = `ord-${orderSeq}`;
      idem.set(key, { params: p, ref });
      if (placeCount === 1) {
        return jsonRsp({
          v: 1, ok: false, cmd,
          error: { code: "timeout", message: "受理后回执丢失" },
        });
      }
      return okRsp({
        accepted: true, order_ref: ref, client_order_id: p.client_order_id,
        state: "accepted", source: "strategy:test",
      }, cmd);
    }
    if (c.url.includes("/api/v1/cmd") && cmd === "get_order_by_client_id") {
      if (firstQueryFails) {
        firstQueryFails = false;
        return jsonRsp({ v: 1, ok: false, error: { code: "timeout", message: "首次查询不可用" } });
      }
      const p = paramsOf(c);
      const row = idem.get(`${String(p.account)}/${String(p.client_order_id)}`);
      if (!row) return jsonRsp({ v: 1, ok: false, error: { code: "empty", message: "无记录" } });
      return okRsp({
        account: p.account, client_order_id: p.client_order_id,
        order_ref: row.ref, state: "accepted", source: "strategy:test",
      }, cmd);
    }
    return handler()(c);
  };
  const { client, calls } = makeClient((c) => {
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "sync_confirm" && signConfirmFails) {
      return jsonRsp({ error: { message: "bad gateway" } }, 504);
    }
    return syncRsp(c) ?? h(c);
  });
  await client.resync("acct1", "test");
  let ctx = null as unknown as PlaceReceipt["context"];
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, clientOrderId: "cid-lost" }),
    (e: unknown) => {
      if (!(e instanceof UnknownOutcomeError) || !e.context) return false;
      ctx = e.context;
      return e.clientOrderId === "cid-lost" && e.context.clientOrderId === "cid-lost" &&
        e.queryCmd === "get_order_by_client_id";
    },
  );
  assert.ok(ctx);
  assert.equal(orderSeq, 1);
  assert.equal(placeCount, 1);
  const row = await client.getOrderByClientId(ctx.account, ctx.clientOrderId);
  assert.equal(row.state, "accepted");
  assert.equal(row.account, "a");
  assert.equal(row.client_order_id, "cid-lost");
  const confirmsBefore = calls.filter((c) => bodyOf(c).cmd === "sync_confirm").length;
  const retried = await client.retryPlaceOrder(ctx);
  assert.equal(retried.context, ctx);
  assert.equal(retried.deduped, true);
  assert.equal(retried.clientOrderId, "cid-lost");
  assert.equal(retried.orderRef, "ord-1");
  assert.equal(orderSeq, 1);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "sync_confirm").length, confirmsBefore + 1);
  const places = calls.filter((c) => bodyOf(c).cmd === "place_order").map((c) => paramsOf(c));
  assert.equal(places.length, 2);
  assert.notEqual(places[0].sync_ticket, places[1].sync_ticket);
  assert.deepEqual(stripTicket(places[0]), stripTicket(places[1]));
  assert.deepEqual(
    Object.keys(stripTicket(places[0])).sort(),
    ["account", "client_order_id", "direction", "inst", "offset", "order_type", "price", "volume"],
  );
  const placeBefore = calls.filter((c) => bodyOf(c).cmd === "place_order").length;
  const queryBefore = calls.filter((c) => bodyOf(c).cmd === "get_order_by_client_id").length;
  signConfirmFails = true;
  await assert.rejects(() => client.retryPlaceOrder(ctx));
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, placeBefore);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "get_order_by_client_id").length, queryBefore);
  signConfirmFails = false;
  const bad = await ready(handler({
    place_order: jsonRsp({ v: 1, ok: false, error: { code: "risk_rejected", message: "[gate] 拒" } }),
  }));
  const b = bad.calls.length;
  await assert.rejects(() => bad.client.placeOrder({ ...ORDER, clientOrderId: "cid-rej" }), PlaceOrderError);
  assert.equal(bad.calls.filter((c) => bodyOf(c).cmd === "place_order").length, 1);
  assert.ok(bad.calls.length > b);
  client.close();
  bad.client.close();
});

test("placeOrder 应答校验：缺字段/异键不复用；对账身份错配不 reconciled；known state 分类", async () => {
  const emptyClient = await ready(handler({ place_order: () => okRsp({}, "place_order") }));
  await assert.rejects(
    () => emptyClient.client.placeOrder({ ...ORDER, clientOrderId: "empty-k" }),
    (e: unknown) => e instanceof UnknownOutcomeError && e.context?.clientOrderId === "empty-k",
  );
  emptyClient.client.close();
  const h = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") {
      return okRsp({
        accepted: true, order_ref: "r-wrong", state: "accepted",
        source: "strategy:test", client_order_id: "other-key",
      }, cmd);
    }
    if (cmd === "get_order_by_client_id") {
      const p = paramsOf(c);
      return okRsp({
        account: p.account, client_order_id: p.client_order_id,
        order_ref: "r-good", state: "accepted", source: "strategy:test",
      }, cmd);
    }
    return syncRsp(c) ?? handler()(c);
  };
  const { client: c2 } = await ready(h);
  const rec = await c2.placeOrder({ ...ORDER, clientOrderId: "echo-k" });
  assert.equal(rec.reconciled, true);
  assert.equal(rec.orderRef, "r-good");
  assert.equal(rec.clientOrderId, "echo-k");
  assert.equal(rec.context.clientOrderId, "echo-k");
  const h2 = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") {
      return jsonRsp({ v: 1, ok: false, error: { code: "timeout", message: "超时" } });
    }
    if (cmd === "get_order_by_client_id") {
      return okRsp({
        account: "acct2", client_order_id: "other-key",
        order_ref: "r-other", state: "submitted", source: "strategy:test",
      }, cmd);
    }
    return syncRsp(c) ?? handler()(c);
  };
  const { client: c3 } = await ready(h2);
  await assert.rejects(
    () => c3.placeOrder({ ...ORDER, clientOrderId: "id-k" }),
    (e: unknown) => e instanceof UnknownOutcomeError && e.context?.clientOrderId === "id-k",
  );
  let mode = "query-rej";
  const h3 = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    const p = paramsOf(c);
    if (cmd === "place_order") {
      if (mode === "query-rej") {
        return jsonRsp({ v: 1, ok: false, error: { code: "timeout", message: "超时" } });
      }
      if (mode === "replay-rej") {
        return okRsp({
          accepted: true, order_ref: "r-rej", client_order_id: p.client_order_id,
          state: "rejected", source: "strategy:test", deduped: true,
        }, cmd);
      }
      return okRsp({
        accepted: true, order_ref: "r-unk", client_order_id: p.client_order_id,
        state: "unknown", source: "strategy:test", deduped: true,
      }, cmd);
    }
    if (cmd === "get_order_by_client_id") {
      return okRsp({
        account: p.account, client_order_id: p.client_order_id,
        order_ref: "r-rej", state: "rejected", source: "strategy:test",
      }, cmd);
    }
    return syncRsp(c) ?? handler()(c);
  };
  const { client: c4 } = await ready(h3);
  await assert.rejects(
    () => c4.placeOrder({ ...ORDER, clientOrderId: "rej-query-k" }),
    (e: unknown) => e instanceof PlaceOrderError && e.code === "rejected",
  );
  mode = "replay-rej";
  await assert.rejects(
    () => c4.placeOrder({ ...ORDER, clientOrderId: "replay-rej-k" }),
    (e: unknown) => e instanceof PlaceOrderError && e.code === "rejected",
  );
  mode = "replay-unk";
  await assert.rejects(
    () => c4.placeOrder({ ...ORDER, clientOrderId: "replay-unk-k" }),
    (e: unknown) =>
      e instanceof UnknownOutcomeError && e.clientOrderId === "replay-unk-k" &&
      e.context?.clientOrderId === "replay-unk-k" && e.context?.account === "a",
  );
  c2.close(); c3.close(); c4.close();
});

test("发单后 HTTP200 读体超时/截断 JSON → 按键对账，不判 malformed；业务 malformed 保留", async () => {
  let placeCalls = 0;
  const hTimeout = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") {
      placeCalls += 1;
      return {
        status: 200, ok: true,
        json: () => Promise.reject(timeoutError()),
      } as unknown as Response;
    }
    if (cmd === "get_order_by_client_id") {
      const p = paramsOf(c);
      return okRsp({
        account: p.account, client_order_id: p.client_order_id,
        order_ref: "r-body", state: "accepted", source: "strategy:test",
      }, cmd);
    }
    return syncRsp(c) ?? handler()(c);
  };
  const t1 = await ready(hTimeout);
  const r1 = await t1.client.placeOrder({ ...ORDER, clientOrderId: "body-timeout-k" });
  assert.equal(placeCalls, 1);
  assert.equal(r1.reconciled, true);
  assert.equal(r1.clientOrderId, "body-timeout-k");
  let queries = 0;
  const hTrunc = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") {
      return {
        status: 200, ok: true,
        json: () => Promise.reject(new SyntaxError("Unexpected end of JSON input")),
      } as unknown as Response;
    }
    if (cmd === "get_order_by_client_id") {
      queries += 1;
      return jsonRsp({ v: 1, ok: false, error: { code: "empty", message: "无记录" } });
    }
    return syncRsp(c) ?? handler()(c);
  };
  const t2 = await ready(hTrunc);
  await assert.rejects(
    () => t2.client.placeOrder({ ...ORDER, clientOrderId: "trunc-k" }),
    (e: unknown) => e instanceof UnknownOutcomeError && e.context?.clientOrderId === "trunc-k",
  );
  assert.equal(queries, 1);
  let q3 = 0;
  const hMal = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "place_order") return errRsp("malformed", "参数非法", cmd);
    if (cmd === "get_order_by_client_id") { q3 += 1; return okRsp({}, cmd); }
    return syncRsp(c) ?? handler()(c);
  };
  const t3 = await ready(hMal);
  await assert.rejects(
    () => t3.client.placeOrder({ ...ORDER, clientOrderId: "bad-k" }),
    (e: unknown) => e instanceof PlaceOrderError && e.code === "malformed",
  );
  assert.equal(q3, 0);
  t1.client.close(); t2.client.close(); t3.client.close();
});

test("信封身份/互斥/错误对象校验：无效发单转对账、查询无效 UnknownOutcome、非订单 malformed", async () => {
  const placeData = (cid: unknown) => ({
    accepted: true, order_ref: `r-${String(cid)}`, client_order_id: cid,
    state: "accepted", source: "strategy:test",
  });
  const makeCase = async (
    makePlaceRsp: (c: FetchCall) => Response,
    queryRsp?: (c: FetchCall) => Response,
  ) => {
    let queries = 0;
    const h = (c: FetchCall): Response => {
      const cmd = String(bodyOf(c).cmd);
      const p = paramsOf(c);
      if (cmd === "place_order") return makePlaceRsp(c);
      if (cmd === "get_order_by_client_id") {
        queries += 1;
        if (queryRsp) return queryRsp(c);
        return okRsp({
          account: p.account, client_order_id: p.client_order_id,
          order_ref: `q-${String(p.client_order_id)}`, state: "accepted", source: "strategy:test",
        }, cmd);
      }
      return syncRsp(c) ?? handler()(c);
    };
    const made = await ready(h);
    return { ...made, queries: () => queries };
  };
  const badPlaces: Array<[string, (reqId: string, data: Json) => Response]> = [
    ["v=9", (reqId, data) => jsonRsp({ v: 9, type: "rsp", req_id: reqId, cmd: "place_order", ok: true, data })],
    ["异 req_id", (_reqId, data) => jsonRsp({ v: 1, type: "rsp", req_id: "other-req", cmd: "place_order", ok: true, data })],
    ["异 cmd", (reqId, data) => jsonRsp({ v: 1, type: "rsp", req_id: reqId, cmd: "other-cmd", ok: true, data })],
    ["缺 type", (reqId, data) => rawJsonRsp({ v: 1, req_id: reqId, cmd: "place_order", ok: true, data })],
    ["缺 v", (reqId, data) => rawJsonRsp({ type: "rsp", req_id: reqId, cmd: "place_order", ok: true, data })],
    ["只剩 ok+data", (_reqId, data) => rawJsonRsp({ ok: true, data })],
    ["ok 非布尔", (reqId, data) => rawJsonRsp({ v: 1, type: "rsp", req_id: reqId, cmd: "place_order", ok: "true", data })],
    ["成功带 error:null", (reqId, data) => jsonRsp({
      v: 1, type: "rsp", req_id: reqId, cmd: "place_order", ok: true, data, error: null,
    })],
  ];
  for (const [label, build] of badPlaces) {
    let n = 0;
    const c = await makeCase((call) => {
      n += 1;
      const reqId = String(bodyOf(call).req_id);
      return build(reqId, placeData(paramsOf(call).client_order_id));
    });
    const rec = await c.client.placeOrder({ ...ORDER, clientOrderId: `env-${n}` });
    assert.equal(rec.reconciled, true, label);
    assert.equal(c.queries(), 1, label);
    c.client.close();
  }
  // 异 req_id / 缺 error.message 的 malformed：首单已登记则转对账，不得误判确定拒绝
  for (const badErr of [
    (reqId: string) => jsonRsp({
      v: 1, type: "rsp", req_id: "other-req", cmd: "place_order", ok: false,
      error: { code: "malformed", message: "参数非法" },
    }),
    (reqId: string) => jsonRsp({
      v: 1, type: "rsp", req_id: reqId, cmd: "place_order", ok: false,
      error: { code: "malformed" },
    }),
    (reqId: string) => jsonRsp({
      v: 1, type: "rsp", req_id: reqId, cmd: "place_order", ok: false,
      error: { code: "malformed", message: "参数非法" }, data: null,
    }),
    // envelope.rsp.json data 仅 type:object（null 不符）且失败互斥：risk_rejected + data:null 亦转对账
    (reqId: string) => jsonRsp({
      v: 1, type: "rsp", req_id: reqId, cmd: "place_order", ok: false,
      error: { code: "risk_rejected", message: "风控拒" }, data: null,
    }),
  ]) {
    const c = await makeCase((call) => badErr(String(bodyOf(call).req_id)));
    const rec = await c.client.placeOrder({ ...ORDER, clientOrderId: "env-bad-mal" });
    assert.equal(rec.reconciled, true);
    assert.equal(c.queries(), 1);
    c.client.close();
  }
  // 查询证据信封异 req_id → 带原上下文 UnknownOutcome
  {
    const c = await makeCase(
      (call) => errRsp("timeout", "受理后回执丢失", "place_order"),
      (call) => jsonRsp({
        v: 1, type: "rsp", req_id: "other-query", cmd: String(bodyOf(call).cmd), ok: true,
        data: {
          account: paramsOf(call).account, client_order_id: paramsOf(call).client_order_id,
          order_ref: "r-q", state: "accepted", source: "strategy:test",
        },
      }),
    );
    await assert.rejects(
      () => c.client.placeOrder({ ...ORDER, clientOrderId: "env-bad-query" }),
      (e: unknown) => e instanceof UnknownOutcomeError && e.context?.clientOrderId === "env-bad-query",
    );
    assert.equal(c.queries(), 1);
    c.client.close();
  }
  // 对账行 state 为数组 → 不转字符串，协议错误 → UnknownOutcome
  {
    const c = await makeCase(
      () => errRsp("timeout", "受理后回执丢失", "place_order"),
      (call) => okRsp({
        account: paramsOf(call).account, client_order_id: paramsOf(call).client_order_id,
        order_ref: "r-arr", state: ["accepted"], source: "strategy:test",
      }, String(bodyOf(call).cmd)),
    );
    await assert.rejects(
      () => c.client.placeOrder({ ...ORDER, clientOrderId: "env-arr" }),
      (e: unknown) => e instanceof UnknownOutcomeError && e.context?.clientOrderId === "env-arr",
    );
    c.client.close();
  }
  // 完整匹配的业务拒绝保留原语义（不查键）
  {
    const c = await makeCase(() => errRsp("risk_rejected", "[gate] 拒", "place_order"));
    await assert.rejects(
      () => c.client.placeOrder({ ...ORDER, clientOrderId: "env-rej" }),
      (e: unknown) => e instanceof PlaceOrderError && e.code === "risk_rejected",
    );
    assert.equal(c.queries(), 0);
    c.client.close();
  }
  // 非订单调用 HTTP200 非 JSON / 坏信封恢复 malformed（订单未知处理限定发单路径）
  {
    let mode = "non-json";
    const made = await ready((call) => {
      const cmd = String(bodyOf(call).cmd);
      if (cmd === "get_tokens") {
        if (mode === "non-json") {
          return {
            status: 200, ok: true,
            json: () => Promise.reject(new SyntaxError("bad json")),
          } as unknown as Response;
        }
        return rawJsonRsp({ v: 9, type: "rsp", req_id: String(bodyOf(call).req_id), cmd, ok: true, data: {} });
      }
      if (cmd === "get_strategies") {
        return jsonRsp({
          v: 1, type: "rsp", req_id: String(bodyOf(call).req_id), cmd,
          ok: false, error: { code: "forbidden", message: "x" }, data: null,
        });
      }
      return syncRsp(call) ?? handler()(call);
    });
    await assert.rejects(
      () => (made.client as any)._restCmd("get_tokens", {}),
      (e: unknown) => e instanceof CommandError && !(e instanceof PlaceOrderError) &&
        e.code === "malformed" && e.cmd === "get_tokens",
    );
    mode = "bad-envelope";
    await assert.rejects(
      () => (made.client as any)._restCmd("get_tokens", {}),
      (e: unknown) => e instanceof CommandError && e.code === "malformed",
    );
    await assert.rejects(
      () => (made.client as any)._restCmd("get_strategies", {}),
      (e: unknown) => e instanceof CommandError && e.code === "malformed",
    );
    made.client.close();
  }
});

test("cancelOrder 走 REST cmd 同信封", async () => {
  const { client, calls } = await ready();
  const data = await client.cancelOrder("acct1", "oid-1");
  assert.equal(data.cancelled, undefined); // 假件缺省 data={}
  const call = calls.find((c) => bodyOf(c).cmd === "cancel_order")!;
  assert.deepEqual(paramsOf(call), { account: "acct1", order_id: "oid-1" });
  assert.equal(String(bodyOf(call).v), "1");
  client.close();
});

// ------------------------------------------------------------ 鉴权 / 一致性 / 便捷面

test("401/403 → GateDeniedError（带 code/message）", async () => {
  const a = makeClient(() => jsonRsp({ error: { message: "无凭证" } }, 401));
  await assert.rejects(
    () => a.client.getAccounts("acct1"),
    (e: unknown) =>
      e instanceof GateDeniedError && e instanceof CommandError && e instanceof PQError &&
      e.code === "unauthorized" && e.message === "无凭证" &&
      e.details === null && e.suggestion === null,
  );
  const b = makeClient(() => jsonRsp({ error: { message: "只读" } }, 403));
  await assert.rejects(
    () => b.client.getAccounts("acct1"),
    (e: unknown) => e instanceof GateDeniedError && e instanceof CommandError && e.code === "forbidden",
  );
  a.client.close(); b.client.close();
});

test("GateDeniedError 透传 details/suggestion；placeOrder 不把权限拒改包", async () => {
  const gate = jsonRsp({
    v: 1, ok: false,
    error: { code: "forbidden", message: "只读", details: { op: "place_order" }, suggestion: "换 token" },
  }, 403);
  const { client } = await ready(handler({ place_order: gate }));
  await assert.rejects(
    () => client.placeOrder(ORDER),
    (e: unknown) =>
      e instanceof GateDeniedError && e instanceof CommandError &&
      e.code === "forbidden" && e.cmd === null &&
      (e.details as Json).op === "place_order" && e.suggestion === "换 token",
  );
  client.close();
});

test("token 非空 → REST Bearer；空 token → 不带头", async () => {
  const withToken = makeClient(snapshotRsp, { token: "sekret" });
  await withToken.client.getAccounts("acct1");
  const h = withToken.calls[0].init.headers as Headers;
  assert.equal(h.get("authorization"), "Bearer sekret");
  await await withToken.client.getPositions("acct1");
  const post = withToken.calls.find((c) => c.url.includes("/api/v1/positions"))!;
  assert.equal((post.init.headers as Headers).get("authorization"), "Bearer sekret");
  const without = makeClient(snapshotRsp);
  await without.client.getAccounts("acct1");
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
  const snapshots: ResyncResult[] = [];
  client.addResyncHandler((s) => { snapshots.push(s); });
  await client.resync("acct1", "test");
  assert.equal(client.consistent, false);
  assert.equal(snapshots[0].partial, true);
  assert.deepEqual(snapshots[0].failed, ["orders"]);
  const errs = snapshots[0].errors as Json;
  assert.ok(String(errs.orders).includes("HTTP 500"));
  await assert.rejects(() => client.placeOrder(ORDER), InconsistentStateError);
  await client.close();
});

test("查询便捷面键位与服务端一致（position_details → details；account_instruments → instruments 行数组）", async () => {
  const h = (c: FetchCall): Response => {
    if (c.url.includes("/position_details")) return okRsp({ details: [fullPosDetail({ inst: "au2612.SHFE" })] }, "position_details");
    if (c.url.includes("/account_instruments")) return okRsp({ instruments: [fullAcctInst()], channel: "ctp" }, "get_account_instruments");
    if (c.url.includes("/api/v1/cmd")) {
      const cmd = String(bodyOf(c).cmd);
      if (cmd === "get_snapshots") return okRsp({ snapshots: [{ symbol: "rb2705.SHFE", last: 3200 }] }, cmd);
      if (cmd === "get_order") return okRsp(fullOrder({ order_id: "oid-9" }), cmd);
      return okRsp({}, cmd);
    }
    return snapshotRsp(c);
  };
  const { client, calls } = makeClient(h);
  assert.equal((await client.getPositionDetails("acct1")).length, 1);
  const instRows = await client.getAccountInstruments("acct1", "ctp");
  assert.equal(instRows.length, 1);
  assert.equal(instRows[0].symbol, "au2612.SHFE");
  const lastAi = new URL(calls.filter((c) => c.url.includes("/account_instruments")).pop()!.url);
  assert.equal(lastAi.searchParams.get("account"), "acct1");
  assert.equal(lastAi.searchParams.get("channel"), "ctp");
  const orderRow = await client.getOrder("acct1", "oid-9");
  assert.equal(orderRow.order_id, "oid-9");
  assert.equal("getStrategies" in client, false);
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

test("W-5：kline()/quote() 已删；历史/快照走显式 channel 的 getBars/getSnapshots", async () => {
  const { client, calls } = await ready();
  assert.equal(typeof (client as unknown as Record<string, unknown>).kline, "undefined");
  assert.equal(typeof (client as unknown as Record<string, unknown>).quote, "undefined");
  const before = calls.length;
  await assert.rejects(() => client.getBars("600519.SH"), ChannelRequiredError);
  await assert.rejects(() => client.getSnapshots(["600519.SH"]), ChannelRequiredError);
  assert.equal(calls.length, before);
  client.close();
});

test("W-7：公开 request/restGet/restCmd/token/getStrategies/syncInit/syncConfirm/getSecurityList/start 不存在；具名操作可达", async () => {
  const { client, calls } = await ready();
  for (const m of [
    "request", "restGet", "restCmd", "getStrategies", "syncInit", "syncConfirm",
    "createToken", "getTokens", "updateToken", "getTokenSecret", "revokeToken", "deleteToken",
    "getSecurityList", "start",
  ]) {
    assert.equal(m in client, false, `仍公开 ${m}`);
    assert.equal(m in PQClient.prototype, false, `prototype 仍公开 ${m}`);
  }
  for (const m of ["placeOrder", "retryPlaceOrder", "cancelOrder", "getOrder", "getOrderByClientId", "getInstruments", "getFunds", "getAccounts", "discover", "resync", "connect", "close"]) {
    assert.equal(typeof (client as unknown as Json)[m], "function", `缺具名方法 ${m}`);
  }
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
  await client.connect(["fut.tick:*"], undefined, "md:ctp:default");
  assert.equal(client.consistent, true);
  const ws = wsList[0];
  assert.equal(ws.url.includes("token="), false);
  assert.equal(ws.url, "http://127.0.0.1:9600/ws".replace("http://", "ws://"));
  assert.deepEqual(ws.protocols, ["pq.v1", "pq-token.dDE"]);
  // hello 无参（不声明身份、无选源字段）
  const helloReq = JSON.parse(ws.sent[0]) as Json;
  assert.equal(helloReq.cmd, "hello");
  assert.deepEqual(helloReq.params, {});
  assert.equal("strategy_id" in (helloReq.params as Json), false);
  assert.equal("instance_id" in (helloReq.params as Json), false);
  assert.equal(String(ws.lastReq().cmd), "subscribe");
  assert.deepEqual(ws.lastReq().params as Json, { topics: ["fut.tick:*"], session: "s/i-1", channel: "md:ctp:default" });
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
  await client.connect(["fut.tick:*"], undefined, "md:ctp:default");
  assert.equal(seen.length, 1);
  assert.equal(seen[0].url, "wss://node.example:9600/ws");
  assert.equal(seen[0].url.includes("trade-secret"), false);
  assert.equal(seen[0].url.includes("token"), false);
  assert.deepEqual(seen[0].protocols, ["pq.v1", "pq-token.dHJhZGUtc2VjcmV0"]);
  await client.close();
});

test("浏览器模式行为不变：无 token 只报价 pq.v1，URL 不带凭证", async () => {
  const { client, wsList } = wsClient();
  await client.connect(["fut.tick:*"], undefined, "md:ctp:default");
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

test("hello 无参；subscribe filter 透传与省略", async () => {
  const { client, wsList } = wsClient({ token: "t1" });
  await client.connect(["order:*"], { account: ["acct1"], asset: ["fut"], kind: ["order", "trade"] });
  const ws = wsList[0];
  const helloReq = JSON.parse(ws.sent[0]) as Json;
  assert.deepEqual(helloReq.params, {});
  const subReq = JSON.parse(ws.sent[1]) as Json;
  assert.deepEqual(subReq.params, {
    topics: ["order:*"],
    session: "s/i-1",
    filter: { account: ["acct1"], asset: ["fut"], kind: ["order", "trade"] },
  });
  await client.subscribe(["fut.tick:*"], { kind: ["order"] }, "md:ctp:default");
  assert.deepEqual((ws.lastReq().params as Json).filter, { kind: ["order"] });
  await client.subscribe(["fut.tick:*"], undefined, "md:ctp:default");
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

test("W-7：账户域本地强制显式非空 account（缺省/空白零网络拒）", async () => {
  const { client, calls } = await ready();
  const before = calls.length;
  for (const fn of [
    () => (client as any).getPositions(),
    () => (client as any).getPositions(undefined),
    () => (client as any).getOrders(""),
    () => (client as any).getOrders("   "),
    () => (client as any).getTrades(),
    () => (client as any).getAccountInstruments("acct1", undefined),
    () => (client as any).getAccountInstruments(undefined, "ctp"),
    () => (client as any).getOrder("acct1", ""),
    () => (client as any).cancelOrder("other", "  "),
    () => (client as any).cancelOrder(undefined, "o1"),
    () => (client as any).getFunds(""),
    () => (client as any).getAccounts(),
    () => (client as any).resync(),
    () => (client as any).resync(""),
  ]) {
    await assert.rejects(fn(), PQError);
  }
  assert.equal(calls.length, before, "本地参数拒绝不得发出网络请求");
  client.close();
});

test("W-7：跨账户撤单/查询拒绝映射业务码（非 GateDenied）且 details 原样透传", async () => {
  const { client } = await ready(handler({
    cancel_order: jsonRsp({ v: 1, ok: false, cmd: "cancel_order", error: { code: "malformed", message: "无此在挂订单（可能已成交/已撤/非本账户单）: oid-1", details: { account: "other", op: "cancel_order", reason: "order_not_in_account", order_id: "oid-1" } } }),
    get_order: jsonRsp({ v: 1, ok: false, cmd: "get_order", error: { code: "empty", message: "未知订单号 oid-1", details: { account: "other", op: "get_order", reason: "order_not_in_account", order_id: "oid-1" } } }),
  }));
  await assert.rejects(
    () => client.cancelOrder("other", "oid-1"),
    (e: unknown) => e instanceof CommandError && !(e instanceof GateDeniedError) && e.code === "malformed" && (e.details as Json).reason === "order_not_in_account",
  );
  await assert.rejects(
    () => client.getOrder("other", "oid-1"),
    (e: unknown) => e instanceof CommandError && !(e instanceof GateDeniedError) && e.code === "empty" && (e.details as Json).account === "other",
  );
  client.close();
});

test("W-7：公开 resync(account, reason) 三路带 ?account= 且返回类型化 ResyncResult", async () => {
  const acctRow = {
    account: "acct1", available: 100, close_profit: 0, commission: 0, dynamic_balance: 100,
    frozen: 0, margin: 0, position_model: "net", position_profit: 0, static_balance: 100,
    market_value: 0, trading_day: "20261228", source: "broker",
  };
  const { client, calls } = makeClient((c) => {
    if (c.url.includes("/api/v1/funds")) return okRsp({ accounts: [acctRow], count: 1 });
    return snapshotRsp(c);
  });
  const r = await client.resync("acct1", "manual");
  assert.equal(r.partial, false);
  assert.deepEqual(r.failed, []);
  assert.equal(r.account, "acct1");
  assert.equal(r.reason, "manual");
  assert.equal(r.accounts[0].account, "acct1");
  for (const p of ["/api/v1/funds", "/api/v1/positions", "/api/v1/orders"]) {
    const u = new URL(calls.filter((c) => c.url.includes(p)).pop()!.url);
    assert.equal(u.searchParams.get("account"), "acct1");
  }
  // resync 列表键缺失/错型不静默当成功
  const bad = makeClient(() => okRsp({}));
  await bad.client.resync("acct1", "manual");
  assert.equal(bad.client.consistent, false);
  await bad.client.close();
  client.close();
});

test("gap replay：补发期间禁止下单，replay 帧收满恢复", async () => {
  const { client, wsList } = wsClient({}, { advice: "replay", replayed: 1 });
  await client.connect(["fut.tick:*"], undefined, "md:ctp:default");
  assert.equal(client.consistent, false);
  await assert.rejects(() => client.placeOrder(ORDER), InconsistentStateError);
  wsList[0].emit({ v: 1, type: "event", topic: "fut.tick:au2612.SHFE", ts: 1, seq: 7, data: {}, replay: true });
  assert.equal(client.consistent, true);
  assert.equal(client.lastSeq, 7);
  client.close();
});

test("gap advice=none：无缺口且非 null，置 consistent 且不发 REST 校准", async () => {
  const { client, calls } = wsClient({}, { advice: "none" });
  const snapshots: ResyncResult[] = [];
  client.addResyncHandler((s) => { snapshots.push(s); });
  await client.connect(["fut.tick:*"], undefined, "md:ctp:default");
  assert.equal(client.consistent, true);
  assert.equal(calls.length, 0);
  assert.equal(snapshots.length, 0);
  client.close();
});

test("gap full_resync：REST 快照校准后才置 consistent", async () => {
  const { client, wsList } = wsClient({}, { advice: "full_resync" });
  const snapshots: ResyncResult[] = [];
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
  const connecting = client.connect(["fut.tick:*"], undefined, "md:ctp:default");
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
    const sync = syncRsp(c);
    if (sync) return sync;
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
  await client.resync("acct1", "test");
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

test("close() 后具名操作拒绝且不发网络", async () => {
  const { client, calls } = await ready();
  await client.close();
  const before = calls.length;
  await assert.rejects(
    () => client.cancelOrder("acct1", "oid"),
    (e: unknown) => e instanceof CommandError && e.code === "unreachable",
  );
  assert.equal(calls.length, before);
});

test("回调异常兜底不拖垮帧泵", async () => {
  const { client, wsList } = wsClient();
  let seen = 0;
  client.addEventHandler(() => { throw new Error("boom"); });
  client.addEventHandler(() => { seen += 1; });
  await client.connect(["fut.tick:*"], undefined, "md:ctp:default");
  wsList[0].emit({ v: 1, type: "event", topic: "fut.tick:x", ts: 1, seq: 1, data: {} });
  assert.equal(seen, 1);
  client.close();
});

test("ping 超时判死（短阈值，假时钟）", async () => {
  const { client, wsList } = wsClient({ pingTimeoutMs: 25 });
  await client.connect(["fut.tick:*"], undefined, "md:ctp:default");
  assert.equal(client.consistent, true);
  await new Promise((r) => setTimeout(r, 60));
  assert.equal(client.consistent, false);
  assert.equal(wsList[0].closed, true);
  client.close();
});

// ------------------------------------------------------------ Strategy 薄镜像

test("重连只用 subscribe.session + last_seq（+当前 filter）；hello 不带身份", async () => {
  const { client, wsList } = wsClient({ token: "t1" });
  await client.connect(["fut.tick:*"], { account: ["acct1"] }, "md:ctp:default");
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
    channel: "md:ctp:default",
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

// ------------------------------------------------------------ S4 统一门面（A股行情 / 能力发现）

let s4CapsRows: Json[] = [
  {
    gateway: "stock-local1:default", id: "md:stock1:default", channel: "default", type: "stock-local1",
    connected: true, domains: ["market_data", "history", "universe", "company_info", "finance"],
    ops: ["subscribe_tick", "get_snapshots", "get_bars", "get_instruments", "get_f10", "get_finance", "get_xdxr"],
    commands: ["md_subscribe", "get_snapshots", "get_bars", "get_security_list", "get_f10", "get_finance", "get_xdxr"],
  },
];
let s4Unsupported = new Set<string>();
let s4OldServer = false;
const S4_CMDS = new Set([
  "md_subscribe", "get_bars", "get_snapshots", "get_security_list", "get_f10", "get_finance", "get_xdxr", "get_channel_caps",
]);

function s4Handler(c: FetchCall): Response {
  const cmd = String(bodyOf(c).cmd);
  const params = paramsOf(c);
  if (s4Unsupported.has(cmd)) {
    return errRsp("unsupported", `通道 "${params.channel ?? "push"}" 不支持 ${cmd}`, cmd);
  }
  if (s4OldServer && S4_CMDS.has(cmd)) return errRsp("malformed", `未知命令 ${cmd}`, cmd);
  const symbol = String(params.symbol ?? "");
  const channel = params.channel;
  const gateway = typeof channel === "string" ? channel.replace(/^md:/, "") : "stock-local1:default";
  if (cmd === "get_channel_caps") return okRsp({ channels: [...s4CapsRows] }, cmd);
  if (cmd === "md_subscribe") return okRsp({ symbols: params.symbols, channel }, cmd);
  if (cmd === "get_bars") {
    if ("source" in params) return errRsp("malformed", "source 非法（已退役；按显式 channel 取数）", cmd);
    if (params.symbol === "000000.SH") {
      return jsonRsp({
        v: 1, ok: false, cmd,
        error: {
          code: "empty", message: "区间内无 bar（上游无行情数据，合法零行列表）",
          details: {
            channel, op: "get_bars", symbol, period: params.period ?? "D1",
            begin_date: params.begin_date ?? null, end_date: params.end_date ?? null,
            limit: params.limit ?? null, reason: "no_data",
          },
        },
      });
    }
    return okRsp({
      symbol, period: params.period ?? "D1",
      bars: [{ ts: 1765500000000, close: 1500.0, extra: { hq_bucket: "server" } }],
      meta: { source: "memory", gaps: [], remote: null },
    }, cmd);
  }
  if (cmd === "get_snapshots") {
    return okRsp({ channel, snapshots: [{ symbol: "600519.SH", last: 1500.0 }] }, cmd);
  }
  if (cmd === "get_security_list") {
    return okRsp({ channel, gateway, data_date: "20261228", total: 1, offset: params.offset ?? 0, limit: params.limit ?? 100, securities: [{ symbol: "600519.SH", name: "贵州茅台", exchange: "SH", kind: "stock", price_tick: 0.01, lot_size: 100 }] }, cmd);
  }
  if (cmd === "get_f10") {
    const d: Json = { channel, gateway, symbol, sections: [{ name: "公司概况" }] };
    if (params.section) { d.section = params.section; d.text = "F10 正文"; }
    return okRsp(d, cmd);
  }
  if (cmd === "get_finance") return okRsp({ channel, gateway, symbol, reports: [] }, cmd);
  if (cmd === "get_xdxr") return okRsp({ channel, gateway, symbol, events: [] }, cmd);
  return okRsp({}, cmd);
}

test("S4 七方法请求形状：cmd 名、params 键、channel 显式携带", async () => {
  s4CapsRows = [s4CapsRows[0]]; s4Unsupported = new Set(); s4OldServer = false;
  const { client, calls } = makeClient(s4Handler);
  const last = (cmd: string) => calls.filter((c) => bodyOf(c).cmd === cmd).at(-1)!;
  const C1 = "md:stock-local1:default";
  const C2 = "md:stock-local2:default";

  const d1 = await client.ensureMdSubscribed(["600519.SH"], { channel: C1, source: "auto" });
  assert.deepEqual(d1.symbols, ["600519.SH"]);
  assert.deepEqual(paramsOf(last("md_subscribe")), {
    symbols: ["600519.SH"], channel: C1, source: "auto",
  });
  await client.ensureMdSubscribed(["600519.SH"], { channel: C2 });
  assert.deepEqual(paramsOf(last("md_subscribe")), {
    symbols: ["600519.SH"], channel: C2,
  });
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "get_channel_caps").length, 0); // 忠实直发，不预检 caps

  const d2 = await client.getBars("600519.SH", "D1", { channel: C1 });
  assert.equal((d2.bars as Json[])[0].extra && ((d2.bars as Json[])[0].extra as Json).hq_bucket, "server");
  assert.deepEqual(paramsOf(last("get_bars")), {
    symbol: "600519.SH", period: "D1", channel: C1,
  });
  await client.getBars("600519.SH", "M5", {
    channel: C2, limit: 10, beginDate: 1, endDate: 2,
  });
  assert.deepEqual(paramsOf(last("get_bars")), {
    symbol: "600519.SH", period: "M5", channel: C2,
    limit: 10, begin_date: 1, end_date: 2,
  });
  await assert.rejects(() => client.getBars("600519.SH", "D1", { channel: C1, limit: 0 }), PQError);
  await assert.rejects(() => client.getBars("600519.SH", "D1", { channel: C1, beginDate: 2000, endDate: 1000 }), PQError);
  await assert.rejects(
    () => client.getBars("000000.SH", "D1", { channel: C1 }),
    (e: unknown) => e instanceof CommandError && e.code === "empty",
  );
  const snap = await client.getSnapshots(["600519.SH"], { channel: C1 });
  assert.equal((snap.snapshots as Json[])[0].last, 1500.0);
  assert.deepEqual(paramsOf(last("get_snapshots")), { symbols: ["600519.SH"], channel: C1 });

  const d3 = await client.getInstruments({ channel: C1, market: "SH", kind: "stock", q: "600", limit: 5, offset: 1 });
  assert.equal(d3.securities[0].symbol, "600519.SH");
  assert.deepEqual(paramsOf(last("get_security_list")), {
    channel: C1,
    market: "SH", kind: "stock", q: "600", limit: 5, offset: 1,
  });
  await client.getInstruments({ channel: C1 });
  assert.deepEqual(paramsOf(last("get_security_list")), { channel: C1 });

  const d4 = await client.getF10("600519.SH", { channel: C1, section: "公司概况" });
  assert.equal(d4.text, "F10 正文");
  assert.deepEqual(paramsOf(last("get_f10")), {
    symbol: "600519.SH", channel: C1, section: "公司概况",
  });
  await client.getF10("600519.SH", { channel: C2 });
  assert.deepEqual(paramsOf(last("get_f10")), {
    symbol: "600519.SH", channel: C2,
  });

  const d5 = await client.getFinance("600519.SH", { channel: C1 });
  assert.deepEqual(d5.reports, []);
  assert.deepEqual(paramsOf(last("get_finance")), {
    symbol: "600519.SH", channel: C1,
  });
  await client.getFinance("600519.SH", { channel: C2 });
  assert.deepEqual(paramsOf(last("get_finance")), {
    symbol: "600519.SH", channel: C2,
  });

  const d6 = await client.getXdxr("600519.SH", { channel: C1 });
  assert.deepEqual(d6.events, []);
  assert.deepEqual(paramsOf(last("get_xdxr")), {
    symbol: "600519.SH", channel: C1,
  });

  const d7 = await client.getChannelCaps({ channel: C1 });
  assert.equal((d7.channels as Json[])[0].id, "md:stock1:default");
  assert.deepEqual(paramsOf(last("get_channel_caps")), { channel: C1 });
  client.close();
});

test("channel 必填：缺失/空白→ChannelRequiredError 且零请求；caps 无参例外", async () => {
  s4CapsRows = [s4CapsRows[0]]; s4Unsupported = new Set(); s4OldServer = false;
  const { client, calls } = makeClient(s4Handler);
  const before = calls.length;
  const C1 = "md:stock-local1:default";
  const C2 = "md:stock-local2:default";
  for (const p of [
    () => client.ensureMdSubscribed(["600519.SH"]),
    () => client.ensureMdSubscribed(["600519.SH"], { channel: "   " }),
    () => client.getBars("600519.SH"),
    () => client.getSnapshots(["600519.SH"]),
    () => client.getInstruments(),
    () => client.getF10("600519.SH"),
    () => client.getFinance("600519.SH"),
    () => client.getXdxr("600519.SH"),
  ]) {
    await assert.rejects(
      p,
      (e: unknown) =>
        e instanceof ChannelRequiredError &&
        e instanceof PQError &&
        !(e instanceof CommandError) &&
        e.message.includes("md:stock-local1:default"),
    );
  }
  assert.equal(calls.length, before); // 零请求发出

  await client.getFinance("600519.SH", { channel: C1 });
  assert.deepEqual(paramsOf(calls.at(-1)!), {
    symbol: "600519.SH", channel: C1,
  });
  await client.getXdxr("600519.SH", { channel: C2 });
  assert.deepEqual(paramsOf(calls.at(-1)!), {
    symbol: "600519.SH", channel: C2,
  });

  const caps = await client.getChannelCaps();
  assert.deepEqual(paramsOf(calls.at(-1)!), {}); // 无参列举全部
  assert.equal((caps.channels as Json[]).length, 1);
  const n = calls.length;
  for (const bad of ["", "   "]) {
    await assert.rejects(() => client.getChannelCaps({ channel: bad }), ChannelRequiredError);
  }
  assert.equal(calls.length, n);
  client.close();
});

test("S4 caps 忠实直通（无缓存）；unsupported 映射 UnsupportedFeature，未知命令透传 malformed", async () => {
  const pushRow: Json = {
    gateway: "stock-local2:push", id: "md:stock-local2:push", channel: "push", type: "stock-local2",
    connected: false, domains: ["market_data"], commands: ["md_subscribe"],
  };
  s4CapsRows = [s4CapsRows[0], pushRow]; s4Unsupported = new Set(); s4OldServer = false;
  const { client, calls } = makeClient(s4Handler);
  const C1 = "md:stock-local1:default";
  const n = () => calls.filter((c) => bodyOf(c).cmd === "get_channel_caps").length;
  const caps = await client.getChannelCaps();
  assert.equal((caps.channels as Json[]).length, 2);
  assert.equal(n(), 1);
  assert.deepEqual(await client.getChannelCaps(), caps);
  assert.equal(n(), 2); // 每次直取服务端，无缓存
  s4CapsRows = [s4CapsRows[0]];
  assert.equal(((await client.getChannelCaps()).channels as Json[]).length, 1); // 应答随服务端实时变化
  assert.equal(n(), 3);
  await client.getChannelCaps({ channel: "md:stock-local2:push" });
  assert.equal(n(), 4);

  s4Unsupported = new Set(["get_f10"]);
  await assert.rejects(
    () => client.getF10("600519.SH", { channel: "md:stock-local2:push" }),
    (e: unknown) =>
      e instanceof UnsupportedFeatureError &&
      e.code === "unsupported" &&
      e.message === '通道 "md:stock-local2:push" 不支持 get_f10',
  );
  client.close();

  // W-7：老 server 未知命令原样透传 malformed CommandError（绝不冒充 Unsupported）
  s4CapsRows = [s4CapsRows[0]]; s4Unsupported = new Set(); s4OldServer = true;
  const { client: old } = makeClient(s4Handler);
  for (const p of [
    () => old.getBars("600519.SH", "D1", { channel: C1 }),
    () => old.getSnapshots(["600519.SH"], { channel: C1 }),
    () => old.getInstruments({ channel: C1 }),
    () => old.getF10("600519.SH", { channel: C1 }),
    () => old.getFinance("600519.SH", { channel: C1 }),
    () => old.getXdxr("600519.SH", { channel: C1 }),
    () => old.getChannelCaps(),
    () => old.ensureMdSubscribed(["600519.SH"], { channel: C1 }),
  ]) {
    await assert.rejects(
      p,
      (e: unknown) =>
        e instanceof CommandError && !(e instanceof UnsupportedFeatureError) &&
        !(e instanceof ProtocolError) &&
        e.code === "malformed" && e.message.includes("未知命令"),
    );
  }
  old.close();
});

test("MD-S1：短三段出参 / get_snapshots 词表 / doc_ref 锚点 / 旧入参兼容原样透传", async () => {
  s4CapsRows = [s4CapsRows[0]]; s4Unsupported = new Set(); s4OldServer = false;
  const { client, calls } = makeClient(s4Handler);
  const row = ((await client.getChannelCaps()).channels as Json[])[0];
  assert.equal(row.id, "md:stock1:default");
  const ops = row.ops as string[];
  assert.ok(ops.includes("get_snapshots") && !ops.includes("get_snapshot"));
  assert.deepEqual(row.commands, ops.map((op) =>
    op === "subscribe_tick" ? "md_subscribe" : op === "get_instruments" ? "get_security_list" : op,
  ));
  for (const ch of ["ctp:default", "md:stock-local1:default"]) {
    await client.getSnapshots(["600519.SH"], { channel: ch });
    assert.equal(paramsOf(calls.at(-1)!).channel, ch);
  }
  client.close();

  const handler = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    if (cmd === "get_bars") return okRsp({
      symbol: "600519.SH", period: "D1", bars: [],
      meta: { source: "server", remote: "md:stock1:default", gaps: [] },
    }, cmd);
    return jsonRsp({
      v: 1, ok: false, cmd,
      error: {
        code: "unsupported",
        message: '通道 "md:stock1:default" 不支持 get_security_list',
        details: {
          channel: "md:stock1:default", op: "get_security_list",
          doc_ref: "resources/channel_ops_doc.json#get_instruments",
        },
      },
    });
  };
  const { client: c2 } = makeClient(handler);
  const bars = await c2.getBars("600519.SH", "D1", { channel: "md:stock1:default" });
  assert.equal((bars.meta as Json).remote, "md:stock1:default");
  await assert.rejects(
    () => c2.getInstruments({ channel: "md:stock1:default" }),
    (e: unknown) =>
      e instanceof UnsupportedFeatureError && e.code === "unsupported" &&
      e.message === '通道 "md:stock1:default" 不支持 get_security_list' &&
      String((e.details as Json).doc_ref).endsWith("#get_instruments"),
  );
  c2.close();
});

test("getDetail：参数拼装 / channel 必填 / Unsupported+Empty 透传 / 未知命令 malformed 透传", async () => {
  const detailHandler = (opts: { old?: boolean } = {}) => (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    if (c.url.includes("/api/v1/cmd") && cmd === "get_detail") {
      if (opts.old) return errRsp("malformed", "未知命令 get_detail", cmd);
      const p = paramsOf(c);
      if (p.kind !== "tick") {
        return jsonRsp({
          v: 1, ok: false, cmd,
          error: {
            code: "unsupported",
            message: `通道 md:stock4:default 不支持 get_detail kind=${JSON.stringify(p.kind)}`,
            suggestion: "支持的 kind: tick",
            details: {
              channel: "md:stock4:default", op: "get_detail", kind: p.kind,
              doc_ref: "resources/channel_ops_doc.json#get_detail",
              supported_kinds: ["tick"], symbol: p.symbol,
            },
          },
        });
      }
      if (p.symbol === "000000.SH") {
        return jsonRsp({
          v: 1, ok: false, cmd,
          error: {
            code: "empty", message: "区间无 tick",
            details: { channel: p.channel, op: "get_detail", reason: "no_data" },
          },
        });
      }
      return okRsp({
        channel: p.channel, kind: p.kind, symbol: p.symbol,
        begin_ts: p.begin_ts ?? 0, end_ts: p.end_ts ?? null, limit: p.limit ?? 1000,
        count: 1, ticks: [{ ts: 1765500000000, last: 1500 }],
        decoded: { snapshots: 1, unknown: 0, malformed: 0 },
      }, cmd);
    }
    return okRsp({}, cmd);
  };

  const { client, calls } = makeClient(detailHandler());
  const C = "md:qmt:default";
  const d = await client.getDetail("600519.SH", "tick", { channel: C });
  assert.equal((d.ticks as Json[])[0].ts, 1765500000000);
  assert.deepEqual(d.decoded, { snapshots: 1, unknown: 0, malformed: 0 });
  assert.deepEqual(paramsOf(calls.at(-1)!), {
    symbol: "600519.SH", kind: "tick", channel: C,
  });
  await client.getDetail("600519.SH", "tick", {
    channel: C, beginTs: 1, endTs: 2, limit: 100,
  });
  assert.deepEqual(paramsOf(calls.at(-1)!), {
    symbol: "600519.SH", kind: "tick", channel: C,
    begin_ts: 1, end_ts: 2, limit: 100,
  });
  await client.getDetail("600519.SH", "tick", { channel: C, limit: 0 }); // 0 = 服务端缺省 1000
  assert.equal(paramsOf(calls.at(-1)!).limit, 0);
  await assert.rejects(() => client.getDetail("600519.SH", "tick", { channel: C, limit: -1 }), PQError);
  await assert.rejects(() => client.getDetail("600519.SH", "tick", { channel: C, beginTs: -1 }), PQError);
  await assert.rejects(() => client.getDetail("600519.SH", "tick", { channel: C, beginTs: 5, endTs: 1 }), PQError);

  await assert.rejects(
    () => client.getDetail("600519.SH", "minute", { channel: C }),
    (e: unknown) =>
      e instanceof UnsupportedFeatureError && e.code === "unsupported" &&
      e.suggestion === "支持的 kind: tick" &&
      (e.details as Json).kind === "minute" &&
      (e.details as Json).supported_kinds instanceof Array &&
      ((e.details as Json).supported_kinds as string[])[0] === "tick" &&
      String((e.details as Json).doc_ref).endsWith("#get_detail"),
  );
  await assert.rejects(
    () => client.getDetail("000000.SH", "tick", { channel: C }),
    (e: unknown) =>
      e instanceof CommandError && !(e instanceof UnsupportedFeatureError) &&
      e.code === "empty" && (e.details as Json).reason === "no_data",
  );
  client.close();

  // channel 必填：无参/空白 → 本地拒且零请求
  const { client: bare, calls: bareCalls } = makeClient(detailHandler());
  for (const ch of [undefined, "", "   "]) {
    await assert.rejects(
      () => bare.getDetail("600519.SH", "tick", ch === undefined ? {} : { channel: ch }),
      ChannelRequiredError,
    );
  }
  assert.equal(bareCalls.length, 0);
  bare.close();

  // W-7：未知命令原样透传 malformed（不转 UnsupportedFeature）
  const { client: old } = makeClient(detailHandler({ old: true }));
  await assert.rejects(
    () => old.getDetail("600519.SH", "tick", { channel: C }),
    (e: unknown) =>
      e instanceof CommandError && !(e instanceof UnsupportedFeatureError) &&
      e.code === "malformed" && e.message.includes("未知命令"),
  );
  old.close();
});

// ------------------------------------------------------------ 同步签票流程（S8）

test("签票成功：sync_init → 应用快照 → sync_confirm → place_order 带 sync_ticket", async () => {
  const calls: FetchCall[] = [];
  const applied: ResyncResult[] = [];
  const base = handler({
    place_order: okRsp({
      accepted: true, order_ref: "r-t1", client_order_id: "cid-t1",
      state: "accepted", source: "strategy:test",
    }, "place_order"),
  });
  const client = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "s/i-1",
    fetchImpl: fakeFetch(calls, (c) => syncRsp(c) ?? base(c)),
  });
  client.addResyncHandler((s) => { applied.push(s); });
  await client.resync("acct1", "test");
  applied.length = 0;
  const r = await client.placeOrder({ ...ORDER, clientOrderId: "cid-t1" });
  assert.equal(r.orderRef, "r-t1");
  assert.equal(r.clientOrderId, "cid-t1");
  assert.equal(applied.length, 1);
  assert.equal(applied[0].reason, "sync_init");
  assert.equal(applied[0].watermark_seq, 11);
  assert.equal(applied[0].epoch, 2);
  const cmdCalls = calls.filter((c) => bodyOf(c).cmd !== undefined);
  assert.deepEqual(cmdCalls.map((c) => bodyOf(c).cmd), ["sync_init", "sync_confirm", "place_order"]);
  assert.deepEqual(paramsOf(cmdCalls[0]), { session: "s/i-1", transport: "rest" });
  assert.deepEqual(paramsOf(cmdCalls[1]), { session: "s/i-1", applied_seq: 11, mode: "snapshot_only" });
  assert.match(String(paramsOf(cmdCalls[2]).sync_ticket), /^signed-/);
  assert.equal((client.orderSnapshot as Json).watermark_seq, 11);
  client.close();
});

test("下单 inconsistent（无票/过期拒单）：PlaceOrderInconsistentError + details 透传 + 清一致态", async () => {
  for (const reason of ["ticket_missing", "ticket_expired"]) {
    const details = {
      account: "a", op: "place_order", reason, client_order_id: "cid-x",
      query_cmd: "get_order_by_client_id", resync_hint: "details 重同步提示",
    };
    const { client, calls } = await ready(handler({
      place_order: jsonRsp({
        v: 1, ok: false,
        error: { code: "inconsistent", message: `拒单 ${reason}`, details, suggestion: "请重新同步" },
      }),
    }));
    await assert.rejects(
      () => client.placeOrder({ ...ORDER, clientOrderId: "cid-x" }),
      (e: unknown) =>
        e instanceof PlaceOrderInconsistentError &&
        e instanceof PlaceOrderError &&
        e.code === "inconsistent" &&
        e.cmd === "place_order" &&
        e.clientOrderId === "cid-x" &&
        (e.details as Json).reason === reason &&
        (e.details as Json).query_cmd === "get_order_by_client_id" &&
        e.resyncHint === "请重新同步" &&
        e.resyncRequired === true,
    );
    assert.equal(client.consistent, false);
    assert.equal(client.orderSnapshot, null);
    assert.equal(calls.filter((c) => bodyOf(c).cmd === "get_order_by_client_id").length, 0);
    await assert.rejects(() => client.placeOrder(ORDER), InconsistentStateError);
    client.close();
  }
  const { client: generic } = await ready(handler({
    cancel_order: jsonRsp({
      v: 1, ok: false, cmd: "cancel_order",
      error: {
        code: "inconsistent", message: "seq_gap",
        details: { reason: "seq_gap", resync_hint: "details hint" },
      },
    }),
  }));
  await assert.rejects(
    () => generic.cancelOrder("acct1", "oid-1"),
    (e: unknown) =>
      e instanceof SyncInconsistentError &&
      e.code === "inconsistent" &&
      e.cmd === "cancel_order" &&
      (e.details as Json).reason === "seq_gap" &&
      e.resyncHint === "details hint",
  );
  generic.close();
});

test("票据过期/断线失效：签票前本地拦截，不下单不进对账", async () => {
  const calls: FetchCall[] = [];
  const base = handler();
  const expiredClient = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "s/i-1",
    fetchImpl: fakeFetch(calls, (c) => {
      const cmd = bodyOf(c).cmd;
      const { session } = paramsOf(c);
      if (cmd === "sync_init") {
        return okRsp({
          session, transport: "rest", watermark_seq: 1, epoch: 0,
          snapshot: { accounts: [], positions: [], orders: [], trades: [] },
        }, cmd);
      }
      if (cmd === "sync_confirm") {
        return okRsp({
          consistent: true,
          sync_ticket: {
            session, ticket_id: "expired-tk", watermark_seq: 1, epoch: 0,
            expires_at: Date.now() - 1,
          },
        }, cmd);
      }
      return syncRsp(c) ?? base(c);
    }),
  });
  await expiredClient.resync("acct1", "test");
  await assert.rejects(() => expiredClient.placeOrder(ORDER), InconsistentStateError);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, 0);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "get_order_by_client_id").length, 0);
  assert.equal(expiredClient.consistent, false);
  expiredClient.close();

  const wsList: FakeWS[] = [];
  const wsCalls: FetchCall[] = [];
  const wsBase = handler({
    place_order: okRsp({
      accepted: true, order_ref: "r-ws", client_order_id: "cid-ws",
      state: "accepted", source: "strategy:test",
    }, "place_order"),
  });
  const wsClient = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "s/i-1",
    pingTimeoutMs: 0,
    webSocketFactory: (url, protocols) => {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd) => (cmd === "hello" ? {} : {});
      wsList.push(ws);
      return ws as unknown as WebSocket;
    },
    fetchImpl: fakeFetch(wsCalls, (c) => syncRsp(c) ?? wsBase(c)),
  });
  await wsClient.connect(["order:*"]);
  await wsClient.placeOrder({ ...ORDER, clientOrderId: "cid-ws" });
  assert.ok(wsClient.orderSnapshot);
  wsList[0].close(); // 断线 → 旧票作废、快照清空
  assert.equal(wsClient.consistent, false);
  assert.equal(wsClient.orderSnapshot, null);
  await assert.rejects(() => wsClient.placeOrder(ORDER), InconsistentStateError);
  wsClient.close();
});

test("有效 WS 票存在时显式重试强制完整重签（FakeWS）；普通新单复用票；重连后原上下文可用", async () => {
  const events: string[] = [];
  let orderSeq = 0;
  const idem = new Map<string, { params: Json; ref: string }>();
  let firstQuery = true;
  const base = handler();
  const h = (c: FetchCall): Response => {
    const cmd = String(bodyOf(c).cmd);
    const p = paramsOf(c);
    if (cmd === "sync_init") events.push("sync_init");
    if (cmd === "sync_confirm") events.push("sync_confirm");
    const sync = syncRsp(c);
    if (sync) return sync;
    if (cmd === "place_order") {
      const key = `${String(p.account)}/${String(p.client_order_id)}`;
      const orderParams = { ...p };
      delete orderParams.sync_ticket;
      const existing = idem.get(key);
      if (existing) {
        const prev = { ...existing.params };
        delete prev.sync_ticket;
        if (JSON.stringify(prev) !== JSON.stringify(orderParams)) {
          return errRsp("malformed", "client_order_id 撞键", cmd);
        }
        events.push(`place:dedupe:${String(p.client_order_id)}`);
        return okRsp({
          accepted: true, order_ref: existing.ref, client_order_id: p.client_order_id,
          state: "accepted", source: "strategy:test", deduped: true,
        }, cmd);
      }
      orderSeq += 1;
      const ref = `ws-ord-${orderSeq}`;
      idem.set(key, { params: p, ref });
      events.push(`place:new:${String(p.client_order_id)}`);
      if (p.client_order_id === "ws-lost") {
        return errRsp("timeout", "受理后回执丢失", cmd);
      }
      return okRsp({
        accepted: true, order_ref: ref, client_order_id: p.client_order_id,
        state: "accepted", source: "strategy:test",
      }, cmd);
    }
    if (cmd === "get_order_by_client_id") {
      if (firstQuery && p.client_order_id === "ws-lost") {
        firstQuery = false;
        return errRsp("timeout", "首次按键查询不可用", cmd);
      }
      const key = `${String(p.account)}/${String(p.client_order_id)}`;
      const row = idem.get(key);
      if (!row) return errRsp("empty", "无记录", cmd);
      return okRsp({
        account: p.account, client_order_id: p.client_order_id,
        order_ref: row.ref, state: "accepted", source: "strategy:test",
      }, cmd);
    }
    return base(c);
  };
  const wsList: FakeWS[] = [];
  const calls: FetchCall[] = [];
  const client = new PQClient({
    baseUrl: "http://127.0.0.1:9600",
    session: "s/i-1",
    pingTimeoutMs: 0,
    webSocketFactory: (url, protocols) => {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = () => ({});
      wsList.push(ws);
      return ws as unknown as WebSocket;
    },
    fetchImpl: fakeFetch(calls, h),
  });
  client.addResyncHandler((snap) => { events.push(`snapshot:${String(snap.reason)}`); });
  await client.connect(["order:*"]);
  assert.equal(client.consistent, true);
  let ctx = null as unknown as PlaceReceipt["context"];
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, clientOrderId: "ws-lost" }),
    (e: unknown) => {
      if (!(e instanceof UnknownOutcomeError) || !e.context) return false;
      ctx = e.context;
      return e.clientOrderId === "ws-lost";
    },
  );
  const signInits = () => calls.filter((c) => bodyOf(c).cmd === "sync_init").length;
  const signConfirms = () => calls.filter((c) => bodyOf(c).cmd === "sync_confirm").length;
  const placeCalls = () => calls.filter((c) => bodyOf(c).cmd === "place_order");
  assert.equal(signInits(), 1);
  assert.equal(signConfirms(), 1);
  assert.equal(placeCalls().length, 1);
  const firstTicket = paramsOf(placeCalls()[0]).sync_ticket;
  // 有效 WS 票仍存在（consistent 未掉），显式重试强制完整重签，不复用旧票
  assert.equal(client.consistent, true);
  events.length = 0;
  const retried = await client.retryPlaceOrder(ctx);
  assert.equal(retried.deduped, true);
  assert.equal(retried.orderRef, "ws-ord-1");
  assert.equal(retried.context, ctx);
  assert.deepEqual(events, ["sync_init", "snapshot:sync_init", "sync_confirm", "place:dedupe:ws-lost"]);
  assert.equal(signInits(), 2);
  assert.equal(signConfirms(), 2);
  assert.equal(placeCalls().length, 2);
  const secondTicket = paramsOf(placeCalls()[1]).sync_ticket;
  assert.notEqual(secondTicket, firstTicket);
  // 普通新单复用刚才重签的有效票
  events.length = 0;
  const fresh = await client.placeOrder({ ...ORDER, clientOrderId: "ws-new" });
  assert.equal(fresh.clientOrderId, "ws-new");
  assert.equal(signInits(), 2);
  assert.equal(signConfirms(), 2);
  assert.equal(paramsOf(placeCalls()[2]).sync_ticket, secondTicket);
  assert.deepEqual(events, ["place:new:ws-new"]);
  // 断线重连后原上下文重试仍可用且强制重签
  wsList[0].close();
  assert.equal(client.consistent, false);
  const waitStart = Date.now();
  while ((wsList.length < 2 || !client.consistent) && Date.now() - waitStart < 3000) {
    await new Promise((r) => setTimeout(r, 25));
  }
  assert.ok(wsList.length >= 2 && client.consistent);
  events.length = 0;
  const afterReconnect = await client.retryPlaceOrder(ctx);
  assert.equal(afterReconnect.deduped, true);
  assert.equal(afterReconnect.orderRef, "ws-ord-1");
  assert.deepEqual(events, ["sync_init", "snapshot:sync_init", "sync_confirm", "place:dedupe:ws-lost"]);
  assert.equal(signInits(), 3);
  assert.equal(signConfirms(), 3);
  assert.equal(placeCalls().length, 4);
  assert.notEqual(paramsOf(placeCalls()[3]).sync_ticket, secondTicket);
  assert.equal(placeCalls().filter((c) => paramsOf(c).client_order_id === "ws-lost").length, 3);
  assert.equal(orderSeq, 2);
  await client.close();
});

test("W-8 票据单形状：自动签票发字符串；mock 拒对象/非字符串票且内部非字符串本地拒", async () => {
  const { client, calls } = await ready((c) => ticketGateRsp(c) ?? handler()(c));
  await client.placeOrder({ ...ORDER, clientOrderId: "w8-str-1" });
  const sent = paramsOf(calls.at(-1)!);
  assert.equal(typeof sent.sync_ticket, "string");

  const beforePlaces = calls.filter((c) => bodyOf(c).cmd === "place_order").length;
  for (const bad of [{ ticket_id: String(sent.sync_ticket) }, 123, null, "   "]) {
    await assert.rejects(
      () => (client as any)._restCmd("place_order", {
        account: ORDER.account, inst: ORDER.inst, direction: ORDER.direction,
        offset: ORDER.offset, order_type: "gfd", price: ORDER.price, volume: ORDER.volume,
        client_order_id: "w8-raw-bad", sync_ticket: bad,
      }),
      (e: unknown) => e instanceof SyncInconsistentError
        && e.code === "inconsistent"
        && (e.details as Json).reason === "ticket_missing",
    );
  }
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, beforePlaces + 4);
  (client as any)._orderTicket = async () => ({ ticket_id: "signed-1" });
  const beforeLocal = calls.filter((c) => bodyOf(c).cmd === "place_order").length;
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, clientOrderId: "w8-local-bad" }),
    InconsistentStateError,
  );
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, beforeLocal);
  client.close();
});

test("W-9 拒绝任意 source 自报字段：mock malformed 拒且零落单，合法单仍按凭证归因", async () => {
  const { client, calls } = await ready((c) => ticketGateRsp(c) ?? handler()(c));
  await client.placeOrder({ ...ORDER, clientOrderId: "w9-legal" });
  assert.equal(paramsOf(calls.at(-1)!).source, undefined);
  const beforePlaces = calls.filter((c) => bodyOf(c).cmd === "place_order").length;
  for (const bad of [null, "", "  ", "strategy:test", "strategy:spoofed@deadbeef", 123, { declared: "manual" }]) {
    await assert.rejects(
      () => (client as any)._restCmd("place_order", {
        account: ORDER.account, inst: ORDER.inst, direction: ORDER.direction,
        offset: ORDER.offset, order_type: "gfd", price: ORDER.price, volume: ORDER.volume,
        client_order_id: "w9-source-rejected", sync_ticket: "signed-1", source: bad,
      }),
      (e: unknown) => e instanceof CommandError
        && e.code === "malformed"
        && String(e.message).includes("不再接受 source")
        && (e.details as Json).op === "place_order",
    );
  }
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, beforePlaces + 7);
  client.close();
});

test("CONCERN 2：placeOrder 多余键本地拒零请求；U+0085 空白票本地判空", async () => {
  const { client, calls } = await ready((c) => ticketGateRsp(c) ?? handler()(c));
  const n = calls.length;
  for (const extra of [
    { source: null }, { source: "strategy:other" },
    { sync_ticket: { ticket_id: "ignored" } }, { syncTicket: "x" },
  ]) {
    await assert.rejects(
      () => client.placeOrder({ ...ORDER, ...extra } as unknown as typeof ORDER),
      (e: unknown) => e instanceof PQError && !(e instanceof CommandError),
    );
  }
  assert.equal(calls.length, n, "多余键须零请求");

  // _orderTicket 返回单个 U+0085（JS trim 不判空，Rust White_Space 判空）
  (client as any)._orderTicket = async () => "\u0085";
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, clientOrderId: "w9-u0085" }),
    InconsistentStateError,
  );
  assert.equal(calls.length, n, "U+0085 票须零发单请求");
  client.close();
});

test("CONCERN 2 残留：sync_confirm 应答票为 U+0085/混合空白时本地拒、不缓存、consistent=false、零 place_order", async () => {
  for (const bad of ["\u0085", " \u0085\u3000 "]) {
    const calls: FetchCall[] = [];
    const base = handler();
    const client = new PQClient({
      baseUrl: "http://127.0.0.1:9600",
      session: "s/i-1",
      fetchImpl: fakeFetch(calls, (c) => {
        if (bodyOf(c).cmd === "sync_confirm") {
          const { session } = paramsOf(c);
          return okRsp({
            consistent: true,
            sync_ticket: {
              session, ticket_id: bad, watermark_seq: 11, epoch: 2,
              expires_at: Date.now() + 300000,
            },
          }, "sync_confirm");
        }
        return syncRsp(c) ?? base(c);
      }),
    });
    await client.resync("acct1", "test");
    await assert.rejects(
      () => client.placeOrder({ ...ORDER, clientOrderId: "w9-confirm-blank" }),
      InconsistentStateError,
    );
    assert.equal(calls.filter((c) => bodyOf(c).cmd === "sync_confirm").length, 1, "须走 sync_confirm 应答解析");
    assert.equal(calls.filter((c) => bodyOf(c).cmd === "place_order").length, 0, "坏票须零发单请求");
    assert.equal((client as any)._ticket, null, "坏票不得缓存");
    assert.equal(client.consistent, false);
    client.close();
  }
});

test("手传 syncTicket 已删；公开低层 syncInit/syncConfirm 封装已移除（签票内部完成）", async () => {
  const { client, calls } = await ready();
  await client.placeOrder({ ...ORDER, clientOrderId: "c1" });
  assert.match(String(paramsOf(calls.at(-1)!).sync_ticket), /^signed-/);
  const n = calls.length;
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, syncTicket: "   " } as unknown as typeof ORDER),
    (e: unknown) => e instanceof PQError && !(e instanceof CommandError),
  );
  await assert.rejects(
    () => client.placeOrder({ ...ORDER, syncTicket: { ticket_id: "" } } as unknown as typeof ORDER),
    PQError,
  );
  assert.equal(calls.length, n);
  assert.equal("syncInit" in client, false);
  assert.equal("syncConfirm" in client, false);
  client.close();
});

test("discover：GET /api/v1/discover 严格 DTO（缺必填/错型抛 ProtocolError；合法空表与空列表区分）", async () => {
  const pRead = {
    permission: "readonly", local_session: false,
    visible_scopes: ["market_data"], accounts_visible: false,
  };
  const pAdmin = {
    permission: "admin", local_session: true,
    visible_scopes: ["market_data", "accounts", "trading", "admin"], accounts_visible: true,
  };
  const tiers: Record<string, Json> = {
    readonly: {
      count: 1, channels: [fullDiscCh()], accounts: [], permissions: pRead,
    },
    trade: {
      count: 1, channels: [fullDiscCh()], permissions: { ...pRead, permission: "trade" },
      accounts: [{
        id: "td:ctp:set1", type: "ctp", label: "set1", enabled: true, ops: ["place_order"], ops_count: 1,
        account_id: "binding1", status: "connected",
        trading_rules: { order_types: ["gfd"], offset_required: true, quantity_unit: "lot", simulation: false },
      }],
    },
    admin: {
      count: 1, channels: [fullDiscCh()], permissions: pAdmin,
      accounts: [
        { id: "td:ctp:set1", type: "ctp", label: "set1", enabled: true, ops: ["place_order"], ops_count: 1 },
        { id: "td:ctp:set2", type: "ctp", label: "set2", enabled: false, ops: ["place_order"], ops_count: 1 },
      ],
      extra_field: { additive: true },
    },
    legalEmpty: { count: 0, channels: [], accounts: [], permissions: pRead },
  };
  let mode = "admin";
  let badEnvelope: string | null = null;
  const h = (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/discover")) {
      if (badEnvelope === "malformed") return errRsp("malformed", "未知命令 discover", "discover");
      if (badEnvelope === "unsupported") return errRsp("unsupported", "发现能力未开放", "discover");
      if (mode === "badRules") {
        const account = (tiers.trade.accounts as Json[])[0];
        return okRsp({ ...tiers.trade, accounts: [{ ...account, trading_rules: { simulation: "false" } }] }, "discover");
      }
      if (mode === "bare") return okRsp({ count: 0, channels: [] }, "discover");
      if (mode === "empty") return okRsp({}, "discover");
      if (mode === "leakAccounts") return okRsp({ ...tiers.readonly, accounts: [{ id: "leak-probe" }] }, "discover");
      if (mode === "partialCh") return okRsp({ ...tiers.readonly, channels: [{ id: "x", ops: [] }] }, "discover");
      if (mode === "nullLat") {
        return okRsp({ ...tiers.legalEmpty, count: 0 }, "discover");
      }
      return okRsp(tiers[mode], "discover");
    }
    return okRsp({}, String(bodyOf(c).cmd ?? "x"));
  };
  const { client, calls } = makeClient(h);
  for (const name of ["readonly", "trade", "admin", "legalEmpty"]) {
    mode = name;
    const d = await client.discover();
    assert.deepEqual(d, tiers[name]);
    const last = calls.at(-1)!;
    assert.equal(last.init.method ?? "GET", "GET");
    assert.ok(last.url.endsWith("/api/v1/discover"), `discover 须走 GET /api/v1/discover，收到 ${last.url}`);
    assert.equal(d.count, (tiers[name] as { count: number }).count);
  }
  assert.equal((await client.discover()).channels.length, 0); // legalEmpty 零通道合法，不与残缺混淆

  for (const bad of ["bare", "empty", "leakAccounts", "partialCh", "badRules"]) {
    mode = bad;
    await assert.rejects(
      () => client.discover(),
      (e: unknown) => e instanceof ProtocolError && e instanceof CommandError &&
        !(e instanceof UnsupportedFeatureError) && e.code === "protocol_error",
      `模式 ${bad} 必须抛 ProtocolError`,
    );
  }
  client.close();

  // wire code="unsupported" 才是能力不支持；未知命令 malformed 原样透传 CommandError（非 ProtocolError/Unsupported）
  badEnvelope = "malformed";
  const m = makeClient(h);
  await assert.rejects(
    () => m.client.discover(),
    (e: unknown) => e instanceof CommandError && !(e instanceof ProtocolError) &&
      !(e instanceof UnsupportedFeatureError) && e.code === "malformed" && e.message.includes("未知命令"),
  );
  await m.client.close();

  badEnvelope = "unsupported";
  const u = makeClient(h);
  await assert.rejects(
    () => u.client.discover(),
    (e: unknown) => e instanceof UnsupportedFeatureError && e.code === "unsupported",
  );
  await u.client.close();
});

test("W-7：账户列表响应缺列表键或行缺 canonical 必填键抛 ProtocolError（不静默 []）", async () => {
  const h = (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/positions")) return okRsp({ count: 0 }); // 缺 positions 键
    if (c.url.includes("/api/v1/orders")) return okRsp({ orders: [{ order_id: "o1" }] }); // 行缺必填键
    return snapshotRsp(c);
  };
  const { client } = makeClient(h);
  await assert.rejects(() => client.getPositions("acct1"), ProtocolError);
  await assert.rejects(() => client.getOrders("acct1"), ProtocolError);
  await assert.rejects(() => client.getAccountInstruments("acct1", "ctp"), ProtocolError);
  client.close();
});

test("watchMarket 独立序号、单路重连、回调隔离和关闭", async () => {
  const sockets: FakeWS[] = [];
  const { client, calls } = makeClient(handler(), {
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      sockets.push(ws);
      ws.autoReply = cmd => cmd === "subscribe" && sockets.length === 4
        ? { gap: { advice: "full_resync", server_final_seq: 8 } } : {};
      return ws as unknown as WebSocket;
    },
  });
  try {
    await assert.rejects(() => client.watchMarket(["*"], () => {}, "md:ctp:default"), PQError);
    await assert.rejects(() => client.watchMarket(["order:*"], () => {}, "md:ctp:default"), PQError);
    await assert.rejects(() => client.watchMarket(["fut.tick:*"], () => {}, "td:ctp:default"), PQError);
    await assert.rejects(() => client.watchMarket([], () => {}, "md:ctp:default"), PQError);
    await client.connect(["order:*"]);
    const stock = await client.watchMarket(["stock.tick:*"], () => {}, "md:qmt:default");
    const events: number[] = [];
    const fut = await client.watchMarket(["fut.tick:*"], ev => { events.push(ev.seq); }, "md:ctp:default");
    const params = (i: number) => sockets[i].lastReq().params as Json;
    assert.equal(new Set(sockets.map((_, i) => params(i).session)).size, 3);
    assert.equal(params(1).channel, stock.channel);
    sockets[2].emit({ v: 1, type: "event", topic: "order:x", ts: 1, seq: 1, data: {} });
    sockets[2].emit({ v: 1, type: "event", topic: "fut.tick:x", ts: 2, seq: 2, data: {} });
    assert.deepEqual(events, [2]);
    assert.equal(fut.lastSeq, 2);
    sockets[2].close();
    for (let i = 0; !fut.gapCount && i < 100; i++) await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(fut.gapCount, 1);
    assert.equal(params(3).session, params(2).session);
    assert.equal(params(3).last_seq, 2);
    assert.equal(params(3).channel, fut.channel);
    assert.equal(fut.lastSeq, 8);
    assert.equal(stock.lastSeq, 0);
    assert.equal(client.lastSeq, 0);
    assert.equal(calls.length, 0);
    await fut.close();
    await fut.close();
    assert.ok(stock.connected && fut.closed && client.consistent);
    await client.close();
    assert.ok(stock.closed && sockets.every(ws => ws.closed));
    await assert.rejects(() => client.watchMarket(["fut.tick:*"], () => {}, "md:ctp:default"), PQError);
  } finally {
    await client.close();
  }
});

test("只读监控命令校验状态响应", async () => {
  const { client } = makeClient(handler({
    get_trader_status: okRsp({ gateways: [] }),
    get_risk_status: okRsp({ kill_latched: false }),
  }));
  assert.deepEqual(await client.getTraderStatus(), { gateways: [] });
  assert.deepEqual(await client.getRiskStatus(), { kill_latched: false });
  const bad = makeClient().client;
  await assert.rejects(() => bad.getTraderStatus(), ProtocolError);
  await assert.rejects(() => bad.getRiskStatus(), ProtocolError);
});

// ------------------------------------------------------------ R10 行情权限 / 登录门 / 订阅上限

const r10Sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

function r10PolicyView(over: Json = {}): Json {
  return {
    policy: {
      policy_version: 3, qps_per_sec: 20, daily_limit: 50000,
      subscription_symbol_limit: 50, effective_at_ms: 1765500000000,
    },
    pending: null,
    source: "server",
    policy_version: 3,
    qps_per_sec: 20,
    day: "20261229",
    day_used: 120,
    day_limit: 50000,
    subscription_symbol_limit: 50,
    used_symbols: 12,
    last_fetch_ms: 1765500009000,
    last_fetch_ok: true,
    last_reject_reason: null,
    ...over,
  };
}

test("R10 getMdPermissionPolicy：13 键严格 DTO / 缺键错型 ProtocolError / 不重放", async () => {
  const m = makeClient(handler({
    get_md_permission_policy: okRsp(r10PolicyView(), "get_md_permission_policy"),
  }));
  const view = await m.client.getMdPermissionPolicy();
  assert.equal(Object.keys(view).length, 13);
  assert.equal((view.policy as unknown as Json).subscription_symbol_limit, 50);
  assert.equal(view.pending, null);
  assert.equal(view.used_symbols, 12);
  const reqs = m.calls.filter((c) => bodyOf(c).cmd === "get_md_permission_policy");
  assert.equal(reqs.length, 1);
  assert.deepEqual(paramsOf(reqs[0]), {});
  m.client.close();

  // pending 为 5 键对象合法（policy 仍须非 null）
  const pending = {
    policy_version: 4, qps_per_sec: 40, daily_limit: 60000,
    subscription_symbol_limit: 60, effective_at_ms: 1765500900000,
  };
  const m2 = makeClient(handler({
    get_md_permission_policy: okRsp(r10PolicyView({ pending }), "get_md_permission_policy"),
  }));
  const v2 = await m2.client.getMdPermissionPolicy();
  assert.equal((v2.policy as unknown as Json).policy_version, 3);
  assert.equal((v2.pending as unknown as Json).policy_version, 4);
  m2.client.close();

  // 严格 DTO：source 仅三值、容忍旧 qps_burst 与未知扩展（原样保留）、P 投影五键
  for (const src of ["server", "cache", "default"]) {
    const ms = makeClient(handler({
      get_md_permission_policy: okRsp(r10PolicyView({ source: src }), "get_md_permission_policy"),
    }));
    assert.equal((await ms.client.getMdPermissionPolicy()).source, src);
    ms.client.close();
  }
  {
    const basePolicy = r10PolicyView().policy as Json;
    const legacy = { ...basePolicy, qps_burst: 5, future_field: { v: 1 } };
    const ml = makeClient(handler({
      get_md_permission_policy: okRsp(
        r10PolicyView({ policy: legacy, pending: legacy }), "get_md_permission_policy",
      ),
    }));
    const vl = await ml.client.getMdPermissionPolicy();
    assert.equal((vl.policy as unknown as Json).qps_burst, 5);
    assert.deepEqual((vl.policy as unknown as Json).future_field, { v: 1 });
    assert.equal((vl.pending as unknown as Json).qps_burst, 5);
    ml.client.close();
  }
  {
    const keys = Object.keys(r10PolicyView().policy as Json);
    assert.equal(keys.length, 5);
    assert.deepEqual(keys, [
      "policy_version", "qps_per_sec", "daily_limit",
      "subscription_symbol_limit", "effective_at_ms",
    ]);
  }

  const base = r10PolicyView();
  const badCases: Json[] = [
    Object.fromEntries(Object.entries(base).filter(([k]) => k !== "policy")),
    Object.fromEntries(Object.entries(base).filter(([k]) => k !== "pending")),
    r10PolicyView({ day_limit: "50000" }),
    r10PolicyView({ policy: null }),
    r10PolicyView({ policy: [1, 2, 3] }),
    r10PolicyView({ policy: { policy_version: 3, qps_per_sec: 20 } }),
    r10PolicyView({ policy: { policy_version: "3", qps_per_sec: 20, daily_limit: 1, subscription_symbol_limit: 1, effective_at_ms: 0 } }),
    r10PolicyView({ pending: { policy_version: 4, qps_per_sec: 40 } }),
    r10PolicyView({ pending: "none" }),
    r10PolicyView({ source: "policy_file" }),
    r10PolicyView({ source: null }),
    r10PolicyView({ source: 1 }),
    r10PolicyView({ last_fetch_ok: "yes" }),
    r10PolicyView({ used_symbols: [1, 2] }),
  ];
  for (const bad of badCases) {
    const mb = makeClient(handler({
      get_md_permission_policy: okRsp(bad, "get_md_permission_policy"),
    }));
    await assert.rejects(
      () => mb.client.getMdPermissionPolicy(),
      (e: unknown) => e instanceof ProtocolError && e.code === "protocol_error" &&
        e.cmd === "get_md_permission_policy",
    );
    assert.equal(mb.calls.filter((c) => bodyOf(c).cmd === "get_md_permission_policy").length, 1);
    mb.client.close();
  }
});

test("R10 getMdPermissionPolicy：policy_unavailable details 透传 / 401 need_login / 403 scope_denied", async () => {
  const details = {
    scope: "market_data", reason: "policy_unavailable", op: "get_md_permission_policy",
  };
  const unavailable = makeClient(handler({
    get_md_permission_policy: jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "get_md_permission_policy", ok: false,
      error: {
        code: "unreachable", message: "无可用行情权限策略", details,
        suggestion: "请稍后重试或检查策略下发",
      },
    }),
  }));
  await assert.rejects(
    () => unavailable.client.getMdPermissionPolicy(),
    (e: unknown) => e instanceof CommandError && !(e instanceof UnsupportedFeatureError) &&
      !(e instanceof SubscriptionLimitError) && e.code === "unreachable" &&
      e.cmd === "get_md_permission_policy" &&
      JSON.stringify(e.details) === JSON.stringify(details) &&
      e.suggestion === "请稍后重试或检查策略下发",
  );
  assert.equal(
    unavailable.calls.filter((c) => bodyOf(c).cmd === "get_md_permission_policy").length, 1,
  );
  unavailable.client.close();

  const m401 = makeClient(handler({
    get_md_permission_policy: jsonRsp({
      v: 1, ok: false, cmd: "get_md_permission_policy",
      error: {
        code: "unauthorized", message: "[need_login] 请先登录 PowerQuant",
        details: { reason: "need_login" }, suggestion: "请先扫码登录 PowerQuant 账号",
      },
    }, 401),
  }));
  await assert.rejects(
    () => m401.client.getMdPermissionPolicy(),
    (e: unknown) => e instanceof GateDeniedError && e.code === "unauthorized" &&
      e.reason === "need_login" &&
      (e.details as Json).reason === "need_login" &&
      e.suggestion === "请先扫码登录 PowerQuant 账号",
  );
  await r10Sleep(60);
  assert.equal(m401.calls.filter((c) => bodyOf(c).cmd === "get_md_permission_policy").length, 1);
  m401.client.close();
  // 403 scope_denied 由真实行情命令覆盖（见 R13 测试）；策略查询本身不设 md:api 门
});

test("R10 subscription_limit → SubscriptionLimitError 字段/details 保留且不自动重放", async () => {
  const error = {
    code: "subscription_limit", message: "[subscription_limit] 订阅品种数超上限",
    details: {
      scope: "market_data", policy_version: 3, limit_type: "subscription", limit: 50,
      used_symbols: 49, requested_new_symbols: 2,
      channel: "md:stock-local1:default", op: "md_subscribe",
    },
    suggestion: "请先退订不再需要的合约",
  };
  const { client, calls } = makeClient(handler({
    md_subscribe: jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "md_subscribe", ok: false, error,
    }),
  }));
  await assert.rejects(
    () => client.ensureMdSubscribed(["600519.SH", "000001.SZ"], { channel: "md:stock-local1:default" }),
    (e: unknown) => e instanceof SubscriptionLimitError && e instanceof CommandError &&
      !(e instanceof UnsupportedFeatureError) &&
      e.code === "subscription_limit" && e.cmd === "md_subscribe" &&
      e.limitType === "subscription" && e.limit === 50 && e.usedSymbols === 49 &&
      e.requestedNewSymbols === 2 && e.policyVersion === 3 &&
      (e.details as Json).scope === "market_data" &&
      e.suggestion === "请先退订不再需要的合约",
  );
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "md_subscribe").length, 1);
  await r10Sleep(70);
  assert.equal(calls.filter((c) => bodyOf(c).cmd === "md_subscribe").length, 1);
  client.close();
});

test("R10 WS 1008 need_login：停自动重连，lastGateError 保留 reason", async () => {
  const { client, wsList } = wsClient();
  await client.connect(["order:*"]);
  assert.equal(wsList.length, 1);
  wsList[0].closeWith(1008, "need_login");
  assert.equal(client.lastGateError?.code, "unauthorized");
  assert.equal(client.lastGateError?.reason, "need_login");
  assert.equal(client.lastGateError?.message, "[need_login] 请先登录 PowerQuant");
  await r10Sleep(800);
  assert.equal(wsList.length, 1);
  client.close();
});

test("R10 hello 阶段 1008 need_login：GateDeniedError 且不重连", async () => {
  const sockets: FakeWS[] = [];
  const { client } = makeClient(snapshotRsp, {
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = null;
      ws.send = (data: string) => {
        ws.sent.push(data);
        const req = JSON.parse(data) as Json;
        if (req.cmd === "hello") setTimeout(() => ws.closeWith(1008, "need_login"), 0);
      };
      sockets.push(ws);
      return ws as unknown as WebSocket;
    },
    pingTimeoutMs: 0,
  });
  await assert.rejects(
    () => client.connect([], undefined),
    (e: unknown) => e instanceof GateDeniedError && e.code === "unauthorized" &&
      e.reason === "need_login",
  );
  assert.equal(client.lastGateError?.reason, "need_login");
  await r10Sleep(800);
  assert.equal(sockets.length, 1);
  client.close();
});

test("R10 WS 握手不可读 → REST /api/v1/status 探活：401/403 归类且不循环重连", async () => {
  // 401 need_login
  {
    const sockets: FakeWS[] = [];
    const { client, calls } = makeClient(
      (c: FetchCall): Response => {
        if (c.url.includes("/api/v1/status")) {
          return jsonRsp({
            v: 1, type: "rsp", req_id: "-", cmd: "auth", ok: false,
            error: {
              code: "unauthorized", message: "[need_login] 请先登录 PowerQuant",
              details: { reason: "need_login" }, suggestion: "请先扫码登录 PowerQuant 账号",
            },
          }, 401);
        }
        return snapshotRsp(c);
      },
      {
        token: "t1",
        pingTimeoutMs: 0,
        webSocketFactory(url, protocols) {
          const ws = new FakeWS(url, protocols, "reject");
          sockets.push(ws);
          return ws as unknown as WebSocket;
        },
      },
    );
    await assert.rejects(
      () => client.connect(["order:*"]),
      (e: unknown) => e instanceof GateDeniedError && e.code === "unauthorized" &&
        e.reason === "need_login" && e.suggestion === "请先扫码登录 PowerQuant 账号",
    );
    assert.equal(client.lastGateError?.reason, "need_login");
    const probe = calls.filter((c) => c.url.includes("/api/v1/status"));
    assert.equal(probe.length, 1);
    assert.equal((probe[0].init.headers as Headers).get("authorization"), "Bearer t1");
    await r10Sleep(800);
    assert.equal(sockets.length, 1);
    client.close();
  }
  // 403 scope_denied
  {
    const sockets: FakeWS[] = [];
    const { client } = makeClient(
      (c: FetchCall): Response => {
        if (c.url.includes("/api/v1/status")) {
          return jsonRsp({
            v: 1, type: "rsp", req_id: "-", cmd: "auth", ok: false,
            error: {
              code: "forbidden", message: "[scope_denied] 无行情数据授权",
              details: { reason: "scope_denied", scope: "market_data" },
            },
          }, 403);
        }
        return snapshotRsp(c);
      },
      {
        pingTimeoutMs: 0,
        webSocketFactory(url, protocols) {
          const ws = new FakeWS(url, protocols, "reject");
          sockets.push(ws);
          return ws as unknown as WebSocket;
        },
      },
    );
    await assert.rejects(
      () => client.connect(["order:*"]),
      (e: unknown) => e instanceof GateDeniedError && e.code === "forbidden" &&
        e.reason === "scope_denied" &&
        (e.details as Json).scope === "market_data",
    );
    await r10Sleep(800);
    assert.equal(sockets.length, 1);
    client.close();
  }
});

test("R10 重连时订阅被拒（subscription_limit）不自动重放：一次即止", async () => {
  const sockets: FakeWS[] = [];
  let rejectSubscribe = false;
  const factory = (url: string, protocols?: string | string[]): WebSocket => {
    const ws = new FakeWS(url, protocols);
    ws.autoReply = null;
    ws.send = (data: string) => {
      ws.sent.push(data);
      const req = JSON.parse(data) as Json;
      const cmd = String(req.cmd);
      setTimeout(() => {
        if (cmd === "hello") ws.reply({ connected_ms: 1 }, true, "hello");
        else if (cmd === "subscribe" && rejectSubscribe) {
          ws.replyError("subscription_limit", "[subscription_limit] 订阅超限", "subscribe");
        } else ws.reply({}, true, cmd);
      }, 0);
    };
    sockets.push(ws);
    return ws as unknown as WebSocket;
  };
  const { client } = makeClient(snapshotRsp, {
    webSocketFactory: factory,
    pingTimeoutMs: 0,
  });
  await client.connect(["order:*"]);
  rejectSubscribe = true;
  sockets[0].close();
  for (let i = 0; sockets.length < 2 && i < 100; i++) await r10Sleep(20);
  assert.equal(sockets.length, 2);
  await r10Sleep(800);
  assert.equal(sockets.length, 2);
  assert.equal(client.consistent, false);
  client.close();
});

test("R10 getBars 只取 final（不发 include_forming）、旧长 channel 与旧字符串 remote_error 兼容组", async () => {
  const { client, calls } = makeClient(handler({
    get_bars: okRsp({
      symbol: "600519.SH", period: "D1",
      actual_begin_ts: 1, actual_end_ts: 1, ts_convention: "end",
      bars: [{ ts: 1, close: 1500 }],
      meta: {
        source: "server", actual_begin_ts: 1, actual_end_ts: 1,
        gaps: [], remote: null, loading: false, partial: true,
        remote_error: "upstream timeout", note: "部分回源",
      },
    }, "get_bars"),
  }));
  const data = await client.getBars("600519.SH", "D1", { channel: "md:stock1:default" });
  const call = calls.find((c) => bodyOf(c).cmd === "get_bars")!;
  assert.deepEqual(paramsOf(call), {
    symbol: "600519.SH", period: "D1", channel: "md:stock1:default",
  });
  assert.equal("include_forming" in paramsOf(call), false);
  const meta = data.meta as Json;
  assert.equal(meta.loading, false);
  assert.equal(meta.partial, true);
  assert.equal(meta.remote_error, "upstream timeout");
  assert.equal(meta.note, "部分回源");
  assert.equal("forming" in meta, false);
  client.close();
});

