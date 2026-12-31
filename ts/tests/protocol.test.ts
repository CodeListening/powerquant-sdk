import test from "node:test";
import assert from "node:assert/strict";

import {
  ENVELOPE_VERSION, ERROR_CODES, FILTER_KEYS, PERIODS, TOPIC_ASSETS, TOPIC_KINDS,
  b64urlNoPad, buildHelloParams, buildSubscribeParams, newReqId, parseFrame,
  validateFilter, validatePattern, validateTopic, wsSubprotocols,
} from "../src/protocol.js";
import { rspErrorPayload } from "../src/errors.js";

test("协议常量与服务端词表逐字一致", () => {
  assert.equal(ENVELOPE_VERSION, 1);
  assert.deepEqual(TOPIC_ASSETS, ["fut", "stock", "idx", "fund", "opt", "cont", "combo"]);
  assert.deepEqual(TOPIC_KINDS, ["tick", "bar", "order", "trade", "position", "account"]);
  assert.equal(ERROR_CODES.length, 17);
  assert.ok(ERROR_CODES.includes("inconsistent"));
  assert.ok(ERROR_CODES.includes("subscription_limit"));
  assert.ok(ERROR_CODES.includes("trading_session_offline"));
  assert.ok(ERROR_CODES.includes("unsupported"));
  assert.deepEqual(PERIODS, [
    "M1", "M2", "M3", "M4", "M5", "M10", "M15", "M30", "M45", "H1", "H2", "H3", "H4", "D1",
  ]);
});

test("validateTopic 拒绝通配与词表外段", () => {
  validateTopic("fut.tick:au2612.SHFE");
  validateTopic("fut.bar:au2612.SHFE:M1");
  validateTopic("order:au2612.SHFE");
  validateTopic("trade:rb2705.SHFE");
  assert.throws(() => validateTopic("fut.tick:*"));
  assert.throws(() => validateTopic("bad.tick:au2612.SHFE"));
  assert.throws(() => validateTopic("fut.bad:au2612.SHFE"));
  assert.throws(() => validateTopic("fut.tick"));
  assert.throws(() => validateTopic("fut.tick:au 2612"));
  assert.throws(() => validateTopic("stock.order:au2612.SHFE"), /交易类 topic 须无 asset 前缀/);
  assert.throws(() => validateTopic("order:au2612.SHFE:M1"));
});

test("validatePattern 的 * 只许整段尾", () => {
  for (const p of ["*", "fut.*", "fut.tick:*", "fut.bar:au2612.SHFE:*", "fut.tick:au2612.SHFE", "order:*", "trade:rb2705.SHFE"]) {
    assert.doesNotThrow(() => validatePattern(p), p);
  }
  assert.throws(() => validatePattern("fut.tick:au*"));
  assert.throws(() => validatePattern("fut.*:x"));
  assert.throws(() => validatePattern("*.tick:*"));
  assert.throws(() => validatePattern("bad.tick:*"));
  assert.throws(() => validatePattern("stock.order:*"), /交易类 topic 须无 asset 前缀/);
});

test("parseFrame 容错畸形帧与畸形数值", () => {
  assert.equal(parseFrame("not json"), null);
  assert.equal(parseFrame('{"v":2,"type":"event"}'), null);
  assert.equal(parseFrame('{"v":1,"type":"nope"}'), null);
  const ev = parseFrame('{"v":1,"type":"event","topic":"fut.tick:x","ts":"bad","seq":7,"data":{}}');
  if (!ev || !("seq" in ev)) assert.fail("event frame expected");
  assert.equal(ev.seq, 7);
  assert.equal(ev.ts, 0);
});

test("parseFrame 错误帧保留 code/details/suggestion", () => {
  const rsp = parseFrame(JSON.stringify({
    v: 1, type: "rsp", req_id: "r", cmd: "get_detail", ok: false,
    error: { code: "unsupported", message: "m", details: { kind: "minute" }, suggestion: "s" },
  }));
  if (!rsp || !("ok" in rsp)) assert.fail("rsp frame expected");
  assert.deepEqual(rsp.error, {
    code: "unsupported", message: "m", details: { kind: "minute" }, suggestion: "s",
  });
  assert.deepEqual(rspErrorPayload({ error: { code: 1, details: [] } }), {
    code: "unknown", message: "", details: null, suggestion: null,
  });
});

test("newReqId 每次唯一", () => {
  const ids = new Set(Array.from({ length: 50 }, () => newReqId()));
  assert.equal(ids.size, 50);
});

test("buildHelloParams 只带 manifest（不声明身份、无选源字段）", () => {
  assert.deepEqual(buildHelloParams(), {});
  assert.deepEqual(buildHelloParams(undefined), {});
  assert.deepEqual(buildHelloParams({ id: "demo-plugin" }), { manifest: { id: "demo-plugin" } });
  const p = buildHelloParams({ id: "p" });
  assert.equal("strategy_id" in p, false);
  assert.equal("instance_id" in p, false);
  assert.equal("md_source" in p, false);
});

test("buildSubscribeParams 透传 filter / last_seq / channel", () => {
  assert.deepEqual(buildSubscribeParams(["fut.tick:*"], "s/1"), {
    topics: ["fut.tick:*"], session: "s/1",
  });
  assert.deepEqual(buildSubscribeParams(["order:*"], "s/1", {
    filter: { account: ["acct1"], asset: ["fut"], kind: ["order", "trade"] },
    lastSeq: 12,
  }), {
    topics: ["order:*"],
    session: "s/1",
    filter: { account: ["acct1"], asset: ["fut"], kind: ["order", "trade"] },
    last_seq: 12,
  });
  assert.deepEqual(buildSubscribeParams(["*"], "s", { filter: {}, lastSeq: 0 }), {
    topics: ["*"], session: "s",
  });
  const p = buildSubscribeParams(["fut.tick:*"], "s", { lastSeq: 3, channel: "ctp" });
  assert.equal("strategy_id" in p, false);
  assert.equal(p.channel, "ctp");
});

test("validateFilter fail-closed", () => {
  assert.deepEqual(FILTER_KEYS, ["account", "asset", "kind"]);
  assert.deepEqual(validateFilter({ account: ["acct1"] }), { account: ["acct1"] });
  assert.deepEqual(validateFilter({ asset: ["fut", "stock"] }), { asset: ["fut", "stock"] });
  for (const bad of [
    [],
    "x",
    { account: [] },
    { account: ["acct1"], bogus: ["x"] },
    { account: "acct1" },
    { account: [""] },
    { account: [1] },
    { asset: ["dog"] },
    { kind: ["depth"] },
  ]) {
    assert.throws(() => validateFilter(bad), "应拒绝非法 filter: " + JSON.stringify(bad));
  }
});

test("wsSubprotocols base64url 无填充", () => {
  assert.deepEqual(wsSubprotocols(), ["pq.v1"]);
  assert.deepEqual(wsSubprotocols("t1"), ["pq.v1", "pq-token.dDE"]);
  assert.equal(b64urlNoPad("t1"), "dDE");
  const protos = wsSubprotocols("pq_abc+/=");
  assert.equal(protos[0], "pq.v1");
  const body = protos[1].slice("pq-token.".length);
  assert.equal(/[=+/]/.test(body), false);
});
