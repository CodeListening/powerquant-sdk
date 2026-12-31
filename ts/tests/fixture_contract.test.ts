/** 共享契约 fixture 消费：101 cases + 14 错误 details 样本（TS 侧，与 Python 同口径）。 */

import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { CommandError, ProtocolError, rspErrorPayload, type Json } from "../src/errors.js";
import {
  MD_PERMISSION_POLICY_KEYS, MD_PERMISSION_SUMMARY_KEYS, MD_POLICY_SOURCES,
  parseMdPermissionPolicyView,
} from "../src/models.js";
import { parseFrame } from "../src/protocol.js";

const WS_SESSION_COMMANDS = new Set(["hello", "subscribe", "unsubscribe", "ping"]);
const REST_FORBIDDEN_COMMANDS = new Set(["hello", "subscribe", "unsubscribe"]);
const VALID_CODES = new Set([
  "unreachable", "timeout", "malformed", "risk_rejected", "write_mode", "whitelist",
  "meta_missing", "empty", "confirmation_required", "rate_limited", "account_invalid",
  "trading_session_offline", "unauthorized", "forbidden", "unsupported", "inconsistent",
  "subscription_limit",
]);
const DATA_EXPECT_KEYS = new Set([
  "expect_data_keys", "expect_data_keys_exact", "expect_data_absent",
  "expect_data_values", "expect_pointer_keys_exact", "expect_data_note_contains",
]);
const ERROR_EXPECT_KEYS = new Set([
  "expect_code", "expect_msg_contains", "expect_msg_contains_all", "expect_msg_not_contains",
  "expect_details_keys", "expect_details_keys_exact", "expect_details_absent",
  "expect_details_values",
]);

function findRoot(): string {
  let dir = dirname(fileURLToPath(import.meta.url));
  for (let i = 0; i < 8; i++) {
    if (existsSync(join(dir, "fixtures", "contract", "strategy-api-cases.json"))) return dir;
    const up = dirname(dir);
    if (up === dir) break;
    dir = up;
  }
  throw new Error("fixtures/contract/strategy-api-cases.json not found");
}

const ROOT = findRoot();
const FIXTURE_PATH = join(ROOT, "fixtures", "contract", "strategy-api-cases.json");

interface Fixture {
  cases: Json[];
  rsp_error_details_samples: Json[];
}

function load(): Fixture {
  return JSON.parse(readFileSync(FIXTURE_PATH, "utf8")) as Fixture;
}

const isObj = (v: unknown): v is Json => v !== null && typeof v === "object" && !Array.isArray(v);
const isInt = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v);
const isStr = (v: unknown): v is string => typeof v === "string";

function jsonTypeOk(value: unknown): boolean {
  if (value === null || typeof value === "boolean" || typeof value === "string") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(jsonTypeOk);
  if (isObj(value)) return Object.keys(value).every((k) => jsonTypeOk(value[k]));
  return false;
}

const expectedHttpStatus = (code: string): number =>
  code === "unauthorized" ? 401 : code === "forbidden" ? 403 : 200;

