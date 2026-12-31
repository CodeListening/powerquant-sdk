/** R13 SDK-W4 行为缺口回归（TS 侧）：订阅回滚、hello-only、真实 scope_denied、历史兼容。 */

import test from "node:test";
import assert from "node:assert/strict";

import { PQClient, type PQClientOptions } from "../src/client.js";
import {
  CommandError, GateDeniedError, ProtocolError, PQError, SubscriptionLimitError,
  UnsupportedFeatureError, type Json,
} from "../src/errors.js";
import type { MarketWatch } from "../src/client.js";
import {
  FakeWS, bodyOf, fakeFetch, jsonRsp, okRsp, paramsOf, snapshotRsp,
  type FetchCall,
} from "../fixtures/helpers.js";

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

async function until(pred: () => boolean, timeoutMs = 4000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (pred()) return;
    await sleep(20);
  }
  throw new Error("until 超时");
}

function handler(overrides: Record<string, () => Response> = {}) {
  return (c: FetchCall): Response => {
    if (c.url.includes("/api/v1/funds")) return okRsp({ accounts: [] }, "accounts");
    if (c.url.includes("/api/v1/positions")) return okRsp({ positions: [] }, "positions");
    if (c.url.includes("/api/v1/orders")) return okRsp({ orders: [] }, "orders");
    if (c.url.includes("/api/v1/cmd")) {
      const cmd = String(bodyOf(c).cmd);
      return overrides[cmd] ? overrides[cmd]!() : okRsp({}, cmd);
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

function rejectRsp(c: FetchCall, status: number): Response {
  return jsonRsp({
    v: 1, type: "rsp", req_id: "-", cmd: "auth", ok: false,
    error: { code: status === 401 ? "unauthorized" : "forbidden", message: `HTTP ${status}` },
  }, status);
}

// ------------------------------------------------------------ 手动订阅拒绝后重放

test("R13 手动订阅 Y 被拒：保留原 X 与一致态，重连只发 X，Y 累计 1 次", async () => {
  const sockets: FakeWS[] = [];
  let rejectY = false;
  const factory = (url: string, protocols?: string | string[]): WebSocket => {
    const ws = new FakeWS(url, protocols);
    ws.autoReply = null;
    ws.send = (data: string) => {
      ws.sent.push(data);
      const req = JSON.parse(data) as Json;
      const cmd = String(req.cmd);
      setTimeout(() => {
        if (cmd === "hello") {
          ws.reply({ connected_ms: 1 }, true, "hello");
        } else if (cmd === "subscribe") {
          const params = (req.params ?? {}) as Json;
          const topics = (params.topics ?? []) as string[];
          if (rejectY && topics.includes("trade:*")) {
            ws.emit({
              v: 1, type: "rsp", req_id: req.req_id, cmd: "subscribe", ok: false,
              error: {
                code: "subscription_limit",
                message: "[subscription_limit] 订阅品种数超上限",
                details: {
                  scope: "market_data", policy_version: 3, limit_type: "subscription",
                  limit: 50, used_symbols: 50, requested_new_symbols: 1,
                },
              },
            });
          } else {
            ws.reply({ topics, session: params.session, gap: { advice: "none" } }, true, "subscribe");
          }
        } else {
          ws.reply({}, true, cmd);
        }
      }, 0);
    };
    sockets.push(ws);
    return ws as unknown as WebSocket;
  };
  const { client } = makeClient(snapshotRsp, { webSocketFactory: factory, pingTimeoutMs: 0 });
  await client.connect(["order:*"]);
  assert.equal(client.consistent, true);
  rejectY = true;
  await assert.rejects(
    () => client.subscribe(["trade:*"]),
    (e: unknown) => e instanceof SubscriptionLimitError && e.cmd === "subscribe",
  );
  assert.equal(client.consistent, true);

  // 断线重连：只重发已确认 X
  rejectY = false;
  sockets[0].close();
  await until(() => sockets.length >= 2);
  await until(() => sockets[1].sent.length >= 2);
  const subTopics = (ws: FakeWS) => ws.sent
    .map((s) => JSON.parse(s) as Json)
    .filter((r) => r.cmd === "subscribe")
    .map((r) => (((r.params ?? {}) as Json).topics ?? []) as string[]);
  assert.deepEqual(subTopics(sockets[0]), [["order:*"], ["trade:*"]]);
  assert.deepEqual(subTopics(sockets[1]), [["order:*"]]);
  const allY = [...sockets[0].sent, ...sockets[1].sent]
    .map((s) => JSON.parse(s) as Json)
    .filter((r) => r.cmd === "subscribe" && JSON.stringify(r.params).includes("trade:*"));
  assert.equal(allY.length, 1);
  await client.close();
});

// ------------------------------------------------------------ 空 topics hello-only

test("R13 connect() 空 topics 仅 hello 不建流（对齐 Python；重连同样 hello-only）", async () => {
  const sockets: FakeWS[] = [];
  const factory = (url: string, protocols?: string | string[]): WebSocket => {
    const ws = new FakeWS(url, protocols);
    ws.autoReply = null;
    ws.send = (data: string) => {
      ws.sent.push(data);
      const req = JSON.parse(data) as Json;
      setTimeout(() => {
        if (req.cmd === "hello") ws.reply({ connected_ms: 1 }, true, "hello");
        else ws.reply({}, true, String(req.cmd));
      }, 0);
    };
    sockets.push(ws);
    return ws as unknown as WebSocket;
  };
  const { client } = makeClient(snapshotRsp, { webSocketFactory: factory, pingTimeoutMs: 0 });
  await client.connect();
  assert.equal(sockets.length, 1);
  assert.deepEqual(
    sockets[0].sent.map((s) => (JSON.parse(s) as Json).cmd),
    ["hello"],
  );
  assert.equal(client.consistent, true);
  // 认证可用：identity 已设置
  assert.ok(client.identity && typeof client.identity === "object");
  // 断线重连仍 hello-only
  sockets[0].close();
  await until(() => sockets.length >= 2);
  await until(() => sockets[1].sent.length >= 1);
  assert.deepEqual(
    sockets[1].sent.map((s) => (JSON.parse(s) as Json).cmd),
    ["hello"],
  );
  await client.close();
});

// ------------------------------------------------------------ 真实行情命令 scope_denied

test("R13 真实行情命令 scope_denied 原样对象 + 字段缺失 + 上游拒绝 + 不重放", async () => {
  assert.ok(new GateDeniedError("forbidden", "x") instanceof CommandError);
  const details = {
    reason: "scope_denied", scope: "md:api", channel: "md:pq:default", op: "md_subscribe",
  };
  const m = makeClient(handler({
    md_subscribe: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "md_subscribe", ok: false,
      error: {
        code: "forbidden",
        message: "[scope_denied] 当前账号未开通行情服务（md:api）",
        details, suggestion: "当前账号未开通行情服务，请到 pq-accounts 开通后重试",
      },
    }, 403),
  }));
  try {
    await m.client.ensureMdSubscribed(["600519.SH"], { channel: "md:pq:default" });
    assert.fail("应抛 GateDeniedError");
  } catch (e) {
    // 子类先接（等价 Python except 顺序）
    if (!(e instanceof GateDeniedError)) assert.fail("GateDeniedError 应先于 CommandError 捕获");
    assert.ok(e instanceof CommandError);
    assert.equal(e.code, "forbidden");
    assert.equal(e.reason, "scope_denied");
    assert.deepEqual(e.details, details);
    assert.equal(e.suggestion, "当前账号未开通行情服务，请到 pq-accounts 开通后重试");
  }
  await sleep(80);
  assert.equal(m.calls.filter((c) => bodyOf(c).cmd === "md_subscribe").length, 1);

  // 403 但缺 details/无 reason：不编造字段
  const bare = makeClient(handler({
    md_subscribe: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "md_subscribe", ok: false,
      error: { code: "forbidden", message: "forbidden bare" },
    }, 403),
  }));
  await assert.rejects(
    () => bare.client.ensureMdSubscribed(["600519.SH"], { channel: "md:pq:default" }),
    (e: unknown) => e instanceof GateDeniedError && e.code === "forbidden" &&
      e.reason === null && e.details === null && e.message === "forbidden bare",
  );
  await sleep(80);
  assert.equal(bare.calls.filter((c) => bodyOf(c).cmd === "md_subscribe").length, 1);

  // 上游拒绝（非闸码）保留原始对象为通用 CommandError
  const upstreamDetails = { reason: "rate_limited", limit_type: "qps", limit: 2 };
  const up = makeClient(handler({
    get_bars: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "get_bars", ok: false,
      error: {
        code: "rate_limited", message: "[rate_limited] 行情请求过于频繁",
        details: upstreamDetails, suggestion: "稍后重试",
      },
    }),
  }));
  await assert.rejects(
    () => up.client.getBars("600519.SH", "D1", { channel: "md:pq:default" }),
    (e: unknown) => e instanceof CommandError && !(e instanceof GateDeniedError) &&
      !(e instanceof SubscriptionLimitError) && !(e instanceof UnsupportedFeatureError) &&
      e.code === "rate_limited" &&
      JSON.stringify(e.details) === JSON.stringify(upstreamDetails) &&
      e.suggestion === "稍后重试",
  );
});

