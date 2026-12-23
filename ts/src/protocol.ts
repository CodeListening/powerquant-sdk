/** 信封 v1 协议面（与服务端契约词表同源，零发明）。 */

import { PQError } from "./errors.js";

export type Json = Record<string, unknown>;

export const ENVELOPE_VERSION = 1;

/** 与契约 topic 词表同源。 */
export const TOPIC_ASSETS = ["fut", "stock", "idx", "fund", "opt", "cont", "combo"] as const;
/** 与契约 topic 词表同源。 */
export const TOPIC_KINDS = ["tick", "bar", "order", "trade", "position", "account"] as const;
/** 交易/账户类 topic kind（单段 head、无 asset 前缀；与契约同源）。 */
const TRADE_KINDS = ["order", "trade", "position", "account"] as const;
const isTradeKind = (kind: string): boolean => (TRADE_KINDS as readonly string[]).includes(kind);
/** 契约错误码词表，additive-only。 */
export const ERROR_CODES = [
  "unreachable", "timeout", "malformed", "risk_rejected", "write_mode", "whitelist",
  "meta_missing", "empty", "confirmation_required", "rate_limited", "account_invalid",
  "trading_session_offline", "unauthorized", "forbidden",
] as const;
/** canonical 14 档周期（与契约词表一致）。 */
export const PERIODS = [
  "M1", "M2", "M3", "M4", "M5", "M10", "M15", "M30", "M45", "H1", "H2", "H3", "H4", "D1",
] as const;

/** subscribe.filter 合法键（字段内 OR、字段间 AND；未知键 fail-closed）。 */
export const FILTER_KEYS = ["account", "asset", "kind"] as const;
/** subscribe.filter（pre-seq 会话级配置；省略字段 = 不约束）。 */
export interface SubscribeFilter {
  account?: string[];
  asset?: string[];
  kind?: string[];
}

/** WS 子协议：应用协议名 + token 段前缀。 */
export const WS_PROTOCOL = "pq.v1";
export const WS_TOKEN_PREFIX = "pq-token.";

export interface Req {
  v: number;
  req_id: string;
  cmd: string;
  params: Json;
}

export interface Rsp {
  v: number;
  type: "rsp";
  req_id: string;
  cmd: string;
  ok: boolean;
  data?: Json;
  error?: { code: string; message: string };
}

export interface Event {
  v: number;
  type: "event";
  topic: string;
  ts: number;
  seq: number;
  data: Json;
  replay?: boolean;
}

export function newReqId(): string {
  return crypto.randomUUID().replace(/-/g, "").slice(0, 12);
}

/** subscribe.filter 执法（字段内 OR / 字段间 AND；fail-closed）。 */
export function validateFilter(value: unknown): SubscribeFilter {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new PQError("filter 须为对象（account/asset/kind）");
  }
  const obj = value as Record<string, unknown>;
  for (const key of Object.keys(obj)) {
    if (!(FILTER_KEYS as readonly string[]).includes(key)) {
      throw new PQError(`filter 未知键: ${key}`);
    }
  }
  const out: SubscribeFilter = {};
  for (const key of FILTER_KEYS) {
    if (!(key in obj) || obj[key] === undefined) continue;
    const vals = obj[key];
    if (!Array.isArray(vals) || vals.length === 0) {
      throw new PQError(`filter.${key} 须为非空字符串数组`);
    }
    const items: string[] = [];
    for (const v of vals) {
      if (typeof v !== "string" || !v) {
        throw new PQError(`filter.${key} 元素须为非空字符串: ${String(v)}`);
      }
      items.push(v);
    }
    if (key === "asset") {
      const bad = items.filter((v) => !(TOPIC_ASSETS as readonly string[]).includes(v));
      if (bad.length) throw new PQError(`filter.asset 词表外: ${bad.join(",")}`);
    } else if (key === "kind") {
      const bad = items.filter((v) => !(TOPIC_KINDS as readonly string[]).includes(v));
      if (bad.length) throw new PQError(`filter.kind 词表外: ${bad.join(",")}`);
    }
    out[key] = items;
  }
  return out;
}

/** 构造 hello 参数（0.3.0：不声明身份，仅 md_source / manifest）。 */
export function buildHelloParams(mdSource?: string, manifest?: Json): Json {
  const params: Json = {};
  if (mdSource) params.md_source = mdSource;
  if (manifest !== undefined) params.manifest = manifest;
  return params;
}

/** 构造 subscribe 参数（topics 整体替换；filter 为 pre-seq 会话级配置）。 */
export function buildSubscribeParams(
  topics: string[],
  session?: string,
  opts: { filter?: SubscribeFilter | null; lastSeq?: number; channel?: string } = {},
): Json {
  const params: Json = { topics: [...topics] };
  if (session !== undefined) params.session = session;
  if (opts.filter != null) {
    const f = validateFilter(opts.filter);
    if (Object.keys(f).length > 0) params.filter = f;
  }
  if (opts.lastSeq != null && opts.lastSeq > 0) params.last_seq = Math.trunc(opts.lastSeq);
  if (opts.channel) params.channel = opts.channel;
  return params;
}

