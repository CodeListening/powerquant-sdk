/** 严格 DTO 契约：`get_md_permission_policy` 13 键视图与 6 键用量摘要分验（批 D，只读 fixture）。 */

import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { ProtocolError } from "../src/errors.js";
import {
  MD_PERMISSION_POLICY_KEYS, MD_PERMISSION_SUMMARY_KEYS, MD_POLICY_SOURCES,
  parseMdPermissionPolicyView,
} from "../src/models.js";

type Json = Record<string, unknown>;

const POLICY_KEYS = [
  "policy_version", "qps_per_sec", "daily_limit",
  "subscription_symbol_limit", "effective_at_ms",
] as const;

const VIEW_KEYS = [
  "policy", "pending", "source", "policy_version", "qps_per_sec", "day",
  "day_used", "day_limit", "subscription_symbol_limit", "used_symbols",
  "last_fetch_ms", "last_fetch_ok", "last_reject_reason",
] as const;

const SUMMARY_KEYS = [
  "policy_version", "qps_per_sec", "day_limit", "day_used",
  "subscription_symbol_limit", "used_symbols",
] as const;

function policy(): Json {
  return {
    policy_version: 1, qps_per_sec: 4, daily_limit: 123,
    subscription_symbol_limit: 50, effective_at_ms: 1700000000000,
  };
}

function view(): Json {
  return {
    policy: policy(), pending: null, source: "server",
    policy_version: 1, qps_per_sec: 4, day: "20261229",
    day_used: 0, day_limit: 123, subscription_symbol_limit: 50,
    used_symbols: 2, last_fetch_ms: null, last_fetch_ok: true,
    last_reject_reason: null,
  };
}

function findFixture(): string {
  let dir = dirname(fileURLToPath(import.meta.url));
  for (let i = 0; i < 8; i++) {
    const p = join(dir, "fixtures", "contract", "strategy-api-cases.json");
    if (existsSync(p)) return p;
    const up = dirname(dir);
    if (up === dir) break;
    dir = up;
  }
  throw new Error("fixtures/contract/strategy-api-cases.json not found");
}

test("policy_five_integer_keys: policy/pending 五整数、可空、source 三值与扩展保留", () => {
  assert.deepEqual([...MD_PERMISSION_POLICY_KEYS].sort(), [...POLICY_KEYS].sort());
  const clone = (): Json => {
    const d = view();
    d.pending = policy();
    return structuredClone(d);
  };
  const bad = (mutate: (d: Json) => void, label: string): void => {
    const d = clone();
    mutate(d);
    assert.throws(() => parseMdPermissionPolicyView(d),
      (e: unknown) => e instanceof ProtocolError, label);
  };

  // 正控：三 source / pending 同形或 null
  for (const src of MD_POLICY_SOURCES) {
    const ok = { ...view(), source: src, pending: policy(), last_fetch_ms: 123 };
    assert.equal(parseMdPermissionPolicyView(ok), ok);
  }

  // policy null / 缺键 / 非对象
  bad((d) => { d.policy = null; }, "policy=null");
  bad((d) => { delete d.policy; }, "缺 policy");
  for (const v of ["x", 1, [], true]) {
    bad((d) => { d.policy = v; }, `policy=${String(v)}`);
  }

  // policy / pending 五键逐字段：缺键、错型、布尔、非整数（NaN/Infinity 亦拒）
  for (const k of POLICY_KEYS) {
    for (const field of ["policy", "pending"] as const) {
      bad((d) => { delete (d[field] as Json)[k]; }, `${field} 缺 ${k}`);
      for (const wrong of ["1", null, 1.5, true, false, NaN, Infinity]) {
        bad((d) => { (d[field] as Json)[k] = wrong; }, `${field}.${k}=${String(wrong)}`);
      }
    }
  }
  bad((d) => { delete d.pending; }, "缺 pending");
  for (const v of ["x", 1, [], true]) {
    bad((d) => { d.pending = v; }, `pending=${String(v)}`);
  }

  // 扩展字段保留透传（不做公开五键裁剪）
  const ext = view();
  (ext.policy as Json).qps_burst = 8;
  (ext.policy as Json).future_key = "keep";
  ext.top_extra = { a: 1 };
  const out = parseMdPermissionPolicyView(ext);
  assert.equal((out.policy as unknown as Json).qps_burst, 8);
  assert.equal((out.policy as unknown as Json).future_key, "keep");
  assert.deepEqual((out as unknown as Json).top_extra, { a: 1 });

  // source 非法 / 缺键 / 非字符串
  bad((d) => { delete d.source; }, "缺 source");
  for (const s of ["policy_file", "SERVER", "", null, 1, true, ["server"]]) {
    bad((d) => { d.source = s; }, `source=${String(s)}`);
  }

  // 其余 13 键逐一删键拒绝；整数键拒布尔/非整数
  for (const k of VIEW_KEYS) bad((d) => { delete d[k]; }, `视图缺 ${k}`);
  for (const k of ["policy_version", "qps_per_sec", "day_used", "day_limit",
                   "subscription_symbol_limit", "used_symbols"]) {
    bad((d) => { d[k] = true; }, `${k}=true`);
    bad((d) => { d[k] = 1.5; }, `${k}=1.5`);
  }
  bad((d) => { d.day = 123; }, "day=123");
  bad((d) => { d.last_fetch_ok = 1; }, "last_fetch_ok=1");
  bad((d) => { d.last_fetch_ms = true; }, "last_fetch_ms=true");
  bad((d) => { d.last_reject_reason = 1; }, "last_reject_reason=1");
  assert.throws(() => parseMdPermissionPolicyView(null), ProtocolError);
  assert.throws(() => parseMdPermissionPolicyView([]), ProtocolError);
});

test("policy_five_integer_keys: 6 键用量摘要单独验且不冒充 13 键视图", () => {
  assert.equal(MD_PERMISSION_SUMMARY_KEYS.length, 6);
  assert.deepEqual([...MD_PERMISSION_SUMMARY_KEYS].sort(), [...SUMMARY_KEYS].sort());
  const data = JSON.parse(readFileSync(findFixture(), "utf8")) as { cases: Json[] };
  const ids = data.cases.map((c) => c.id as string);
  assert.equal(new Set(ids).size, ids.length); // 不新增 fixture 用例，既有 101 计数不变
  const byId = new Map(data.cases.map((c) => [c.id as string, c]));

  const values = (byId.get("md-permission-policy-ok")!.expect_data_values as Json);
  parseMdPermissionPolicyView({ ...view(), ...values });

  for (const cid of ["md-status-policy-six-keys", "md-status-no-policy-zero-summary"]) {
    const c = byId.get(cid)!;
    const ptr = (c.expect_pointer_keys_exact as Json)["/md_permission"] as string[];
    assert.deepEqual([...ptr].sort(), [...SUMMARY_KEYS].sort());
    const summary = (c.expect_data_values as Json).md_permission as Json;
    assert.deepEqual(Object.keys(summary).sort(), [...SUMMARY_KEYS].sort());
    for (const v of Object.values(summary)) assert.ok(Number.isInteger(v) && typeof v === "number");
    assert.throws(() => parseMdPermissionPolicyView(summary), ProtocolError);
  }
});