test("R13 FakeWS.close 两种关闭保持区分：普通 close() 无码可重连，closeWith(1008) 带码停重连", async () => {
  // close() 无参：普通断开（onclose 无 code）
  const plain = new FakeWS("ws://x/ws");
  let got: { code?: number; reason?: string } | undefined | "unset" = "unset";
  plain.onclose = (ev) => { got = ev; };
  plain.close();
  assert.equal(plain.closed, true);
  assert.ok(!got || typeof got === "object");
  assert.equal((got as { code?: number } | undefined)?.code, undefined);
  // closeWith(1008)：带码（need_login）
  const coded = new FakeWS("ws://x/ws");
  let codedEv: { code?: number; reason?: string } | undefined;
  coded.onclose = (ev) => { codedEv = ev; };
  coded.closeWith(1008, "need_login");
  assert.equal(codedEv?.code, 1008);
  assert.equal(codedEv?.reason, "need_login");

  // 真实行为：普通 close 触发重连；1008 停止重连
  const sockets: FakeWS[] = [];
  const factory = (url: string, protocols?: string | string[]): WebSocket => {
    const ws = new FakeWS(url, protocols);
    ws.autoReply = null;
    ws.send = (data: string) => {
      ws.sent.push(data);
      const req = JSON.parse(data) as Json;
      setTimeout(() => {
        if (req.cmd === "hello") ws.reply({ connected_ms: 1 }, true, "hello");
        else ws.reply({}, true, String(req.cmd));
      }, 0);
    };
    sockets.push(ws);
    return ws as unknown as WebSocket;
  };
  const { client } = makeClient(snapshotRsp, { webSocketFactory: factory, pingTimeoutMs: 0 });
  await client.connect();
  sockets[0].close();
  await until(() => sockets.length >= 2);
  sockets[1].closeWith(1008, "need_login");
  assert.equal(client.lastGateError?.reason, "need_login");
  await sleep(800);
  assert.equal(sockets.length, 2);
  await client.close();
});

// ------------------------------------------------------------ 握手探活边界（TS 限制）

test("R13 TS 握手不可读 + 探活无 401/403：不归闸、无法识别所有握手失败（交调用方/断线重连）", async () => {
  const sockets: FakeWS[] = [];
  const { client } = makeClient(
    (c: FetchCall): Response => {
      if (c.url.includes("/api/v1/status")) return rejectRsp(c, 500);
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
  await assert.rejects(() => client.connect(["order:*"]), (e: unknown) => {
    return e instanceof CommandError && !(e instanceof GateDeniedError) &&
      (e as CommandError).code === "unreachable";
  });
  await sleep(200);
  // TS 初始 connect 失败交调用方处置（自动重连只在已建连接断开后）；探活未判 401/403 即普通失败
  assert.equal(sockets.length, 1);
  assert.equal(client.lastGateError, null);
  await client.close();
});

// ------------------------------------------------------------ 历史与兼容

test("R13 getBars 长 id 通道 + remote_error 对象嵌套 details + 未知 meta 透传 + 同桶 final", async () => {
  const finalBar = {
    ts: 1765500000000, open: 1, high: 2, low: 0.5, close: 1.5,
    volume: 100, amount: 150, open_interest: null, channel: "md:stock-local1:default",
  };
  const remoteError = {
    code: "timeout", message: "上游超时",
    details: { nested: { kind: "x", ids: [1, 2] } },
  };
  const meta = {
    source: "server", actual_begin_ts: 1765500000000, actual_end_ts: 1765500000000,
    gaps: [], remote: null, loading: false, partial: true,
    remote_error: remoteError, note: "回源失败：缺口如实保留",
    schema_v9_unknown: { flag: true, rows: [{ k: 1 }] },
  };
  const m = makeClient(handler({
    get_bars: () => okRsp({
      symbol: "600519.SH", period: "D1",
      actual_begin_ts: 1765500000000, actual_end_ts: 1765500000000,
      ts_convention: "end", bars: [finalBar], meta,
    }, "get_bars"),
  }));
  const data = await m.client.getBars("600519.SH", "D1", { channel: "md:stock-local1:default" });
  const call = m.calls.find((c) => bodyOf(c).cmd === "get_bars")!;
  assert.deepEqual(paramsOf(call), {
    symbol: "600519.SH", period: "D1", channel: "md:stock-local1:default",
  });
  assert.equal("include_forming" in paramsOf(call), false);
  assert.deepEqual(data.bars, [finalBar]);
  assert.equal("forming" in (data.meta as Json), false);
  assert.deepEqual((data.meta as Json).remote_error, remoteError);
  assert.deepEqual(
    (((data.meta as Json).remote_error as Json).details as Json).nested,
    { kind: "x", ids: [1, 2] },
  );
  assert.deepEqual((data.meta as Json).schema_v9_unknown, { flag: true, rows: [{ k: 1 }] });
  m.client.close();
});

test("R13 getBars no_data / loading / upstream_error 三分支原对象透出", async () => {
  const ch = "md:stock-local1:default";
  // no_data
  const nd = makeClient(handler({
    get_bars: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "get_bars", ok: false,
      error: {
        code: "empty", message: "区间内无 bar（上游无行情数据，合法零行列表）",
        details: {
          symbol: "600519.SH", period: "D1", begin_date: null, end_date: null,
          limit: null, channel: ch, op: "get_bars", reason: "no_data",
        },
      },
    }),
  }));
  await assert.rejects(
    () => nd.client.getBars("600519.SH", "D1", { channel: ch }),
    (e: unknown) => e instanceof CommandError && e.code === "empty" &&
      (e.details as Json).reason === "no_data" && (e.details as Json).channel === ch,
  );
  nd.client.close();

  // loading
  const loadingDetails = {
    symbol: "600519.SH", period: "D1", begin_date: null, end_date: null, limit: null,
    channel: ch, op: "get_bars", reason: "loading", loading: true, partial: true,
    note: "后台拉取中",
  };
  const ld = makeClient(handler({
    get_bars: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "get_bars", ok: false,
      error: {
        code: "timeout", message: `历史数据加载中（通道 ${ch} 后台拉取在途），请稍后重试`,
        details: loadingDetails,
      },
    }),
  }));
  await assert.rejects(
    () => ld.client.getBars("600519.SH", "D1", { channel: ch }),
    (e: unknown) => e instanceof CommandError && e.code === "timeout" &&
      JSON.stringify(e.details) === JSON.stringify(loadingDetails) &&
      (e.details as Json).reason === "loading",
  );
  ld.client.close();

  // upstream_error（嵌套 upstream_details 对象）
  const upstreamDetails = {
    symbol: "600519.SH", period: "D1", begin_date: null, end_date: null, limit: null,
    channel: ch, op: "get_bars", reason: "upstream_error",
    upstream_code: "unreachable", upstream_error: "连接断开，对端重置",
    note: "回源失败：缺口如实保留",
    upstream_details: { nested: { detail_code: "eof", level: 2 } },
  };
  const up = makeClient(handler({
    get_bars: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "get_bars", ok: false,
      error: {
        code: "unreachable", message: `历史回源失败（通道 ${ch}）：连接断开，对端重置`,
        details: upstreamDetails,
      },
    }),
  }));
  await assert.rejects(
    () => up.client.getBars("600519.SH", "D1", { channel: ch }),
    (e: unknown) => e instanceof CommandError && e.code === "unreachable" &&
      JSON.stringify(e.details) === JSON.stringify(upstreamDetails) &&
      (((e.details as Json).upstream_details as Json).nested as Json).detail_code === "eof",
  );
  up.client.close();
});