/** base64url 编码（去 = 填充；RFC 6455 token 字符集安全）。 */
export function b64urlNoPad(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** WS 鉴权子协议报价：恒含 pq.v1；有 token 时附 pq-token.<base64url(token)>。 */
export function wsSubprotocols(token?: string): string[] {
  const protocols = [WS_PROTOCOL];
  if (token) protocols.push(`${WS_TOKEN_PREFIX}${b64urlNoPad(token)}`);
  return protocols;
}

/** 入站帧解析（fail-visible：非 JSON / 未知 type / 畸形数值 → null）。 */
export function parseFrame(text: string): Rsp | Event | null {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return null;
  }
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Json;
  if (obj.v !== ENVELOPE_VERSION) return null;
  if (obj.type === "rsp") {
    const err = obj.error;
    return {
      v: ENVELOPE_VERSION,
      type: "rsp",
      req_id: String(obj.req_id ?? ""),
      cmd: String(obj.cmd ?? ""),
      ok: Boolean(obj.ok),
      data: obj.data && typeof obj.data === "object" ? (obj.data as Json) : undefined,
      error: err && typeof err === "object"
        ? {
            code: String((err as Json).code ?? "unknown"),
            message: String((err as Json).message ?? ""),
          }
        : undefined,
    };
  }
  if (obj.type === "event") {
    const ts = Number(obj.ts);
    const seq = Number(obj.seq);
    return {
      v: ENVELOPE_VERSION,
      type: "event",
      topic: String(obj.topic ?? ""),
      ts: Number.isFinite(ts) ? ts : 0,
      seq: Number.isFinite(seq) ? seq : 0,
      data: obj.data && typeof obj.data === "object" ? (obj.data as Json) : {},
      replay: Boolean(obj.replay),
    };
  }
  return null;
}

/** 发布面 topic 执法（与服务端同口径）。 */
export function validateTopic(topic: string): void {
  if (!topic) throw new PQError("topic 不能为空");
  if (/\s/.test(topic)) throw new PQError("topic 不允许空白字符");
  if (topic.includes("*")) throw new PQError("发布 topic 不允许通配（通配仅订阅面）");
  const colon = topic.indexOf(":");
  const head = colon >= 0 ? topic.slice(0, colon) : topic;
  const rest = colon >= 0 ? topic.slice(colon + 1) : "";
  if (colon < 0 || !rest) {
    throw new PQError("topic 缺少 symbol 段（{asset}.{kind}:{symbol} 或 order:{symbol}）");
  }
  if (!head.includes(".")) {
    if (!isTradeKind(head)) {
      throw new PQError("topic head 段须为 {asset}.{kind}（交易类为 order/trade/position/account 单段 head）");
    }
    const parts = rest.split(":");
    if (parts.length !== 1 || !parts[0]) {
      throw new PQError("交易类 topic rest 段须恰 1 段非空（无 period）");
    }
    return;
  }
  const headParts = head.split(".");
  if (headParts.length !== 2 || headParts.some((p) => !p)) throw new PQError("topic head 段须为 {asset}.{kind}");
  const [asset, kind] = headParts;
  if (isTradeKind(kind!)) {
    throw new PQError(`交易类 topic 须无 asset 前缀（形如 order:{symbol}）: ${topic}`);
  }
  if (!(TOPIC_ASSETS as readonly string[]).includes(asset ?? "")) throw new PQError(`asset 段词表外: ${asset}`);
  if (!(TOPIC_KINDS as readonly string[]).includes(kind!)) throw new PQError(`kind 段词表外: ${kind}`);
  const restParts = rest.split(":");
  if (restParts.length > 2 || restParts.some((p) => !p)) throw new PQError("rest 段须为 {symbol}[:{period}] 非空");
}

/** 订阅面 pattern 执法：`*` 只许最后一段整段。 */
export function validatePattern(pattern: string): void {
  if (!pattern) throw new PQError("pattern 不能为空");
  if (/\s/.test(pattern)) throw new PQError("pattern 不允许空白字符");
  const colon = pattern.indexOf(":");
  if (colon < 0) {
    if (pattern === "*" || ((TOPIC_ASSETS as readonly string[]).includes(pattern.slice(0, -2)) && pattern.endsWith(".*"))) return;
    throw new PQError("pattern 缺少 symbol 段（{asset}.{kind}:{symbol} 或通配）");
  }
  const head = pattern.slice(0, colon);
  const rest = pattern.slice(colon + 1);
  if (!head.includes(".")) {
    if (!isTradeKind(head)) {
      throw new PQError("pattern head 段须为 {asset}.{kind}（交易类为 order/trade/position/account 单段 head）");
    }
    const parts = rest.split(":");
    if (parts.length !== 1 || !parts[0]) throw new PQError("交易类 topic rest 段须恰 1 段非空（无 period）");
    if (parts[0].includes("*") && parts[0] !== "*") throw new PQError("通配 * 只允许作为最后一段整段");
    return;
  }
  const parts = rest.split(":");
  if (parts.length > 2 || parts.some((p) => !p)) throw new PQError("rest 段须为 {symbol}[:{period}] 非空");
  parts.forEach((part, i) => {
    // 与服务端词表一致：尾段整段 * 合法（含 fut.bar:<symbol>:* 的周期位）。
    if (part.includes("*") && (i !== parts.length - 1 || part !== "*")) {
      throw new PQError("通配 * 只允许作为最后一段整段");
    }
  });
  const headParts = head.split(".");
  if (headParts.length !== 2 || headParts.some((p) => !p)) throw new PQError("pattern head 段须为 {asset}.{kind}");
  const [asset, kind] = headParts;
  if (isTradeKind(kind!)) {
    throw new PQError(`交易类 topic 须无 asset 前缀（形如 order:{symbol}）: ${pattern}`);
  }
  if (asset === "*" || kind === "*") throw new PQError("head 段通配 * 仅允许无 rest 的 fut.* 形");
  if (!(TOPIC_ASSETS as readonly string[]).includes(asset ?? "")) throw new PQError(`asset 段词表外: ${asset}`);
  if (!(TOPIC_KINDS as readonly string[]).includes(kind!)) throw new PQError(`kind 段词表外: ${kind}`);
}