function validateCase(c: Json): void {
  const id = c.id as string;
  assert.ok(isStr(id) && id.length > 0, "case 缺 id");
  const frame = c.frame as Json;
  assert.ok(isObj(frame), `${id} frame 非对象`);
  assert.ok(isInt(frame.v) && frame.v === 1, `${id} v 非 1`);
  const kind = c.kind;
  if (kind === "event") {
    assert.equal(frame.type, "event", `${id} 事件 type 错`);
    assert.equal("req_id" in frame, false);
    assert.equal("cmd" in frame, false);
    assert.equal("params" in frame, false);
    assert.ok(isStr(frame.topic) && frame.topic.length > 0);
    assert.ok(isInt(frame.ts) && isInt(frame.seq));
    assert.ok(isObj(frame.data));
    assert.equal(c.expect_ok, null);
    for (const k of Object.keys(c)) {
      assert.ok(!ERROR_EXPECT_KEYS.has(k) && !DATA_EXPECT_KEYS.has(k), `${id} 事件不应带期望键 ${k}`);
    }
    return;
  }
  assert.equal(kind, undefined, `${id} 未知 kind`);
  assert.equal("type" in frame, false, `${id} 请求帧不应带 type`);
  assert.ok(isStr(frame.req_id) && (frame.req_id as string).length > 0, `${id} req_id 非字符串`);
  const cmd = frame.cmd;
  assert.ok(isStr(cmd) && cmd.length > 0, `${id} cmd 非字符串`);
  const params = frame.params;
  if (!isObj(params)) {
    // 显式畸形参数向量（rejects-non-object）：须标失败且码为 malformed
    assert.equal(c.expect_ok, false, `${id} 非对象 params 仅允许用于 malformed 失败向量`);
    assert.equal(c.expect_code, "malformed", `${id} 非对象 params 仅允许用于 malformed 失败向量`);
  }
  assert.equal(typeof c.expect_ok, "boolean", `${id} expect_ok 非布尔`);
  const keys = Object.keys(c);
  const hasData = keys.some((k) => DATA_EXPECT_KEYS.has(k));
  const hasErr = keys.some((k) => ERROR_EXPECT_KEYS.has(k));
  assert.ok(!(hasData && hasErr), `${id} data/error 期望同时出现`);
  const transport = c.expect_transport;
  if (transport === "ws") {
    assert.ok(WS_SESSION_COMMANDS.has(cmd as string), `${id} ws 传输却用 ${String(cmd)}`);
  } else if (transport === "rest") {
    assert.ok(!REST_FORBIDDEN_COMMANDS.has(cmd as string), `${id} rest 传输却用 ${String(cmd)}`);
  } else if (transport !== undefined) {
    throw new Error(`${id} transport 非法: ${String(transport)}`);
  }

  if (c.expect_ok === true) {
    assert.ok(!hasErr, `${id} 成功 case 不应带错误期望`);
    const presentKeys = Array.isArray(c.expect_data_keys) ? (c.expect_data_keys as string[]) : [];
    const exact = c.expect_data_keys_exact;
    if (exact !== undefined) {
      assert.ok(Array.isArray(exact) && exact.length === new Set(exact).size);
      assert.deepEqual([...(exact as string[])].sort(), [...presentKeys].sort(), `${id} 精确 data 键与必含键不一致`);
    }
    const present = new Set(exact !== undefined ? (exact as string[]) : presentKeys);
    const absent = Array.isArray(c.expect_data_absent) ? (c.expect_data_absent as string[]) : [];
    for (const k of absent) assert.ok(!present.has(k), `${id} 禁键出现在 data 键集: ${k}`);
    const values = c.expect_data_values;
    if (values !== undefined) {
      assert.ok(isObj(values) && jsonTypeOk(values), `${id} expect_data_values 类型错`);
      for (const k of Object.keys(values)) {
        assert.ok(present.has(k), `${id} 值断言键不在 data 键集: ${k}`);
      }
    }
    const pointers = c.expect_pointer_keys_exact;
    if (pointers !== undefined) {
      assert.ok(isObj(pointers));
      for (const [pointer, at] of Object.entries(pointers)) {
        assert.ok(pointer.startsWith("/"), `${id} 指针非法`);
        assert.ok(present.has(pointer.replace(/^\//, "").split("/")[0]!), `${id} 指针对象不在 data`);
        assert.ok(Array.isArray(at) && at.length === new Set(at as string[]).size);
      }
    }
    if (c.expect_http_status !== undefined) {
      assert.equal(c.expect_http_status, 200, `${id} 成功 case HTTP 非 200`);
    }
    return;
  }

  assert.ok(!hasData, `${id} 失败 case 不应带 data 期望`);
  const code = c.expect_code;
  assert.ok(isStr(code) && VALID_CODES.has(code), `${id} expect_code 非法: ${String(code)}`);
  const exact = c.expect_details_keys_exact;
  const rawKeys = c.expect_details_keys;
  let present: Set<string>;
  if (exact !== undefined) {
    assert.ok(Array.isArray(exact) && exact.length === new Set(exact as string[]).size);
    if (rawKeys !== undefined) {
      assert.deepEqual(
        [...(exact as string[])].sort(), [...(rawKeys as string[])].sort(),
        `${id} 精确 details 键与必含键不一致`,
      );
    }
    present = new Set(exact as string[]);
  } else if (rawKeys !== undefined) {
    assert.ok(Array.isArray(rawKeys), `${id} details 键期望非数组`);
    present = new Set(rawKeys as string[]);
  } else {
    present = new Set(); // 部分 malformed 向量不约束 details 键
  }
  for (const k of Array.isArray(c.expect_details_absent) ? (c.expect_details_absent as string[]) : []) {
    assert.ok(!present.has(k), `${id} 禁键出现在 details 键集: ${k}`);
  }
  const values = c.expect_details_values;
  if (values !== undefined) {
    assert.ok(isObj(values) && jsonTypeOk(values), `${id} expect_details_values 类型错`);
    for (const k of Object.keys(values)) {
      assert.ok(present.has(k), `${id} 值断言键不在 details 键集: ${k}`);
    }
    if ("op" in values) assert.equal(values.op, cmd, `${id} details.op 与请求 cmd 不一致`);
  }
  if (c.expect_http_status !== undefined) {
    assert.equal(c.expect_http_status, expectedHttpStatus(code), `${id} HTTP 状态与错误码 ${code} 不一致`);
  }
}

function checkErrorSample(s: Json): Json {
  const frame = s.frame as Json;
  assert.ok(isObj(frame));
  assert.ok(isInt(frame.v) && frame.v === 1);
  assert.equal(frame.type, "rsp");
  assert.ok(isStr(frame.req_id) && frame.req_id.length > 0);
  const cmd = frame.cmd;
  assert.ok(isStr(cmd) && cmd.length > 0);
  assert.ok(!REST_FORBIDDEN_COMMANDS.has(cmd), `样本 ${cmd} 不应是 WS 专属命令`);
  assert.equal(frame.ok, false);
  // 数据/错误互斥
  assert.equal("data" in frame, false, "失败信封不得带 data");
  const rawErr = frame.error;
  assert.ok(isObj(rawErr), "失败信封缺 error 对象");
  assert.ok(isStr(rawErr.code) && rawErr.code.length > 0);
  assert.ok(isStr(rawErr.message));

  // SDK 入站帧解析路径（parseFrame → rspErrorPayload）
  const parsed = parseFrame(JSON.stringify(frame));
  assert.ok(parsed && "ok" in parsed, "parseFrame 应解析为 rsp");
  const rsp = parsed as unknown as { req_id: string; cmd: string; ok: boolean; error?: Json };
  assert.equal(rsp.ok, false);
  assert.equal(rsp.req_id, frame.req_id);
  assert.equal(rsp.cmd, cmd);
  assert.ok(rsp.error);
  assert.equal(rsp.error.code, rawErr.code);
  assert.equal(rsp.error.message, rawErr.message);
  const payload = rspErrorPayload(frame);
  assert.equal(payload.code, rawErr.code);
  assert.equal(payload.code, s.expect_code);
  if ("suggestion" in rawErr) {
    assert.ok(isStr(rawErr.suggestion));
    assert.equal(payload.suggestion, rawErr.suggestion);
  }
  const details = payload.details;
  assert.ok(isObj(details), "样本缺 details 对象");
  const expected = new Set(s.expect_details_keys as string[]);
  assert.deepEqual([...expected].sort(), Object.keys(details).sort(), "details 键集合不符");
  assert.ok(jsonTypeOk(details));
  for (const k of Array.isArray(s.expect_details_forbidden) ? (s.expect_details_forbidden as string[]) : []) {
    assert.equal(k in details, false, `出现禁键: ${k}`);
  }
  if ("op" in details) assert.equal(details.op, cmd, "details.op 与样本 cmd 不一致");

  // 错误对象保留原始 payload（不丢失 details/suggestion）
  const err = new CommandError(payload.code, payload.message, cmd, details, payload.suggestion);
  assert.equal(err.code, rawErr.code);
  assert.equal(err.message, rawErr.message);
  assert.deepEqual(err.details, details);
  assert.equal(err.suggestion, payload.suggestion);
  return details;
}

test("R13 fixture 101 cases 自洽：互斥/键集合/值/类型/禁键/req_id+cmd/传输", () => {
  const data = load();
  const cases = data.cases;
  assert.equal(cases.length, 101);
  const ids = cases.map((c) => c.id as string);
  assert.equal(new Set(ids).size, 101);
  const events = cases.filter((c) => c.kind === "event");
  assert.equal(events.length, 3);
  assert.equal(cases.length - events.length, 98);
  const cmds = new Set<string>();
  for (const c of cases) {
    validateCase(c);
    if (c.kind !== "event") cmds.add((c.frame as Json).cmd as string);
  }
  assert.equal(cmds.size, 31);
  const transports = new Set(
    cases.filter((c) => "expect_transport" in c).map((c) => c.expect_transport as string),
  );
  assert.deepEqual([...transports].sort(), ["rest", "ws"]);
});

test("R13 fixture 14 错误 details 样本由 SDK 解析消费并逐项比较", () => {
  const samples = load().rsp_error_details_samples;
  assert.equal(samples.length, 14);
  const codes = new Set<string>();
  for (const s of samples) {
    const details = checkErrorSample(s);
    codes.add(s.expect_code as string);
    if (Array.isArray(s.expect_details_forbidden)) {
      for (const k of s.expect_details_forbidden as string[]) assert.equal(k in details, false);
    }
  }
  for (const code of ["unauthorized", "forbidden", "unreachable", "rate_limited", "subscription_limit"]) {
    assert.ok(codes.has(code), `样本缺错误码 ${code}`);
  }
  assert.ok(samples.some((s) => (s.frame as Json).cmd === "md_subscribe" && s.expect_code === "forbidden"));
});

test("R13 fixture DTO：policy 非 null / pending 可空 / source 三值 / P 五键 / 6 键摘要单独验", () => {
  const byId = new Map(load().cases.map((c) => [c.id as string, c]));
  const ok = byId.get("md-permission-policy-ok")!;
  const values = ok.expect_data_values as Json;
  assert.ok(isObj(values.policy));
  assert.deepEqual(Object.keys(values.policy as Json).sort(), [...MD_PERMISSION_POLICY_KEYS].sort());
  assert.equal(Object.keys(values.policy as Json).length, 5);
  for (const v of Object.values(values.policy as Json)) assert.ok(isInt(v));
  assert.equal(values.pending, null);
  assert.ok((MD_POLICY_SOURCES as readonly string[]).includes(values.source as string));
  assert.ok((ok.expect_data_absent as string[]).includes("qps_burst"));
  assert.deepEqual(
    [...(ok.expect_data_keys_exact as string[])].sort(),
    [
      "policy", "pending", "source", "policy_version", "qps_per_sec", "day",
      "day_used", "day_limit", "subscription_symbol_limit", "used_symbols",
      "last_fetch_ms", "last_fetch_ok", "last_reject_reason",
    ].sort(),
  );
  const filled: Json = {
    policy: values.policy, pending: values.pending, source: values.source,
    policy_version: values.policy_version, qps_per_sec: values.qps_per_sec,
    day: "20261229", day_used: 0, day_limit: values.day_limit,
    subscription_symbol_limit: values.subscription_symbol_limit,
    used_symbols: values.used_symbols, last_fetch_ms: null,
    last_fetch_ok: values.last_fetch_ok, last_reject_reason: values.last_reject_reason,
  };
  parseMdPermissionPolicyView(filled);
  for (const src of MD_POLICY_SOURCES) parseMdPermissionPolicyView({ ...filled, source: src });
  assert.throws(
    () => parseMdPermissionPolicyView({ ...filled, policy: null }),
    (e: unknown) => e instanceof ProtocolError,
  );
  assert.throws(
    () => parseMdPermissionPolicyView({ ...filled, source: "policy_file" }),
    (e: unknown) => e instanceof ProtocolError,
  );

  // 6 键摘要单独验：pointer 精确键与值类型
  assert.equal(MD_PERMISSION_SUMMARY_KEYS.length, 6);
  for (const cid of ["md-status-policy-six-keys", "md-status-no-policy-zero-summary"]) {
    const c = byId.get(cid)!;
    const ptr = (c.expect_pointer_keys_exact as Json)["/md_permission"] as string[];
    assert.deepEqual([...ptr].sort(), [...MD_PERMISSION_SUMMARY_KEYS].sort());
    const summary = (c.expect_data_values as Json).md_permission as Json;
    assert.deepEqual(Object.keys(summary).sort(), [...MD_PERMISSION_SUMMARY_KEYS].sort());
    for (const v of Object.values(summary)) assert.ok(isInt(v));
  }
  const zero = ((byId.get("md-status-no-policy-zero-summary")!.expect_data_values as Json)
    .md_permission as Json);
  for (const v of Object.values(zero)) assert.equal(v, 0);
});

test("R13 负断言红测：删键 / 加禁键 / 换 op / 篡改 HTTP", () => {
  const data = load();
  const scope = data.rsp_error_details_samples.find((s) =>
    s.expect_code === "forbidden" &&
    Array.isArray(s.expect_details_forbidden) &&
    (s.expect_details_forbidden as string[]).includes("kind"))!;
  assert.ok(scope);

  const clone = (v: Json): Json => JSON.parse(JSON.stringify(v)) as Json;

  // 1) 删键
  const deleted = clone(scope);
  const details = (deleted.frame as Json).error as Json;
  const det = details.details as Json;
  const firstKey = (scope.expect_details_keys as string[]).find((k) => k in det)!;
  delete det[firstKey];
  assert.throws(() => checkErrorSample(deleted));

  // 2) 加禁键
  const added = clone(scope);
  const forbiddenKey = (scope.expect_details_forbidden as string[])[0]!;
  (((added.frame as Json).error as Json).details as Json)[forbiddenKey] = 1;
  assert.throws(() => checkErrorSample(added));

  // 3) 换 op（details.op ≠ frame.cmd）
  const swapped = clone(scope);
  const swappedFrame = swapped.frame as Json;
  ((((swappedFrame.error as Json).details) as Json)).op = "md_unsubscribe";
  assert.notEqual(swappedFrame.cmd, "md_unsubscribe");
  assert.throws(() => checkErrorSample(swapped));

  // 4) 篡改 HTTP
  const badCase = clone(
    data.cases.find((c) => c.expect_code === "forbidden" && c.expect_http_status === 403)!,
  );
  assert.ok(badCase);
  badCase.expect_http_status = 200;
  assert.throws(() => validateCase(badCase));
});