test("R13 新 SDK → 旧桌面（模拟）：缺新 meta / 缺策略命令 / 未知码兜底 / 信封 v 拒绝 / 空授权", async () => {
  // 1) 旧响应缺新 meta：原样返回不伪造
  const oldMeta = {
    source: "memory", actual_begin_ts: 1765500000000,
    actual_end_ts: 1765500000000, gaps: [], remote: null,
  };
  const m1 = makeClient(handler({
    get_bars: () => okRsp({
      symbol: "600519.SH", period: "D1",
      actual_begin_ts: 1765500000000, actual_end_ts: 1765500000000,
      ts_convention: "end", bars: [{ ts: 1765500000000, close: 1.5 }], meta: oldMeta,
    }, "get_bars"),
  }));
  const old = await m1.client.getBars("600519.SH", "D1", { channel: "md:stock1:default" });
  assert.deepEqual(old.meta, oldMeta);
  for (const absent of ["loading", "partial", "remote_error", "note", "forming"]) {
    assert.equal(absent in (old.meta as Json), false);
  }
  m1.client.close();

  // 2) 旧桌面缺策略命令：malformed 未知命令原样透传，拒绝后不重发
  const m2 = makeClient(handler({
    get_md_permission_policy: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "get_md_permission_policy", ok: false,
      error: { code: "malformed", message: "未知命令 get_md_permission_policy" },
    }),
  }));
  await assert.rejects(
    () => m2.client.getMdPermissionPolicy(),
    (e: unknown) => e instanceof CommandError && !(e instanceof UnsupportedFeatureError) &&
      e.code === "malformed" && e.message.includes("未知命令"),
  );
  await sleep(80);
  assert.equal(m2.calls.filter((c) => bodyOf(c).cmd === "get_md_permission_policy").length, 1);
  m2.client.close();

  // 3) 未知错误码兜底：保留原码的通用 CommandError
  const m3 = makeClient(handler({
    get_bars: () => jsonRsp({
      v: 1, type: "rsp", req_id: "", cmd: "get_bars", ok: false,
      error: { code: "future_gate_v9", message: "未来错误码", details: { x: 1 } },
    }),
  }));
  await assert.rejects(
    () => m3.client.getBars("600519.SH", "D1", { channel: "md:stock1:default" }),
    (e: unknown) => e instanceof CommandError &&
      !(e instanceof UnsupportedFeatureError) && !(e instanceof SubscriptionLimitError) &&
      !(e instanceof ProtocolError) && e.constructor === CommandError &&
      e.code === "future_gate_v9" && JSON.stringify(e.details) === JSON.stringify({ x: 1 }),
  );
  m3.client.close();

  // 4) 信封 v 错误拒绝（fail-closed）且拒绝后不重发
  const m4 = makeClient(handler({
    get_md_permission_policy: () => jsonRsp({
      v: 2, type: "rsp", req_id: "", cmd: "get_md_permission_policy", ok: true, data: {},
    }),
  }));
  await assert.rejects(
    () => m4.client.getMdPermissionPolicy(),
    (e: unknown) => e instanceof CommandError && e.code === "malformed" &&
      e.message.includes("v=1"),
  );
  await sleep(80);
  assert.equal(m4.calls.filter((c) => bodyOf(c).cmd === "get_md_permission_policy").length, 1);
  m4.client.close();

  // 5) 空授权升级：discover 合法空表原样保留
  const emptyAuth = {
    count: 0, channels: [], accounts: [],
    permissions: {
      permission: "readonly", local_session: true, visible_scopes: [], accounts_visible: true,
    },
  };
  const m5 = makeClient((c: FetchCall): Response => {
    if (c.url.includes("/api/v1/discover")) return okRsp(emptyAuth, "discover");
    return snapshotRsp(c);
  });
  const disc = await m5.client.discover();
  assert.deepEqual(disc.accounts, []);
  assert.deepEqual(disc.channels, []);
  assert.deepEqual(disc.permissions, emptyAuth.permissions);
  m5.client.close();
});

test("R13 PQError 基线保留", () => {
  assert.ok(new ProtocolError("bad") instanceof CommandError);
  assert.ok(new GateDeniedError("forbidden", "x") instanceof CommandError);
  assert.ok(new PQError("x") instanceof Error);
});

// ------------------------------------------------------------ R13sdk-TS1 新增确定性补证

async function flushMicrotasks(turns = 30): Promise<void> {
  for (let i = 0; i < turns; i += 1) await Promise.resolve();
}

function installFakeTimers() {
  const origSet = globalThis.setTimeout;
  const origClear = globalThis.clearTimeout;
  let now = 0;
  let seq = 1;
  const timers = new Map<number, { at: number; fn: () => void }>();
  globalThis.setTimeout = ((cb: (...a: unknown[]) => void, ms = 0, ...args: unknown[]) => {
    const id = seq++;
    timers.set(id, { at: now + Number(ms), fn: () => cb(...args) });
    return id as unknown as ReturnType<typeof setTimeout>;
  }) as typeof setTimeout;
  globalThis.clearTimeout = ((id: unknown) => { timers.delete(Number(id)); }) as typeof clearTimeout;
  return {
    tick(ms: number) {
      const end = now + ms;
      for (;;) {
        let nextId: number | null = null;
        let nextAt = Infinity;
        for (const [id, t] of timers) {
          if (t.at <= end && t.at < nextAt) { nextAt = t.at; nextId = id; }
        }
        if (nextId === null) break;
        const t = timers.get(nextId)!;
        timers.delete(nextId);
        now = t.at;
        t.fn();
      }
      now = end;
    },
    restore() {
      globalThis.setTimeout = origSet;
      globalThis.clearTimeout = origClear;
    },
  };
}

function evFrame(topic: string, seq: number, data: Json = {}, replay = false): Json {
  return { v: 1, type: "event", topic, ts: 1765500000000 + seq, seq, data, replay };
}

function ctrlFrame(code: string, channel: string, opts: { seq?: number; replay?: boolean; dataChannel?: string } = {}): Json {
  return evFrame(`hq.channel:${channel}`, opts.seq ?? 0, {
    code, channel: opts.dataChannel ?? channel,
  }, opts.replay ?? true);
}

/** ack 同步建补发状态再读下一帧（同步 burst 贴邻帧）；慢读+live 与补发未满见 live 保守校准。 */
test("ack_before_replay_and_live", async () => {
  // 1) connect 重订阅 burst：ack 后同一同步调用栈内紧跟 2 补发 + 1 实时，中间夹 ping/hq 控制帧
  const sockets: FakeWS[] = [];
  let burstOnSubscribe = false;
  const seen: Array<[number, boolean]> = [];
  const { client, calls } = makeClient(handler(), {
    pingTimeoutMs: 0,
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = null;
      ws.send = (data: string) => {
        ws.sent.push(data);
        const req = JSON.parse(data) as Json;
        const cmd = String(req.cmd);
        if (cmd === "hello") { ws.reply({ connected_ms: 1 }, true, "hello"); return; }
        if (cmd === "subscribe" && burstOnSubscribe) {
          const params = (req.params ?? {}) as Json;
          ws.emit({
            v: 1, type: "rsp", req_id: req.req_id, cmd: "subscribe", ok: true,
            data: { topics: params.topics, gap: { advice: "replay", replayed: 2 } },
          });
          // ack 刚交付即同步贴邻：若靠 Promise 后建 gap，下面 4 帧会在 _replayRemaining 建立前读完
          ws.emit({ v: 1, type: "rsp", req_id: "-", cmd: "ping", data: { hb: true } });
          // 非直投 hq.channel 帧（replay=false 但 topic 属控制前缀）：不占补发计数、不触发 replay-short
          ws.emit(ctrlFrame("channel_stopped", "ctp", { replay: false }));
          ws.emit(evFrame("order:x", 11, { i: 11 }, true));
          ws.emit(evFrame("order:x", 12, { i: 12 }, true));
          ws.emit(evFrame("order:x", 13, { i: 13 }, false));
          return;
        }
        if (cmd === "subscribe") {
          const params = (req.params ?? {}) as Json;
          ws.reply({ topics: params.topics, gap: { advice: "none" } }, true, "subscribe");
          return;
        }
        ws.reply({}, true, cmd);
      };
      sockets.push(ws);
      return ws as unknown as WebSocket;
    },
  });
  client.addEventHandler((ev) => { seen.push([ev.seq, ev.replay === true]); });
  await client.connect(["order:*"]);
  assert.equal(client.consistent, true);

  // 2) 手动 subscribe：ack 帧处理返回的同一同步时刻（不 await），gap/_replayRemaining 已建好
  burstOnSubscribe = true;
  const subDone = client.subscribe(["order:*"]);
  // 上面 ws.send 同步回了 ack + 贴邻 burst：补发必须已消费完且不误转 replay-short
  await subDone;
  assert.deepEqual(seen, [[11, true], [12, true], [13, false]]);
  assert.equal(client.consistent, true, "burst 内补发计数应已耗尽并恢复一致");
  assert.equal(client.lastSeq, 13);
  assert.equal(calls.filter((c) => c.url.includes("/api/v1/funds")).length, 0, "不得触发 replay-short 校准");

  // 3) ack 后尚未见补发帧的同一同步时刻：_replayRemaining 已同步建立（consistent 立即转 false）
  burstOnSubscribe = false;
  let holdGap: Json = { advice: "replay", replayed: 2 };
  const ws0 = sockets[0];
  const oldSend = ws0.send;
  ws0.send = (data: string) => {
    const req = JSON.parse(data) as Json;
    if (req.cmd === "subscribe") {
      ws0.sent.push(data);
      const params = (req.params ?? {}) as Json;
      ws0.reply({ topics: params.topics, gap: holdGap }, true, "subscribe");
      return;
    }
    oldSend(data);
  };
  ws0.emit(evFrame("order:x", 13, { reset: 1 }, false)); // 对齐 lastSeq
  const p2 = client.subscribe(["order:*"]);
  // 同步检查：onAck 内 _setConsistent(false) 与 _replayRemaining=2 已在 subscribe() 返回前生效
  assert.equal(client.consistent, false, "ack 到达同步时刻即须置不一致并建好补发计数");
  ws0.emit(evFrame("order:x", 14, {}, true));
  assert.equal(client.consistent, false, "1/2 补发未完成仍不一致");
  ws0.emit(evFrame("order:x", 15, {}, true));
  assert.equal(client.consistent, true, "第 2 条补发同步收满即一致");
  await p2;
  assert.deepEqual(seen.slice(-2), [[14, true], [15, true]]);
  await client.close();

  // 4) 慢读 + live（补发内慢消费不丢帧）+ 补发未满先到 live → replay-short 保守校准
  let releaseSlow!: () => void;
  const slowGate = new Promise<void>((r) => { releaseSlow = r; });
  const slowSeen: number[] = [];
  const c2Sockets: FakeWS[] = [];
  const { client: c2, calls: calls2 } = makeClient(handler(), {
    pingTimeoutMs: 0,
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd: string) => {
        if (cmd === "hello") return { connected_ms: 1 };
        if (cmd === "subscribe") return { gap: { advice: "replay", replayed: 2 } };
        return {};
      };
      c2Sockets.push(ws);
      return ws as unknown as WebSocket;
    },
  });
  let blockFirst = true;
  let handledCount = 0;
  c2.addEventHandler(async (ev) => {
    slowSeen.push(ev.seq); // 回调按帧序同步进入
    if (blockFirst) { blockFirst = false; await slowGate; }
    handledCount += 1;
  });
  await c2.connect(["order:*"]);
  assert.equal(c2.consistent, false);
  const active = c2Sockets[0];
  active.emit(evFrame("order:x", 20, {}, true));
  active.emit(evFrame("order:x", 21, {}, false)); // 慢读期间补发窗口内见 live → replay-short
  assert.deepEqual(slowSeen, [20, 21], "慢读未消费完首帧时后续帧仍按序进入回调");
  await flushMicrotasks();
  releaseSlow();
  await flushMicrotasks();
  assert.equal(handledCount, 2, "慢读回调最终全部完成不丢帧");
  assert.equal(c2.consistent, true, "replay-short 保守快照校准后恢复一致");
  assert.equal(calls2.filter((c) => c.url.includes("/api/v1/funds")).length, 1, "replay-short 恰触发一次快照校准");
  await c2.close();
});

/** 合法控制帧匹配已确认源才生效；裸/短/长/旧别名正控，异label/无源/拒换源/坏形状负控且随后业务帧证明消费。 */
test("control_before_market_filter", async () => {
  const { channelSourceKey } = await import("../src/protocol.js");
  assert.equal(channelSourceKey("constructor"), "constructor");
  assert.equal(channelSourceKey("toString"), "toString");
  assert.equal(channelSourceKey("hasOwnProperty"), "hasOwnProperty");
  assert.equal(channelSourceKey("md:md:ctp:default"), "md:ctp:default");
  assert.equal(channelSourceKey("md: ctp:default"), "md:ctp:default");
  const origConnect = PQClient.prototype.connect;
  const marketChildren: PQClient[] = [];
  PQClient.prototype.connect = function (this: PQClient, ...args: Parameters<PQClient["connect"]>) {
    if ((this as unknown as { _marketOnly?: boolean })._marketOnly) marketChildren.push(this);
    return origConnect.apply(this, args);
  };
  const sockets: FakeWS[] = [];
  try {
    const { client, calls } = makeClient(handler(), {
      pingTimeoutMs: 0,
      webSocketFactory(url, protocols) {
        const ws = new FakeWS(url, protocols);
        ws.autoReply = (cmd) => (cmd === "hello" ? { connected_ms: 1 } : { gap: { advice: "none" } });
        sockets.push(ws);
        return ws as unknown as WebSocket;
      },
    });
    const mainEvents: number[] = [];
    client.addEventHandler((ev) => { mainEvents.push(ev.seq); });
    await client.connect(["fut.tick:*"], null, "md:ctp:default");
    const stockEvents: number[] = [];
    const stock: MarketWatch = await client.watchMarket(["stock.tick:*"], (ev) => { stockEvents.push(ev.seq); }, "md:qmt:default");
    assert.equal(marketChildren.length, 1);
    const child = marketChildren[0];
    const mainWs = sockets[0];
    const stockWs = sockets[1];
    assert.notEqual(mainWs, stockWs);
    const restBefore = calls.filter((c) => c.url.includes("/api/v1/funds")).length;

    // 行情子连接：裸 stock4、短 md:stock4:default、长 qmt 别名正控，异 label 负控
    stockWs.emit(ctrlFrame("channel_stopped", "stock4", { dataChannel: "qmt" }));
    assert.equal(child.silent, true);
    stockWs.emit(evFrame("stock.tick:600519", 11));
    assert.deepEqual(stockEvents, [11]);
    assert.equal(stock.lastSeq, 11);
    assert.equal(stock.gapCount, 0);

    stockWs.emit(ctrlFrame("channel_resumed", "md:stock4:default", { dataChannel: "qmt" }));
    assert.equal(child.silent, false, "行情子连接 channel_resumed 立即解 silent");
    assert.equal(stock.gapCount, 0, "行情恢复不增 gapCount");
    stockWs.emit(evFrame("stock.tick:600519", 12));
    assert.deepEqual(stockEvents, [11, 12]);
    assert.equal(stock.lastSeq, 12);
    assert.equal(calls.filter((c) => c.url.includes("/api/v1/funds")).length, restBefore, "行情恢复不校准账户");

    stockWs.emit(ctrlFrame("channel_stopped", "stock4:other", { dataChannel: "qmt:other" }));
    stockWs.emit(evFrame("stock.tick:600519", 13));
    assert.deepEqual(stockEvents, [11, 12, 13], "异 label 控制零效果且已消费");
    assert.equal(child.silent, false);

    // 主连接无确认源时（先验证拒换源/退空外，另建 order-only 客户端测无源）
    const { client: noSrc } = makeClient(handler(), {
      pingTimeoutMs: 0,
      webSocketFactory(url, protocols) {
        const ws = new FakeWS(url, protocols);
        // 异常 ack 额外塞入 channel：仅订单订阅也不得据此生成确认源
        ws.autoReply = (cmd) => (cmd === "hello" ? { connected_ms: 1 } : { gap: { advice: "none" }, channel: "md:ctp:default" });
        return ws as unknown as WebSocket;
      },
    });
    const noSrcEvents: number[] = [];
    noSrc.addEventHandler((ev) => { noSrcEvents.push(ev.seq); });
    await noSrc.connect(["order:*"]);
    const noSrcWs = (noSrc as unknown as { _ws: FakeWS })._ws;
    assert.equal((noSrc as unknown as { _confirmedChannelKey: string | null })._confirmedChannelKey, null);
    noSrcWs.emit(ctrlFrame("channel_stopped", "ctp"));
    noSrcWs.emit(evFrame("order:boot", 7));
    assert.deepEqual(noSrcEvents, [7], "仅订单主题无已确认源（含异常 ack 塞 channel）：控制零效果且已消费");
    assert.equal(noSrc.silent, false);
    await noSrc.close();

    // 主连接：裸 ctp、长 md:ctp:default、旧别名 ctp-default 正控
    mainWs.emit(ctrlFrame("channel_stopped", "ctp"));
    assert.equal(client.silent, true);
    mainWs.emit(ctrlFrame("channel_resumed", "md:ctp:default", { dataChannel: "ctp-default" }));
    await until(() => !client.silent && client.consistent);

    const noSeq: Json = { ...ctrlFrame("channel_stopped", "ctp") };
    delete noSeq.seq;
    for (const bad of [
      noSeq,
      { ...ctrlFrame("channel_stopped", "ctp"), seq: "0" },
      { ...ctrlFrame("channel_stopped", "ctp"), seq: false },
      { ...ctrlFrame("channel_stopped", "ctp"), seq: 999 },
      { ...ctrlFrame("channel_stopped", "ctp"), replay: 1 },
      { ...ctrlFrame("channel_stopped", "ctp"), replay: "true" },
      ctrlFrame("channel_stopped", "ctp", { replay: false }),
      ctrlFrame("channel_stopped", "ctp", { dataChannel: "other" }),
      ctrlFrame("channel_stopped", "ctp", { dataChannel: "md:qmt:default" }),
      ctrlFrame("channel_stopped", "qmt"),
      { ...ctrlFrame("channel_stopped", "ctp"), data: [] },
      ctrlFrame("bogus_code", "ctp"),
      ctrlFrame("channel_stopped", "", { dataChannel: "" }),
      ctrlFrame("channel_stopped", "md:md:ctp:default"),
      ctrlFrame("channel_stopped", "ctp", { dataChannel: "md:md:ctp:default" }),
      ctrlFrame("channel_stopped", "md:md:ctp:default", { dataChannel: "ctp" }),
      ctrlFrame("channel_stopped", "constructor", { dataChannel: "md:constructor:default" }),
    ]) {
      mainWs.emit(bad);
    }
    mainWs.emit(evFrame("fut.tick:rb2705.SHFE", 50));
    assert.deepEqual(mainEvents, [50], "hq.channel:* 非法帧不进回调且已消费");
    assert.equal(client.lastSeq, 50, "非法控制帧不占 lastSeq");
    assert.equal(client.silent, false);
    assert.equal(client.consistent, true);

    // 拒换源：订阅 qmt 被拒后保留 ctp 确认源
    const baseSend = mainWs.send.bind(mainWs);
    mainWs.send = (data: string) => {
      const req = JSON.parse(data) as Json;
      if (req.cmd === "subscribe" && (req.params as Json).channel === "md:qmt:default") {
        mainWs.sent.push(data);
        queueMicrotask(() => mainWs.emit({ v: 1, type: "rsp", req_id: req.req_id, cmd: "subscribe", ok: false, error: { code: "forbidden", message: "denied" } }));
        return;
      }
      baseSend(data);
    };
    await assert.rejects(() => client.subscribe(["stock.tick:*"], null, "md:qmt:default"), CommandError);
    mainWs.emit(ctrlFrame("channel_stopped", "qmt"));
    mainWs.emit(evFrame("fut.tick:rb2705.SHFE", 51));
    assert.deepEqual(mainEvents, [50, 51]);
    assert.equal(client.silent, false);

    mainWs.emit(ctrlFrame("channel_stopped", "md:ctp:default"));
    assert.equal(client.silent, true);
    mainWs.emit(ctrlFrame("channel_resumed", "ctp"));
    await until(() => !client.silent && client.consistent);

    // 退空清确认
    mainWs.send = (data: string) => {
      const req = JSON.parse(data) as Json;
      mainWs.sent.push(data);
      if (req.cmd === "unsubscribe") {
        queueMicrotask(() => mainWs.emit({ v: 1, type: "rsp", req_id: req.req_id, cmd: "unsubscribe", ok: true, data: { topics: [] } }));
      } else {
        baseSend(data);
      }
    };
    await client.unsubscribe();
    mainWs.emit(ctrlFrame("channel_stopped", "ctp"));
    mainWs.emit(evFrame("fut.tick:rb2705.SHFE", 52));
    assert.deepEqual(mainEvents, [50, 51, 52]);
    assert.equal(client.silent, false);
    await client.close();
  } finally {
    PQClient.prototype.connect = origConnect;
  }
});

/** ack 校准慢 REST/回调阻塞时帧泵不堵：超时与 1008 各先赢一次，只结清一次、pending 零、迟到零回写。 */
test("ack_calibration_timeout_or_1008_keeps_frame_pump", async () => {
  // A. 超时先赢（短 requestTimeoutMs），同 socket 后续帧/心跳/新请求照常，迟到校准零状态回写
  let blockFundsA = false;
  let useFullGapA = false;
  let releaseFundsA!: () => void;
  let fundsEnteredA!: () => void;
  const enteredA = new Promise<void>((r) => { fundsEnteredA = r; });
  const gateA = new Promise<void>((r) => { releaseFundsA = r; });
  const socketsA: FakeWS[] = [];
  const seenA: number[] = [];
  let resyncsA = 0;
  const { client: c1 } = makeClient(async (c) => {
    if (c.url.includes("/api/v1/funds") && blockFundsA) {
      fundsEnteredA();
      await gateA;
    }
    return handler()(c);
  }, {
    pingTimeoutMs: 0,
    requestTimeoutMs: 120,
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd) => {
        if (cmd === "hello") return { connected_ms: 1 };
        if (cmd === "subscribe") return useFullGapA ? { gap: { advice: "full_resync" } } : { gap: { advice: "none" } };
        if (cmd === "ping") return { pong: true };
        return {};
      };
      socketsA.push(ws);
      return ws as unknown as WebSocket;
    },
  });
  c1.addEventHandler((ev) => { seenA.push(ev.seq); });
  c1.addResyncHandler(() => { resyncsA += 1; });
  await c1.connect(["order:*"]);
  const wsA = socketsA[0];
  blockFundsA = true;
  useFullGapA = true;
  let settledA = 0;
  const subA = c1.subscribe(["order:*"]).then(() => "resolved", (e: unknown) => { settledA += 1; return e; });
  await enteredA;
  assert.equal((c1 as unknown as { _pending: Map<string, unknown> })._pending.size, 1, "校准未完 pending 保留");

  // 校准阻塞中帧泵仍处理业务帧与新请求（ping）
  wsA.emit(evFrame("order:x", 901));
  assert.deepEqual(seenA, [901], "校准阻塞不得堵帧泵");
  const pongA = await (c1 as unknown as { wsRequest: (cmd: string, p: Json) => Promise<Json> }).wsRequest("ping", {});
  assert.equal(pongA.pong, true);

  const errA = await subA;
  assert.ok(errA instanceof CommandError && errA.code === "timeout", `预期超时先赢: ${String(errA)}`);
  assert.equal(settledA, 1);
  assert.equal((c1 as unknown as { _pending: Map<string, unknown> })._pending.size, 0);
  assert.equal(c1.consistent, false);
  releaseFundsA();
  await sleep(50);
  assert.equal(c1.consistent, false, "超时后迟到校准不得写回一致态");
  assert.equal(resyncsA, 0, "超时后迟到校准不得触发 resync 回调");

  blockFundsA = false;
  useFullGapA = false;
  wsA.emit(evFrame("order:x", 902));
  assert.deepEqual(seenA, [901, 902]);
  assert.equal(socketsA.length, 1, "超时后未重连同一 socket");
  await c1.subscribe(["order:*"]);
  await c1.close();

  // B. 1008 先赢（长 requestTimeoutMs）：立即 GateDenied 结清一次、pending 零、迟到忽略、旧帧不进回调
  let blockFundsB = false;
  let useFullGapB = false;
  let releaseFundsB!: () => void;
  let fundsEnteredB!: () => void;
  const enteredB = new Promise<void>((r) => { fundsEnteredB = r; });
  const gateB = new Promise<void>((r) => { releaseFundsB = r; });
  const socketsB: FakeWS[] = [];
  const seenB: number[] = [];
  const { client: c2 } = makeClient(async (c) => {
    if (c.url.includes("/api/v1/funds") && blockFundsB) {
      fundsEnteredB();
      await gateB;
    }
    return handler()(c);
  }, {
    pingTimeoutMs: 0,
    requestTimeoutMs: 5000,
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd) => {
        if (cmd === "hello") return { connected_ms: 1 };
        if (cmd === "subscribe") return useFullGapB ? { gap: { advice: "full_resync" } } : { gap: { advice: "none" } };
        return {};
      };
      socketsB.push(ws);
      return ws as unknown as WebSocket;
    },
  });
  c2.addEventHandler((ev) => { seenB.push(ev.seq); });
  await c2.connect(["order:*"]);
  const wsB = socketsB[0];
  blockFundsB = true;
  useFullGapB = true;
  let settledB = 0;
  const t0 = Date.now();
  const subB = c2.subscribe(["order:*"]).then(() => "resolved", (e: unknown) => { settledB += 1; return e; });
  await enteredB;
  wsB.closeWith(1008, "need_login");
  const errB = await subB;
  assert.ok(errB instanceof GateDeniedError && errB.code === "unauthorized", `1008 须先于超时结清: ${String(errB)}`);
  assert.ok(Date.now() - t0 < 1500, "1008 不得等满 5s 请求超时");
  assert.equal(settledB, 1);
  assert.equal((c2 as unknown as { _pending: Map<string, unknown> })._pending.size, 0);
  assert.equal(c2.lastGateError?.code, "unauthorized");
  releaseFundsB();
  await sleep(60);
  wsB.emit(evFrame("order:x", 999)); // 1008 后旧 socket 帧不得进回调
  await flushMicrotasks();
  assert.deepEqual(seenB, [], "1008 后旧帧不进回调");
  assert.equal(settledB, 1, "promise 只结清一次");
  assert.equal(c2.consistent, false, "1008 后迟到校准零状态回写");
  await c2.close();
});

test("ack_loser_skips_remaining_resync_handlers", async () => {
  // A. 1008：第一回调阻塞期间 1008 → 该次校准 3 路 signal 全 abort、无关在途 REST 未 abort，释放后第二回调零次、状态无旧写、promise 只结清一次
  const socketsA: FakeWS[] = [];
  const calSignals: Array<AbortSignal | null | undefined> = [];
  let blockH1A = true;
  let releaseH1A!: () => void;
  const gateH1A = new Promise<void>((r) => { releaseH1A = r; });
  let h1A = 0;
  let h2A = 0;
  const unrelated: { signal?: AbortSignal | null } = {};
  let releaseUnrelated!: () => void;
  const gateUnrelated = new Promise<void>((r) => { releaseUnrelated = r; });

  const { client: cA } = makeClient(async (c) => {
    if (c.url.includes("account=u1")) {
      unrelated.signal = c.init.signal;
      await gateUnrelated;
      return okRsp({ accounts: [] }, "funds");
    }
    return handler()(c);
  }, {
    pingTimeoutMs: 0,
    requestTimeoutMs: 5000,
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd) => {
        if (cmd === "hello") return { connected_ms: 1 };
        if (cmd === "subscribe") return { gap: { advice: (cA as unknown as { _gapNext?: string })._gapNext ?? "none" } };
        return {};
      };
      socketsA.push(ws);
      return ws as unknown as WebSocket;
    },
  });
  const origGetRawA = (cA as unknown as { _restGetRaw: (p: string, q?: Record<string, string | number | boolean | null | undefined>, s?: AbortSignal) => Promise<Json> })._restGetRaw.bind(cA);
  (cA as unknown as { _restGetRaw: unknown })._restGetRaw = (
    p: string, q?: Record<string, string | number | boolean | null | undefined>, s?: AbortSignal,
  ) => { if (s) calSignals.push(s); return origGetRawA(p, q, s); };
  (cA as unknown as { _gapNext: string })._gapNext = "none";
  cA.addResyncHandler(async () => { h1A += 1; if (blockH1A) await gateH1A; });
  cA.addResyncHandler(() => { h2A += 1; });
  await cA.connect(["order:*"]);
  calSignals.length = 0; // 只统计本次手动 subscribe 校准的三路请求
  (cA as unknown as { _gapNext: string })._gapNext = "full_resync";

  let settledA = 0;
  const subA = cA.subscribe(["order:*"]).then(
    (v) => { settledA += 1; return v; },
    (e: unknown) => { settledA += 1; return e; },
  );
  await until(() => h1A === 1);
  const unrelP = cA.getFunds("u1");
  await until(() => !!unrelated.signal);
  const wsA = socketsA[0];
  wsA.closeWith(1008, "need_login");
  const errA = await subA;
  assert.ok(errA instanceof GateDeniedError && errA.code === "unauthorized" && errA.reason === "need_login", `1008 原分类: ${String(errA)}`);
  await flushMicrotasks();
  assert.equal(settledA, 1, "promise 只结清一次");
  assert.equal(calSignals.length, 3, "该次校准三路 REST 均已发出");
  assert.ok(calSignals.every((s) => s?.aborted === true), "1008 后该次校准三路信号均应 aborted");
  assert.ok(unrelated.signal && !unrelated.signal.aborted, "1008 不得 abort 无关在途 REST");

  blockH1A = false;
  releaseH1A();
  releaseUnrelated();
  await unrelP;
  await sleep(40);
  await flushMicrotasks();
  assert.equal(h2A, 0, "1008 loser 释放后不得执行第二回调");
  assert.equal(cA.consistent, false, "1008 loser 不得写回旧一致态");
  assert.equal(settledA, 1);
  await cA.close();

  // B. 新校准接管：旧 ack 校准第一回调阻塞时较新 resync 接管；当前赢家两回调都到，旧 loser 释放后不再调后续回调、无旧写，随后正控两回调都到
  const socketsB: FakeWS[] = [];
  let blockH1B = false;
  let releaseH1B!: () => void;
  let enteredH1B!: () => void;
  const gateH1B = new Promise<void>((r) => { releaseH1B = r; });
  let enteredB: Promise<void> = Promise.resolve();
  let h1B = 0;
  let h2B = 0;
  const { client: cB } = makeClient(handler(), {
    pingTimeoutMs: 0,
    requestTimeoutMs: 5000,
    webSocketFactory(url, protocols) {
      const ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd) => {
        if (cmd === "hello") return { connected_ms: 1 };
        if (cmd === "subscribe") return { gap: { advice: (cB as unknown as { _gapNext?: string })._gapNext ?? "none" } };
        return {};
      };
      socketsB.push(ws);
      return ws as unknown as WebSocket;
    },
  });
  (cB as unknown as { _gapNext: string })._gapNext = "none";
  cB.addResyncHandler(async () => {
    h1B += 1;
    if (blockH1B) { enteredH1B(); await gateH1B; }
  });
  cB.addResyncHandler(() => { h2B += 1; });
  await cB.connect(["order:*"]);
  (cB as unknown as { _gapNext: string })._gapNext = "full_resync";
  blockH1B = true;
  enteredB = new Promise<void>((r) => { enteredH1B = r; });
  const subB = cB.subscribe(["order:*"]);
  let settledB = 0;
  const subBObs = subB.then((v) => { settledB += 1; return v; }, (e: unknown) => { settledB += 1; throw e; });
  await enteredB;
  assert.deepEqual([h1B, h2B], [1, 0]);
  blockH1B = false;
  await cB.resync("acctW"); // 较新校准接管
  assert.deepEqual([h1B, h2B], [2, 1], "当前赢家两回调都应到达");
  assert.equal(cB.consistent, true);
  releaseH1B();
  await subBObs;
  await sleep(40);
  assert.deepEqual([h1B, h2B], [2, 1], "旧 loser 释放后不得执行后续回调");
  assert.equal(cB.consistent, true, "旧 loser 不得写回旧一致态");
  assert.equal(settledB, 1, "sub promise 只结清一次");

  // 正控 ack 校准：两回调都到
  await cB.subscribe(["order:*"]);
  assert.deepEqual([h1B, h2B], [3, 2]);
  assert.equal(cB.consistent, true);
  assert.ok(socketsB.length >= 1);
  await cB.close();
});

/** 已知握手 401/403 优先于相反探活/探活超时：保原分类、不先取探活、停重连；双不可读交初次失败。 */
test("handshake_status_beats_conflicting_probe", async () => {
  for (const [wsStatus, probeStatus, expected] of [
    [401, 403, "unauthorized"],
    [403, 401, "forbidden"],
  ] as const) {
    for (const probeMode of ["opposite", "timeout"] as const) {
      const ft = installFakeTimers();
      try {
        const handshakes: Array<{ onopen: unknown; onclose?: ((ev?: unknown) => void) | null }> = [];
        const factory = (_url: string, _protocols?: string | string[]): WebSocket => {
          const fake: Record<string, unknown> = {
            readyState: 0, OPEN: 1, sent: [],
            onopen: null, onmessage: null, onclose: null, onerror: null,
            send() {}, close() { fake.readyState = 3; },
          };
          queueMicrotask(() => {
            fake.readyState = 3;
            (fake.onclose as ((ev: unknown) => void) | null)?.({ code: 1006, reason: "handshake", status: wsStatus });
          });
          handshakes.push(fake as unknown as { onopen: unknown });
          return fake as unknown as WebSocket;
        };
        let probeCalls = 0;
        const { client } = makeClient((c) => {
          if (c.url.includes("/api/v1/status")) {
            probeCalls += 1;
            if (probeMode === "timeout") throw new DOMException("probe timeout", "TimeoutError");
            return rejectRsp(c, probeStatus);
          }
          return snapshotRsp(c);
        }, { webSocketFactory: factory, pingTimeoutMs: 0 });

        await assert.rejects(() => client.connect(["order:*"]), (e: unknown) =>
          e instanceof GateDeniedError && e.code === expected &&
          e.message.includes(`HTTP ${wsStatus}`));
        assert.equal(client.lastGateError?.code, expected);
        assert.equal(probeCalls, 0, "已知握手状态不得先取探活");
        ft.tick(5000);
        await flushMicrotasks();
        assert.equal(handshakes.length, 1, "初次握手拒绝不自动重连");
        await client.close();
      } finally {
        ft.restore();
      }
    }
  }

  // 重连途中遇到已知握手 401/403 + 相反探活：保留原分类并停止后续重连
  {
    const ft = installFakeTimers();
    try {
      const sockets: FakeWS[] = [];
      let attempts = 0;
      let rejectNextStatus: number | null = null;
      const { client } = makeClient(snapshotRsp, {
        pingTimeoutMs: 0,
        webSocketFactory(url, protocols) {
          attempts += 1;
          if (rejectNextStatus !== null) {
            const st = rejectNextStatus;
            const fake: Record<string, unknown> = {
              readyState: 0, OPEN: 1, onopen: null, onmessage: null, onclose: null, onerror: null,
              send() {}, close() {},
            };
            queueMicrotask(() => {
              fake.readyState = 3;
              (fake.onclose as ((ev: unknown) => void) | null)?.({ code: 1006, status: st });
            });
            return fake as unknown as WebSocket;
          }
          const ws = new FakeWS(url, protocols);
          ws.autoReply = null;
          ws.send = (data: string) => {
            ws.sent.push(data);
            const req = JSON.parse(data) as Json;
            if (req.cmd === "hello") ws.reply({ connected_ms: 1 }, true, "hello");
            else if (req.cmd === "subscribe") ws.reply({ gap: { advice: "none" } }, true, "subscribe");
            else ws.reply({}, true, String(req.cmd));
          };
          sockets.push(ws);
          return ws as unknown as WebSocket;
        },
      });
      await client.connect(["order:*"]);
      assert.equal(client.consistent, true);
      rejectNextStatus = 403;
      sockets[0].closeWith(1000, "normal");
      ft.tick(501); // 触发重连（第 2 次握手 403）
      await flushMicrotasks();
      assert.equal(client.lastGateError?.code, "forbidden");
      assert.equal(attempts, 2);
      ft.tick(5000); // 继续推进不得再重连
      await flushMicrotasks();
      assert.equal(attempts, 2, "握手 403 后停止自动重连");
      await client.close();
    } finally {
      ft.restore();
    }
  }

  // TS 双不可读（握手无状态 + 探活异常/超时）：普通 unreachable 交初次失败、不循环重连
  {
    const ft = installFakeTimers();
    try {
      let created = 0;
      const { client } = makeClient(() => {
        throw new DOMException("probe timeout", "TimeoutError");
      }, {
        pingTimeoutMs: 0,
        webSocketFactory(url, protocols) {
          created += 1;
          return new FakeWS(url, protocols, "reject") as unknown as WebSocket;
        },
      });
      await assert.rejects(() => client.connect(["order:*"]), (e: unknown) =>
        e instanceof CommandError && !(e instanceof GateDeniedError) && e.code === "unreachable");
      assert.equal(client.lastGateError, null);
      ft.tick(5000);
      await flushMicrotasks();
      assert.equal(created, 1, "双不可读初次失败交调用方，不自动重连");
      await client.close();
    } finally {
      ft.restore();
    }
  }
});

/** 1008 停重连并使在途请求以 GateDeniedError 失败；普通断开在途 unreachable 失败并退避重连。 */
test("1008_vs_plain_disconnect_counts", async () => {
  const ft = installFakeTimers();
  try {
    const sockets: FakeWS[] = [];
    let holdCmd: string | null = null;
    const { client } = makeClient(snapshotRsp, {
      pingTimeoutMs: 0,
      webSocketFactory(url, protocols) {
        const ws = new FakeWS(url, protocols);
        ws.autoReply = null;
        ws.send = (data: string) => {
          ws.sent.push(data);
          const req = JSON.parse(data) as Json;
          if (req.cmd === holdCmd) return; // 保持在途不回
          if (req.cmd === "hello") ws.reply({ connected_ms: 1 }, true, "hello");
          else ws.reply({ gap: { advice: "none" } }, true, String(req.cmd));
        };
        sockets.push(ws);
        return ws as unknown as WebSocket;
      },
    });
    await client.connect(["order:*"]);

    // 普通断开（close 无码）：在途失败为 unreachable，退避 500ms 后重连并重放已确认 X
    holdCmd = "subscribe";
    const inflightPlain = client.subscribe(["trade:*"]);
    const plainRejected = assert.rejects(
      () => inflightPlain,
      (e: unknown) => e instanceof CommandError && !(e instanceof GateDeniedError) && e.code === "unreachable",
    );
    sockets[0].close();
    await plainRejected;
    assert.equal(client.lastGateError, null);
    ft.tick(501);
    await flushMicrotasks();
    assert.equal(sockets.length, 2, "普通断开应触发 1 次重连");
    holdCmd = null;
    await client.close();

    // 1008：在途失败为 GateDeniedError，且不重连
    const sockets2: FakeWS[] = [];
    let hold2 = false;
    const m2 = makeClient(snapshotRsp, {
      pingTimeoutMs: 0,
      webSocketFactory(url, protocols) {
        const ws = new FakeWS(url, protocols);
        ws.autoReply = null;
        ws.send = (data: string) => {
          ws.sent.push(data);
          const req = JSON.parse(data) as Json;
          if (hold2 && req.cmd === "subscribe") return;
          if (req.cmd === "hello") ws.reply({ connected_ms: 1 }, true, "hello");
          else ws.reply({ gap: { advice: "none" } }, true, String(req.cmd));
        };
        sockets2.push(ws);
        return ws as unknown as WebSocket;
      },
    });
    await m2.client.connect(["order:*"]);
    hold2 = true;
    const inflight1008 = m2.client.subscribe(["order:*"]);
    const rej1008 = assert.rejects(
      () => inflight1008,
      (e: unknown) => e instanceof GateDeniedError && e.code === "unauthorized" && e.reason === "need_login",
    );
    sockets2[0].closeWith(1008, "need_login");
    await rej1008;
    assert.equal(m2.client.lastGateError?.reason, "need_login");
    ft.tick(5000);
    await flushMicrotasks();
    assert.equal(sockets2.length, 1, "1008 后不得自动重连");
    await m2.client.close();
  } finally {
    ft.restore();
  }
});

/** 非空 filter + 换源 X→拒 Y→重连只发 X；WS 完整错误对象/缺 details/无 reason details 原样透传。 */
test("reject_details_and_no_replay", async () => {
  const ft = installFakeTimers();
  try {
    const sockets: FakeWS[] = [];
    const xFilter = { kind: ["tick"] };
    const yFilter = { kind: ["bar"] };
    const fullDetails = {
      reason: "scope_denied", scope: "md:api",
      channel: "md:stock-local1:default", op: "subscribe",
    };
    let mode: "ok" | "full" | "bare" | "noreason" = "ok";
    const { client } = makeClient(snapshotRsp, {
      pingTimeoutMs: 0,
      webSocketFactory(url, protocols) {
        const ws = new FakeWS(url, protocols);
        ws.autoReply = null;
        ws.send = (data: string) => {
          ws.sent.push(data);
          const req = JSON.parse(data) as Json;
          if (req.cmd === "hello") { ws.reply({ connected_ms: 1 }, true, "hello"); return; }
          if (req.cmd === "subscribe") {
            if (mode === "full") {
              ws.emit({
                v: 1, type: "rsp", req_id: req.req_id, cmd: "subscribe", ok: false,
                error: {
                  code: "forbidden", message: "[scope_denied] 当前账号未开通行情服务（md:api）",
                  details: fullDetails, suggestion: "当前账号未开通行情服务，请到 pq-accounts 开通后重试",
                },
              });
            } else if (mode === "bare") {
              ws.emit({
                v: 1, type: "rsp", req_id: req.req_id, cmd: "subscribe", ok: false,
                error: { code: "forbidden", message: "forbidden without details", suggestion: "check scope" },
              });
            } else if (mode === "noreason") {
              ws.emit({
                v: 1, type: "rsp", req_id: req.req_id, cmd: "subscribe", ok: false,
                error: {
                  code: "subscription_limit", message: "limit without reason",
                  details: { scope: "market_data", limit_type: "subscription" },
                },
              });
            } else {
              const params = (req.params ?? {}) as Json;
              ws.reply({ topics: params.topics, gap: { advice: "none" } }, true, "subscribe");
            }
            return;
          }
          ws.reply({}, true, String(req.cmd));
        };
        sockets.push(ws);
        return ws as unknown as WebSocket;
      },
    });
    await client.connect(["fut.tick:rb2705.SHFE"], xFilter, "md:ctp:default");
    assert.equal(client.consistent, true);

    mode = "full";
    await assert.rejects(
      () => client.subscribe(["stock.tick:*"], yFilter, "md:stock-local1:default"),
      (e: unknown) => e instanceof CommandError && e.constructor === CommandError &&
        e.cmd === "subscribe" && e.code === "forbidden" &&
        e.message === "[scope_denied] 当前账号未开通行情服务（md:api）" &&
        JSON.stringify(e.details) === JSON.stringify(fullDetails) &&
        e.suggestion === "当前账号未开通行情服务，请到 pq-accounts 开通后重试",
    );
    assert.deepEqual(client.filter, xFilter);
    assert.equal(client.consistent, true);
    assert.equal(sockets.length, 1, "手动订阅被拒不断线");
    ft.tick(2000);
    await flushMicrotasks();
    assert.equal(sockets.length, 1, "手动订阅被拒后无隐藏重连计时器");

    // 断线重连只重放已确认 X（topics/filter/channel 全为 X）
    mode = "ok";
    sockets[0].closeWith(1000, "normal");
    ft.tick(501);
    await flushMicrotasks();
    assert.equal(sockets.length, 2);
    const subs = sockets.flatMap((ws) => ws.sent
      .map((s) => JSON.parse(s) as Json)
      .filter((r) => r.cmd === "subscribe")
      .map((r) => (r.params ?? {}) as Json));
    // sockets[0] 上有初次 X 与被拒的 Y 各 1 次；重连 sockets[1] 只重放 X，Y 全程仅 1 次
    assert.equal(subs.length, 3);
    for (const p of [subs[0], subs[2]]) {
      assert.deepEqual(p.topics, ["fut.tick:rb2705.SHFE"]);
      assert.deepEqual(p.filter, xFilter);
      assert.equal(p.channel, "md:ctp:default");
    }
    assert.deepEqual(subs[1].topics, ["stock.tick:*"]);
    assert.equal(subs.filter((p) => p.channel === "md:stock-local1:default").length, 1);

    // 缺 details
    mode = "bare";
    await assert.rejects(
      () => client.subscribe(["order:*"]),
      (e: unknown) => e instanceof CommandError && e.details === null &&
        e.suggestion === "check scope" && e.message === "forbidden without details",
    );
    assert.deepEqual(client.filter, xFilter);
    assert.equal(client.consistent, true);

    // details 存在但无 reason
    mode = "noreason";
    await assert.rejects(
      () => client.subscribe(["order:*"]),
      (e: unknown) => e instanceof SubscriptionLimitError &&
        JSON.stringify(e.details) === JSON.stringify({ scope: "market_data", limit_type: "subscription" }) &&
        e.details !== null && !("reason" in e.details),
    );
    assert.deepEqual(client.filter, xFilter);
    await client.close();
  } finally {
    ft.restore();
  }
});

/** 合成 pq 拒绝（离线 mock 不连网）：fixture 同形 403 scope_denied 精确对象与无 reason details。 */
test("pq synthetic gate reject preserves details variants and never replays", async () => {
  const exactDetails = { reason: "scope_denied", scope: "md:api", channel: "md:pq:default", op: "md_subscribe" };
  let variant: "exact" | "noreason" = "exact";
  const m = makeClient(handler({
    md_subscribe: () => jsonRsp({
      v: 1, type: "rsp", req_id: "c-s403", cmd: "md_subscribe", ok: false,
      error: variant === "exact"
        ? {
            code: "forbidden",
            message: "[scope_denied] 当前账号未开通行情服务（md:api）",
            suggestion: "当前账号未开通行情服务，请到 pq-accounts 开通后重试",
            details: exactDetails,
          }
        : { code: "forbidden", message: "403 details no reason", details: { scope: "md:api" } },
    }, 403),
  }));
  let first: unknown;
  try {
    await m.client.ensureMdSubscribed(["600519.SH"], { channel: "md:pq:default" });
  } catch (e) {
    first = e;
    // 子类必须先接：GateDeniedError 先于 CommandError
    if (!(e instanceof GateDeniedError)) assert.fail(`应先捕 GateDeniedError: ${String(e)}`);
    assert.ok(e instanceof CommandError);
    assert.equal(e.code, "forbidden");
    assert.equal(e.reason, "scope_denied");
    assert.deepEqual(e.details, exactDetails);
    assert.equal(Object.keys(e.details ?? {}).length, 4);
    assert.equal(e.suggestion, "当前账号未开通行情服务，请到 pq-accounts 开通后重试");
  }
  assert.ok(first instanceof GateDeniedError, "合成 pq 403 必须抛 GateDeniedError");
  variant = "noreason";
  await assert.rejects(
    () => m.client.ensureMdSubscribed(["600519.SH"], { channel: "md:pq:default" }),
    (e: unknown) => e instanceof GateDeniedError && e.code === "forbidden" &&
      e.reason === null && JSON.stringify(e.details) === JSON.stringify({ scope: "md:api" }),
  );
  assert.equal(m.calls.filter((c) => bodyOf(c).cmd === "md_subscribe").length, 2, "每次显式调用各发 1 次、绝不自动重发");
  await m.client.close();
});

/** 历史兼容：同 ts forming→final 顺序透传且按 ts 归并 final 替换 forming；final-only + 旧字符串 meta + 不带 include_forming。 */
test("getBars same-ts forming to final replacement, final-only and legacy string meta", async () => {
  const ch = "md:ctp:default";
  const ts = 1765500060000;
  const forming = {
    symbol: "rb2701.SHFE", ts, open: 3203.0, high: 3206.0, low: 3201.0,
    close: 3204.0, volume: 3, amount: 961200.0, open_interest: 101, tick_cnt: 2,
    extra: { forming: true, complete: false, src: "local" } as Json,
  };
  const final = {
    ...forming, high: 3207.0, close: 3205.5, volume: 15, tick_cnt: 9,
    extra: { complete: true, src: "server" } as Json,
  };
  const m = makeClient(handler({
    get_bars: () => okRsp({
      symbol: "rb2701.SHFE", period: "M1",
      actual_begin_ts: ts, actual_end_ts: ts, ts_convention: "end",
      bars: [final],
      meta: {
        source: "server", actual_begin_ts: ts, actual_end_ts: ts,
        gaps: [], remote: null, remote_error: "legacy upstream timeout text",
        forming_omitted: true,
      },
    }, "get_bars"),
  }), { pingTimeoutMs: 0 });
  let ws: FakeWS | undefined;
  const m2 = makeClient(handler(), {
    pingTimeoutMs: 0,
    webSocketFactory(url, protocols) {
      ws = new FakeWS(url, protocols);
      ws.autoReply = (cmd) => (cmd === "hello" ? { connected_ms: 1 } : { gap: { advice: "none" } });
      return ws as unknown as WebSocket;
    },
  });
  const got: Json[] = [];
  m2.client.addEventHandler((ev) => { got.push(ev.data); });
  await m2.client.connect(["fut.bar:rb2701.SHFE:M1"], undefined, ch);
  ws!.emit({ v: 1, type: "event", topic: "fut.bar:rb2701.SHFE:M1", ts, seq: 1, data: forming });
  ws!.emit({ v: 1, type: "event", topic: "fut.bar:rb2701.SHFE:M1", ts, seq: 2, data: final });
  assert.deepEqual(got, [forming, final]);
  const byTs = new Map<number, Json>();
  for (const b of got) byTs.set(Number(b.ts), b);
  assert.deepEqual(byTs.get(ts), final);
  assert.equal("forming" in ((byTs.get(ts) as Json).extra as Json), false);
  await m2.client.close();

  const data = await m.client.getBars("rb2701.SHFE", "M1", { channel: ch });
  const call = m.calls.find((c) => bodyOf(c).cmd === "get_bars")!;
  assert.equal("include_forming" in paramsOf(call), false);
  assert.deepEqual(data.bars, [final]);
  assert.equal("forming" in ((data.bars as Json[])[0].extra as Json), false);
  assert.equal((data.meta as Json).remote_error, "legacy upstream timeout text");
  await m.client.close();
});
