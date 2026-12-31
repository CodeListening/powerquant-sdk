/** PQClient —— REST-first 命令面 + WS 事件流（信封 v1，REST/WS 正交）。
 *
 * - 命令/查询走 REST（POST /api/v1/cmd 同信封 + 既有 GET 面）；
 * - WS 只做 hello/subscribe/unsubscribe/ping + 事件流 + 断线补发；
 * - 一致性守卫：gap 补发 / full_resync 未校准前 placeOrder 本地拒绝。
 */

import {
  ChannelRequiredError, CommandError, GateDeniedError, InconsistentStateError,
  PlaceOrderError, PlaceOrderInconsistentError, ProtocolError, PQError, SubscriptionLimitError,
  SyncInconsistentError, UnknownOutcomeError, UnsupportedFeatureError, rspErrorPayload, type Json,
} from "./errors.js";
import {
  ACCOUNT_INSTRUMENT_REQUIRED_KEYS, ACCOUNT_VIEW_REQUIRED_KEYS, ORDER_REQUIRED_KEYS,
  POSITION_DETAIL_REQUIRED_KEYS, POSITION_ROW_REQUIRED_KEYS, SECURITY_ROW_REQUIRED_KEYS,
  TRADE_REQUIRED_KEYS, parseDiscover, parseMdPermissionPolicyView, requireOneRow, rowsOf,
  type AccountInstrument, type AccountView, type DiscoverResult, type MdPermissionPolicyView,
  type Order, type PositionDetail, type PositionRow, type ResyncResult,
  type SecurityListPage, type Trade,
} from "./models.js";
import {
  ENVELOPE_VERSION, buildHelloParams, buildSubscribeParams, channelSourceKey, newReqId,
  parseChannelControl, parseFrame, validateFilter, validatePattern, wsSubprotocols,
  type Event, type Rsp, type SubscribeFilter,
} from "./protocol.js";
import { createClientOrderIdGenerator } from "./idempotency.js";

const DIVERGENT_CODES = new Set(["timeout", "unreachable", "http_502", "http_503", "http_504"]);
const MD_SOURCES = new Set(["auto", "local", "official"]);
const ACCEPTED_STATES = new Set(["accepted", "submitted", "reported", "filled", "part_filled"]);
const REJECTED_STATES = new Set(["rejected", "risk_rejected"]);
const KNOWN_ORDER_STATES = new Set([...ACCEPTED_STATES, "cancelled"]);
const CHANNEL_REQUIRED_MSG = '未指定 channel：行情调用须显式传入 channel（三段 gateway id，如 "md:stock-local1:default" / "md:stock-local2:default"）';

/** 订阅命令被永久拒绝（配置非法 / 订阅容量上限 / 权限闸）→ 不自动重放。 */
function isPermanentSubscribeError(e: unknown): boolean {
  if (e instanceof SubscriptionLimitError) return true;
  return e instanceof CommandError && e.cmd === "subscribe" &&
    (e.code === "malformed" || e.code === "forbidden" || e.code === "unauthorized");
}

export interface PQClientOptions {
  baseUrl: string;
  wsUrl?: string;
  token?: string;
  /** 断线续传/幂等键前缀；缺省自动生成 pq-<8hex>。 */
  session?: string;
  requestTimeoutMs?: number;
  pingTimeoutMs?: number;
  fetchImpl?: typeof fetch;
  webSocketFactory?: (url: string, protocols?: string | string[]) => WebSocket;
}

/** 单一行情来源的独立订阅，序号与缺口计数仅在本路有意义。 */
export interface MarketWatch {
  readonly channel: string;
  readonly lastSeq: number;
  readonly gapCount: number;
  readonly connected: boolean;
  readonly closed: boolean;
  close(): Promise<void>;
}

export interface PlaceOrderParams {
  account: string;
  inst: string;
  direction: string;
  /** 显式必填（无默认 open 本地补齐）；null = wire 不发 offset 键（股票省略由服务端派生）。 */
  offset: string | null;
  orderType?: string;
  price?: number | null;
  volume: number;
  clientOrderId?: string;
}

export interface RetryContext {
  readonly account: string;
  readonly clientOrderId: string;
  readonly inst: string;
  readonly direction: string;
  readonly offset: string | null;
  readonly orderType: string;
  readonly price: number | null;
  readonly volume: number;
}

export interface PlaceReceipt {
  orderRef: string;
  clientOrderId: string | null;
  state: string;
  source: string;
  deduped: boolean;
  reconciled: boolean;
  raw: Json;
  account: string;
  inst: string;
  direction: string;
  offset: string | null;
  orderType: string;
  price: number | null;
  volume: number;
  context: RetryContext;
}

export type EventHandler = (event: Event) => void | Promise<void>;
export type ResyncHandler = (snapshot: ResyncResult) => void | Promise<void>;
export type StateHandler = (consistent: boolean) => void | Promise<void>;

interface OrderParams {
  account: string;
  inst: string;
  direction: string;
  offset: string | null;
  orderType: string;
  price: number | null;
  volume: number;
  clientOrderId: string;
}

interface Pending {
  resolve: (data: Json) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
  /** ack 已消费（拒重复应答）；pending 项保留至完成/超时/关闭唯一赢家才清除。 */
  ackConsumed?: boolean;
  /** ok 应答到达时同步先跑前缀（建补发状态/提交已确认意图），再 resolve；isCurrent 复核 pending 所有权。 */
  onAck?: (data: Json, isCurrent?: () => boolean, signal?: AbortSignal) => Promise<Json>;
  /** 本次请求的 ack 校准控制器：timeout/close/断连只 abort 本次校准的三路 REST 信号。 */
  ackCtl: AbortController;
}

function safeCall<T>(fn: (arg: T) => void | Promise<void>, arg: T): void {
  try {
    const out = fn(arg);
    if (out && typeof (out as Promise<void>).then === "function") {
      void (out as Promise<void>).catch(() => {});
    }
  } catch {
    // 回调异常不拖垮事件泵。
  }
}

function wsUrlOf(baseUrl: string, wsUrl?: string): string {
  if (wsUrl) {
    // 显式 wsUrl 同样不许夹带 token 查询参数：URL 会被代理/访问日志留档，
    // 远程部署时等于长效 trade 级凭证泄漏。凭证通道恒为握手子协议
    // `pq-token.<base64url(token)>`（服务端唯一接受面）。
    const u = new URL(wsUrl);
    const leaked = [...u.searchParams.keys()].find((k) => {
      const key = k.toLowerCase();
      return key === "token" || key.endsWith("_token");
    });
    if (leaked) {
      throw new PQError(
        `wsUrl 不得携带 ?${leaked}= 凭证查询参数（URL token 会进日志）；请改用 token 选项（WS 鉴权走 pq-token.* 子协议）`,
      );
    }
    return wsUrl;
  }
  const u = new URL(baseUrl);
  u.protocol = u.protocol === "https:" ? "wss:" : "ws:";
  u.pathname = `${u.pathname.replace(/\/$/, "")}/ws`;
  u.search = "";
  u.hash = "";
  return u.toString();
}

function str(v: unknown): string {
  return typeof v === "string" ? v : v == null ? "" : String(v);
}

function wireParams(p: OrderParams): Json {
  return {
    account: p.account, inst: p.inst, direction: p.direction,
    ...(p.offset !== null ? { offset: p.offset } : {}),
    order_type: p.orderType, price: p.price ?? 0, // 仅市价 null 补 0；显式限价 0 保留
    volume: p.volume, client_order_id: p.clientOrderId,
  };
}

function contextOf(p: OrderParams): RetryContext {
  return Object.freeze({
    account: p.account, clientOrderId: p.clientOrderId, inst: p.inst,
    direction: p.direction, offset: p.offset, orderType: p.orderType,
    price: p.price, volume: p.volume,
  });
}

const RETRY_CONTEXT_KEYS = [
  "account", "clientOrderId", "inst", "direction", "offset", "orderType", "price", "volume",
] as const;

function isRetryContext(ctx: unknown): ctx is RetryContext {
  if (!ctx || typeof ctx !== "object" || Array.isArray(ctx)) return false;
  const own = Object.keys(ctx as Record<string, unknown>);
  if (own.length !== RETRY_CONTEXT_KEYS.length) return false;
  const rec = ctx as Record<string, unknown>;
  if (!RETRY_CONTEXT_KEYS.every((k) => Object.prototype.hasOwnProperty.call(ctx, k) && own.includes(k))) {
    return false;
  }
  return typeof rec.account === "string" && !!rec.account.trim() &&
    typeof rec.clientOrderId === "string" && !!rec.clientOrderId.trim() &&
    typeof rec.inst === "string" && !!rec.inst.trim() &&
    typeof rec.direction === "string" && !!rec.direction.trim() &&
    (rec.offset === null || typeof rec.offset === "string") &&
    typeof rec.orderType === "string" && !!rec.orderType.trim() &&
    (rec.price === null || typeof rec.price === "number") &&
    typeof rec.volume === "number";
}

const WS_RE = /[\s\u0085]/;
/** Rust `char::is_whitespace`（White_Space）——JS trim() 不判 U+0085。 */
const RUST_BLANK_RE = /^[\t\n\v\f\r \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]*$/;
const isBlank = (s: unknown): boolean => typeof s !== "string" || RUST_BLANK_RE.test(s);
const keyEncoder = new TextEncoder();

function validateClientOrderId(cid: unknown): string {
  if (typeof cid !== "string") {
    throw new PQError("clientOrderId 须为 1~128 字节（UTF-8）且不得含空白（省略则自动生成）");
  }
  const bytes = keyEncoder.encode(cid).length;
  if (bytes < 1 || bytes > 128 || WS_RE.test(cid)) {
    throw new PQError("clientOrderId 须为 1~128 字节（UTF-8）且不得含空白（省略则自动生成）");
  }
  return cid;
}

function receiptOf(
  data: Json, p: OrderParams, context: RetryContext, reconciled = false,
): PlaceReceipt {
  return {
    orderRef: str(data.order_ref),
    clientOrderId: p.clientOrderId,
    state: str(data.state),
    source: str(data.source),
    deduped: data.deduped === true,
    reconciled,
    raw: data,
    account: p.account, inst: p.inst, direction: p.direction,
    offset: p.offset, orderType: p.orderType, price: p.price, volume: p.volume,
    context,
  };
}

function rejectedOrderError(
  state: string, p: OrderParams, row: Json | null = null, deduped = false,
): PlaceOrderError {
  const details: Json = {
    account: p.account, op: "place_order",
    reason: `订单已拒绝（state=${state}）`,
    client_order_id: p.clientOrderId, state,
  };
  if (row) {
    for (const k of ["order_ref", "order_id"]) {
      if (row[k] != null) details[k] = row[k];
    }
  }
  if (deduped) details.deduped = true;
  return new PlaceOrderError(state, `订单已拒绝（state=${state}）`, p.clientOrderId, details);
}

/** 校验 place_order 受理/重放应答；缺字段或回显错配返回 null（交按键对账）。 */
function parsePlaceResponse(
  data: Json, p: OrderParams, context: RetryContext,
): PlaceReceipt | null {
  if (data.accepted !== true) return null;
  if (typeof data.order_ref !== "string" || !data.order_ref) return null;
  if (typeof data.state !== "string" || !data.state) return null;
  if (typeof data.source !== "string" || !data.source) return null;
  if (data.client_order_id !== p.clientOrderId) return null;
  const state = data.state;
  if (REJECTED_STATES.has(state)) {
    throw rejectedOrderError(state, p, data, data.deduped === true);
  }
  if (state === "unknown") {
    throw new UnknownOutcomeError(
      p.clientOrderId, "同键重放镜像状态 unknown（未决，先按键复核）", context,
    );
  }
  if (!KNOWN_ORDER_STATES.has(state)) return null;
  return receiptOf(data, p, context);
}

async function gateError(rsp: Response, code: string): Promise<GateDeniedError> {
  try {
    const body = (await rsp.json()) as Json;
    const e = rspErrorPayload(body);
    return new GateDeniedError(code, e.message || rsp.statusText, e.details, e.suggestion);
  } catch {
    return new GateDeniedError(code, rsp.statusText);
  }
}

function isTimeout(err: unknown): boolean {
  return err instanceof Error && (err.name === "TimeoutError" || err.name === "AbortError");
}

/** 信封 ok=false 的错误分类：仅服务端 code="unsupported" 映射能力不支持（不猜升级）。 */
function cmdError(
  cmd: string, code: string, message: string,
  details: Json | null = null, suggestion: string | null = null,
): CommandError {
  if (code === "unsupported") return new UnsupportedFeatureError(code, message, cmd, details, suggestion);
  if (code === "inconsistent") return new SyncInconsistentError(code, message, cmd, details, suggestion);
  if (code === "subscription_limit") return new SubscriptionLimitError(code, message, cmd, details, suggestion);
  return new CommandError(code, message, cmd, details, suggestion);
}

export class PQClient {
  readonly baseUrl: string;
  readonly wsUrl: string;
  readonly token?: string;
  readonly requestTimeoutMs: number;
  readonly pingTimeoutMs: number;

  private readonly _opts: PQClientOptions;
  private readonly _fetchImpl: typeof fetch;
  private readonly _session: string;
  private readonly _cid: () => string;
  private readonly _eventHandlers: EventHandler[] = [];
  private readonly _resyncHandlers: ResyncHandler[] = [];
  private readonly _stateHandlers: StateHandler[] = [];
  private readonly _pending = new Map<string, Pending>();
  private readonly _inflight = new Map<AbortController, Promise<void>>();
  private readonly _issuedContexts = new WeakSet<RetryContext>();

  private _ws: WebSocket | null = null;
  private _topics: string[] = [];
  private _subscriptionChannel?: string;
  /** 当前 socket 已确认的有效行情源（桌面 source_key 口径；null = 无确认源）。 */
  private _confirmedChannelKey: string | null = null;
  private _filter: SubscribeFilter | null = null;
  private _lastSeq = 0;
  private _replayRemaining = 0;
  private _identity: Json | null = null;
  private _consistent = false;
  private _syncGeneration = 0;
  private _signing = false;
  private _ticket: { id: string; expires: number } | null = null;
  private _orderSnapshot: Json | null = null;
  private _silent = false;
  private _closed = false;
  private readonly _watches = new Set<MarketWatch>();
  private _marketOnly = false;
  private _marketGapCount = 0;
  private _pingTimer: ReturnType<typeof setTimeout> | null = null;
  private _reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private _lastGateError: GateDeniedError | null = null;

  constructor(opts: PQClientOptions) {
    this._opts = opts;
    this.baseUrl = opts.baseUrl.replace(/\/$/, "");
    this.wsUrl = wsUrlOf(this.baseUrl, opts.wsUrl);
    this.token = opts.token;
    this.requestTimeoutMs = opts.requestTimeoutMs ?? 15000;
    this.pingTimeoutMs = opts.pingTimeoutMs ?? 30000;
    this._session = opts.session || `pq-${crypto.randomUUID().replace(/-/g, "").slice(0, 8)}`;
    this._cid = createClientOrderIdGenerator(this._session);
    this._fetchImpl = opts.fetchImpl ?? globalThis.fetch;
  }

  get consistent(): boolean { return this._consistent; }
  /** 最近一次签票已应用的交易快照，不含票据。失效后清空。 */
  get orderSnapshot(): Json | null { return this._orderSnapshot; }
  /** 交易会话静默（channel_stopped → 仅心跳/保活，停下单与交易查询）。 */
  get silent(): boolean { return this._silent; }
  get lastSeq(): number { return this._lastSeq; }
  get identity(): Json | null { return this._identity; }
  get session(): string { return this._session; }
  get filter(): SubscribeFilter | null { return this._filter; }
  /** 最近一次身份/权限闸（401/403/WS 1008）错误；`reason` 取 `details.reason`。 */
  get lastGateError(): GateDeniedError | null { return this._lastGateError; }

  addEventHandler(fn: EventHandler): void { this._eventHandlers.push(fn); }
  addResyncHandler(fn: ResyncHandler): void { this._resyncHandlers.push(fn); }
  addStateHandler(fn: StateHandler): void { this._stateHandlers.push(fn); }

  // ------------------------------------------------------------ 生命周期

  /**
   * 已知握手 401/403 直接按握手归类（不先取探活，相反探活/超时不会覆盖原分类）；
   * 仅握手状态不可读（浏览器默认面）才靠 REST `/api/v1/status` 补测 401/403；
   * 探活失败/非 401/403 时无法识别握手失败，按普通失败交调用方/退避重连（不宣称识别所有握手失败）。
   */
  private async _probeGate(wsStatus: number | null = null): Promise<GateDeniedError | null> {
    if (wsStatus === 401 || wsStatus === 403) {
      const code = wsStatus === 401 ? "unauthorized" : "forbidden";
      return new GateDeniedError(code, `WS 握手被拒（HTTP ${wsStatus}）`);
    }
    const url = new URL("/api/v1/status", `${this.baseUrl}/`).toString();
    const headers = new Headers();
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`);
    const ctl = new AbortController();
    const timer = setTimeout(() => { try { ctl.abort(); } catch { /* ignore */ } }, this.requestTimeoutMs);
    try {
      const rsp = await this._fetchImpl(url, { method: "GET", headers, signal: ctl.signal });
      let parsed: { code: string; message: string; details: Json | null; suggestion: string | null } | null = null;
      try {
        const body = (await rsp.json()) as Json;
        parsed = rspErrorPayload(body);
      } catch {
        parsed = null;
      }
      if (rsp.status === 401 || rsp.status === 403) {
        const code = rsp.status === 401 ? "unauthorized" : "forbidden";
        return new GateDeniedError(
          parsed && parsed.code !== "unknown" ? parsed.code : code,
          parsed?.message || `HTTP ${rsp.status}`,
          parsed?.details ?? null,
          parsed?.suggestion ?? null,
        );
      }
      return null;
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  private _marketChannel(topics: string[], channel?: string): string | undefined {
    for (const t of topics) validatePattern(t);
    return topics.some((t) => t === "*" || t.split(":", 1)[0].includes("."))
      ? this._requireChannel(channel) : undefined;
  }

  async connect(topics: string[] = this._topics, filter?: SubscribeFilter | null, channel?: string): Promise<void> {
    this._subscriptionChannel = this._marketChannel(topics, channel);
    this._topics = [...topics];
    // filter === undefined 时保留当前 filter（重连）；显式 null 清空；有值整体替换。
    if (filter !== undefined) {
      this._filter = filter === null ? null : validateFilter(filter);
    }
    this._closed = false;
    this._lastGateError = null;
    this._setConsistent(false);
    const protocols = wsSubprotocols(this.token);
    const factory = this._opts.webSocketFactory ?? ((u: string, p?: string | string[]) => new WebSocket(u, p));
    const ws = factory(this.wsUrl, protocols);
    this._ws = ws;
    this._confirmedChannelKey = null;
    let wsStatus: number | null = null;
    const statusFrom = (ev: unknown): number | null => {
      if (!ev || typeof ev !== "object") return null;
      const o = ev as Record<string, unknown>;
      // 标准浏览器 CloseEvent 不暴露 HTTP 状态；自定义 webSocketFactory 可附 status/statusCode
      for (const k of ["status", "statusCode", "httpStatus"]) {
        const v = o[k];
        if (typeof v === "number" && Number.isInteger(v) && v > 0) return v;
      }
      return null;
    };
    try {
      await new Promise<void>((resolve, reject) => {
        let opened = false;
        const timer = setTimeout(() => {
          reject(new CommandError("timeout", "WS 连接超时", "connect"));
        }, this.requestTimeoutMs);
        ws.onopen = () => { opened = true; clearTimeout(timer); resolve(); };
        ws.onerror = (ev) => {
          if (!opened) {
            wsStatus = statusFrom(ev) ?? wsStatus;
            clearTimeout(timer);
            reject(new CommandError("unreachable", "WS 连接失败", "connect"));
          }
        };
        ws.onmessage = (ev) => { if (this._ws === ws) this._onFrame(String(ev.data)); };
        ws.onclose = (ev) => {
          if (!opened) {
            wsStatus = statusFrom(ev) ?? wsStatus;
            clearTimeout(timer);
            reject(new CommandError("unreachable", "WS 握手被拒（不可读）", "connect"));
            return;
          }
          if (this._ws === ws) this._onClose(ev);
        };
        if (ws.readyState === ws.OPEN) { opened = true; clearTimeout(timer); resolve(); }
      });
    } catch (e) {
      // 已知握手 401/403 直接归类；不可读握手才 REST 探活（401/403 → GateDenied，不无限重连）
      await Promise.resolve();
      const gate = await this._probeGate(wsStatus);
      if (this._ws === ws) this._ws = null;
      if (gate) { this._lastGateError = gate; throw gate; }
      throw e;
    }
    const hello = buildHelloParams();
    this._identity = await this.wsRequest("hello", hello);
    if (this._topics.length) {
      try {
        await this._subscribe();
      } catch (e) {
        // 订阅被拒（配置非法/订阅上限/权限闸）不自动重放：关客户端，交调用方处置。
        if (isPermanentSubscribeError(e)) await this.close();
        throw e;
      }
    } else {
      // 空 topics：对齐 Python 空集跳过建流（hello-only；服务端拒空 subscribe），会话可用。
      this._setConsistent(true);
    }
    this._armPing();
  }

  /** 每次创建独立的行情会话，重连时沿用该路的 session 与 lastSeq。 */
  async watchMarket(topics: string[], onEvent: EventHandler, channel: string): Promise<MarketWatch> {
    if (this._closed) throw new PQError("客户端已关闭");
    const selected = this._requireChannel(channel);
    if (!/^md:[^:\s]+:[^:\s]+$/.test(selected)) throw new PQError("channel 须为 md:type:label");
    if (!topics.length || typeof onEvent !== "function") throw new PQError("须提供行情主题与事件回调");
    for (const topic of topics) {
      validatePattern(topic);
      if (!topic.split(":", 1)[0].includes(".")) throw new PQError("watchMarket 只支持行情主题");
    }
    const child = new PQClient({ ...this._opts, session: "md-" + crypto.randomUUID().replace(/-/g, "") });
    child._marketOnly = true;
    child.addEventHandler(onEvent);
    const watch: MarketWatch = {
      channel: selected,
      get lastSeq() { return child.lastSeq; },
      get gapCount() { return child._marketGapCount; },
      get connected() { return !child._closed && child._ws?.readyState === 1 && !!child.identity; },
      get closed() { return child._closed; },
      close: async () => {
        this._watches.delete(watch);
        await child.close();
      },
    };
    this._watches.add(watch);
    try {
      await child.connect(topics, null, selected);
      if (watch.closed) throw new PQError("行情会话已关闭");
      return watch;
    } catch (e) {
      await watch.close();
      throw e;
    }
  }

  async getTraderStatus(): Promise<Json> {
    const status = await this._restCmd("get_trader_status", {});
    if (!Array.isArray(status.gateways)) throw new ProtocolError("交易状态缺少 gateways 数组", "get_trader_status");
    return status;
  }

  async getRiskStatus(): Promise<Json> {
    const status = await this._restCmd("get_risk_status", {});
    if (typeof status.kill_latched !== "boolean") throw new ProtocolError("风控状态缺少 kill_latched 布尔值", "get_risk_status");
    return status;
  }

  async subscribe(topics: string[], filter?: SubscribeFilter | null, channel?: string): Promise<void> {
    const selected = this._marketChannel(topics, channel);
    const nextFilter = filter === undefined || filter === null ? null : validateFilter(filter);
    await this.wsRequest(
      "subscribe", this._subscribeParams([...topics], nextFilter, selected),
      (data, isCurrent, signal) => {
        const rsp = this._checkSubscribeRsp(data);
        // 仅 ok 应答进 hook：提交服务端已确认的意图；被拒保留原意图与一致态（重连只发原集合）。
        this._topics = [...topics];
        this._filter = nextFilter;
        this._subscriptionChannel = selected;
        this._confirmSource(rsp, selected);
        this._setConsistent(false);
        return this._handleGap((rsp.gap && typeof rsp.gap === "object" ? rsp.gap : {}) as Json, isCurrent, signal)
          .then(() => data);
      },
    );
  }

  async unsubscribe(topics?: string[]): Promise<void> {
    // 无参 = 退订当前全部 topics（显式发送当前列表；线缆约定 topics 缺省/空 = 不移除）。
    const target = topics ?? [...this._topics];
    for (const t of target) validatePattern(t);
    const data = await this.wsRequest("unsubscribe", { topics: target });
    if (Array.isArray(data.topics)) {
      this._topics = data.topics.map((t) => String(t));
    } else {
      const drop = new Set(target);
      this._topics = this._topics.filter((t) => !drop.has(t));
    }
    this._subscriptionChannel = this._marketChannel(this._topics, this._subscriptionChannel);
    if (!this._subscriptionChannel) this._confirmedChannelKey = null;
    this._invalidateTicket();
  }

  // ------------------------------------------------------------ A股行情 / 能力发现（S4）

  /** 显式 channel 必填：缺失/空白本地拒（不发请求）；不做裸标签或默认补齐。 */
  private _requireChannel(channel?: string): string {
    if (typeof channel === "string" && channel.trim()) return channel.trim();
    throw new ChannelRequiredError(CHANNEL_REQUIRED_MSG);
  }

  /** 确保 A 股行情订阅落盘（封装 md_subscribe；channel 恒必填三段 gateway id，忠实直发不预检 caps）。 */
  async ensureMdSubscribed(
    symbols: string[],
    opts: { channel?: string; source?: string } = {},
  ): Promise<Json> {
    const params: Json = { symbols: [...symbols], channel: this._requireChannel(opts.channel) };
    if (opts.source) {
      if (!MD_SOURCES.has(opts.source)) throw new PQError(`source 词表外（auto/local/official）: ${opts.source}`);
      params.source = opts.source;
    }
    return this._restCmd("md_subscribe", params);
  }

  /** 退订指定通道的持久行情订阅，区别于 WS 退主题。 */
  async mdUnsubscribe(symbols: string[], opts: { channel?: string } = {}): Promise<Json> {
    return this._restCmd("md_unsubscribe", {
      symbols: [...symbols], channel: this._requireChannel(opts.channel),
    });
  }

  /** 历史 K 线（显式实例 channel 恒必填三段 gateway id，忠实直发不选源不回退；零历史行服务端回 empty）。
   * 历史口只取 final（桌面默认 `include_forming=false`，不附 forming）；forming 由订阅事件或策略端自行聚合。
   */
  async getBars(
    symbol: string,
    period = "D1",
    opts: {
      channel?: string; limit?: number | null; beginDate?: number | null; endDate?: number | null;
    } = {},
  ): Promise<Json> {
    const { channel, limit, beginDate, endDate } = opts;
    if (limit != null && (typeof limit !== "number" || !Number.isInteger(limit) || limit < 1)) {
      throw new PQError(`limit 须为正整数: ${String(limit)}`);
    }
    for (const [k, v] of [["begin_date", beginDate], ["end_date", endDate]] as const) {
      if (v != null && (typeof v !== "number" || !Number.isInteger(v) || v < 0)) {
        throw new PQError(`${k} 须为非负整数 epoch 毫秒: ${String(v)}`);
      }
    }
    if (beginDate != null && endDate != null && beginDate > endDate) {
      throw new PQError(`begin_date 不能晚于 end_date: ${beginDate} > ${endDate}`);
    }
    const params: Json = { symbol, period, channel: this._requireChannel(channel) };
    if (limit != null) params.limit = limit;
    if (beginDate != null) params.begin_date = beginDate;
    if (endDate != null) params.end_date = endDate;
    return this._restCmd("get_bars", params);
  }

  /** 行情快照（显式实例 channel 恒必填三段 gateway id；忠实直发 get_snapshots）。 */
  async getSnapshots(symbols: string[], opts: { channel?: string } = {}): Promise<Json> {
    return this._restCmd("get_snapshots", {
      symbols: [...symbols], channel: this._requireChannel(opts.channel),
    });
  }

  /** 明细历史（QTICK 先行 kind="tick"；channel 必填；原样透传 ticks/decoded，错误按既有口径透传）。 */
  async getDetail(
    symbol: string,
    kind = "tick",
    opts: { channel?: string; beginTs?: number | null; endTs?: number | null; limit?: number | null } = {},
  ): Promise<Json> {
    const { channel, beginTs, endTs, limit } = opts;
    for (const [k, v] of [["begin_ts", beginTs], ["end_ts", endTs], ["limit", limit]] as const) {
      if (v != null && (typeof v !== "number" || !Number.isInteger(v) || v < 0)) {
        throw new PQError(`${k} 须为非负整数: ${String(v)}`);
      }
    }
    if (beginTs != null && endTs != null && beginTs > endTs) {
      throw new PQError(`begin_ts 不能晚于 end_ts: ${beginTs} > ${endTs}`);
    }
    const params: Json = { symbol, kind, channel: this._requireChannel(channel) };
    if (beginTs != null) params.begin_ts = beginTs;
    if (endTs != null) params.end_ts = endTs;
    if (limit != null) params.limit = limit;
    return this._restCmd("get_detail", params);
  }

  /** 证券码表分页查询（wire 命令名仍为 get_security_list；securities 行为 SecurityRow 而非 canonical Instrument）。 */
  async getInstruments(
    opts: {
      channel?: string; market?: string; kind?: string; q?: string;
      limit?: number | null; offset?: number | null;
    } = {},
  ): Promise<SecurityListPage> {
    const params: Json = { channel: this._requireChannel(opts.channel) };
    for (const [k, v] of Object.entries(opts)) if (v != null && k !== "channel") params[k] = v;
    const data = await this._restCmd("get_security_list", params);
    for (const key of ["channel", "gateway", "data_date", "total", "offset", "limit"]) {
      if (!(key in data)) throw new ProtocolError(`getInstruments 响应缺必填键 ${key}`, "getInstruments");
    }
    rowsOf(data, "securities", SECURITY_ROW_REQUIRED_KEYS, "getInstruments");
    return data as unknown as SecurityListPage;
  }

  /** F10 基础资料（section 缺省只回目录；给了回栏目正文）。 */
  async getF10(symbol: string, opts: { channel?: string; section?: string } = {}): Promise<Json> {
    const params: Json = { symbol, channel: this._requireChannel(opts.channel) };
    if (opts.section != null) params.section = opts.section;
    return this._restCmd("get_f10", params);
  }

  /** 财务数据查询。 */
  async getFinance(symbol: string, opts: { channel?: string } = {}): Promise<Json> {
    return this._restCmd("get_finance", { symbol, channel: this._requireChannel(opts.channel) });
  }

  /** 除权除息查询。 */
  async getXdxr(symbol: string, opts: { channel?: string } = {}): Promise<Json> {
    return this._restCmd("get_xdxr", { symbol, channel: this._requireChannel(opts.channel) });
  }

  /** 能力发现（忠实直通：每次直取服务端应答，无缓存；显式 channel 须为三段 id）。 */
  async getChannelCaps(opts: { channel?: string } = {}): Promise<Json> {
    if (opts.channel != null && !opts.channel.trim()) throw new ChannelRequiredError(CHANNEL_REQUIRED_MSG);
    const params: Json = {};
    if (opts.channel != null) params.channel = opts.channel.trim();
    return this._restCmd("get_channel_caps", params);
  }

  /** 行情权限策略与当日用量（严格空 params；成功应答 13 键）。
   *
   * `policy` 为 5 键策略对象且不得为 null（容忍旧 `qps_burst` 等扩展键原样保留），`pending`
   * 同形或 null，`source` 仅 `server`/`cache`/`default`。该查询本身不设 `md:api` 门（只读）；
   * 行情命令（如 `getBars` / `ensureMdSubscribed`）在 `md:api` 未授权/撤销时回 forbidden
   * → GateDeniedError(reason="scope_denied")，details `{reason, scope:"md:api", channel, op}`。
   * 无可用策略服务端回 unreachable（details `{scope:"market_data",reason:"policy_unavailable",op}`，
   * 经 CommandError 保留 details 透传）；缺/坏凭证 GateDeniedError(unauthorized)；
   * 响应缺键/错型抛 ProtocolError。
   */
  async getMdPermissionPolicy(): Promise<MdPermissionPolicyView> {
    const data = await this._restCmd("get_md_permission_policy", {});
    return parseMdPermissionPolicyView(data, "get_md_permission_policy");
  }

  /** 唯一公开发现入口：GET /api/v1/discover；三档裁剪由服务端按 token 决定，合法空表原样保留，缺必填/错型抛 ProtocolError。 */
  async discover(): Promise<DiscoverResult> {
    return parseDiscover(await this._restGet("/api/v1/discover"));
  }

  async close(): Promise<void> {
    this._closed = true;
    const closing = [...this._watches].map(watch => watch.close());
    this._setConsistent(false);
    this._clearTimers();
    const ws = this._ws;
    this._ws = null;
    if (ws) { try { ws.close(); } catch { /* 关闭失败不影响收尾 */ } }
    for (const p of this._pending.values()) {
      clearTimeout(p.timer);
      p.ackCtl.abort();
      p.reject(new CommandError("unreachable", "客户端已关闭", "close"));
    }
    this._pending.clear();
    await Promise.all(closing);
    const inflight = [...this._inflight.entries()];
    for (const [ctl] of inflight) {
      try { ctl.abort(new DOMException("客户端已关闭", "AbortError")); } catch { ctl.abort(); }
    }
    await Promise.all(inflight.map(([, done]) => done));
  }

  // ------------------------------------------------------------ WS 帧泵

  private _subscribeParams(topics: string[], filter: SubscribeFilter | null, channel?: string): Json {
    return buildSubscribeParams(topics, this._session, {
      filter,
      lastSeq: this._lastSeq,
      channel,
    });
  }

  private _checkSubscribeRsp(rsp: Json): Json {
    const expansion = rsp.md_expansion as Json | undefined;
    if (expansion?.reason === "error") {
      throw new CommandError("malformed",
        "行情订阅失败，请核对完整 channel（md:type:label）：" + str(expansion.note), "subscribe");
    }
    return rsp;
  }

  private _confirmSource(data: Json, requested?: string): void {
    // 仅限有行情意图的订阅生成确认源；无源 ack 不得为订单订阅造源。
    if (!this._topics.some((t) => t === "*" || t.split(":", 1)[0].includes("."))) {
      this._confirmedChannelKey = null;
      return;
    }
    const actual = data.channel;
    const src = typeof actual === "string" && actual.trim() ? actual : requested;
    this._confirmedChannelKey = src ? channelSourceKey(src) : null;
  }

  private _subscribe(): Promise<Json> {
    this._setConsistent(false);
    const params = this._subscribeParams(this._topics, this._filter, this._subscriptionChannel);
    return this.wsRequest("subscribe", params, (data, isCurrent, signal) => {
      const rsp = this._checkSubscribeRsp(data);
      this._confirmSource(rsp, this._subscriptionChannel);
      return this._handleGap((rsp.gap && typeof rsp.gap === "object" ? rsp.gap : {}) as Json, isCurrent, signal)
        .then(() => data);
    });
  }

  private async _handleGap(gap: Json, isCurrent?: () => boolean, signal?: AbortSignal): Promise<void> {
    const advice = gap.advice;
    if (this._marketOnly) {
      this._replayRemaining = 0;
      if (advice && advice !== "none" && advice !== "replay") {
        const baseline = gap.server_final_seq;
        this._lastSeq = typeof baseline === "number" && Number.isSafeInteger(baseline) && baseline >= 0 ? baseline : 0;
      }
    }
    if (!advice || advice === "none") { this._setConsistent(true); return; }
    if (advice === "replay") {
      const n = Number(gap.replayed ?? 0);
      this._replayRemaining = Number.isFinite(n) && n > 0 ? n : 0;
      this._setConsistent(this._replayRemaining === 0);
      // shortcut: replay 帧数由服务端给出，不自行审计内容；计数耗尽即恢复一致。
    } else if (advice === "full_resync") {
      this._setConsistent(false);
      await this._resyncInternal("full_resync", isCurrent, signal);
    } else {
      console.warn("[powerquant] 未知 gap.advice，按 full_resync 保守校准:", advice);
      this._setConsistent(false);
      await this._resyncInternal("unknown-advice", isCurrent, signal);
    }
  }

  private _onFrame(text: string): void {
    const frame = parseFrame(text);
    if (!frame) return;
    this._armPing();
    if ("ok" in frame) {
      const rsp = frame as Rsp;
      if (rsp.req_id === "-" && rsp.cmd === "ping") return;
      const p = this._pending.get(rsp.req_id);
      if (!p || p.ackConsumed) return;
      p.ackConsumed = true;
      if (rsp.ok) {
        if (p.onAck) {
          // 保留 pending 与 timer 到唯一赢家；同步跑 onAck 前缀，慢校准完成后核所有权再结清。
          const ws = this._ws;
          const isCurrent = (): boolean =>
            this._pending.get(rsp.req_id) === p && this._ws === ws && !this._closed && !p.ackCtl.signal.aborted;
          const finish = (fn: () => void): void => {
            if (!isCurrent()) return;
            this._pending.delete(rsp.req_id);
            clearTimeout(p.timer);
            fn();
          };
          try {
            Promise.resolve(p.onAck(rsp.data ?? {}, isCurrent, p.ackCtl.signal)).then(
              (data) => finish(() => p.resolve(data)),
              (err: unknown) => finish(() => p.reject(err instanceof Error ? err : new CommandError("malformed", str(err), rsp.cmd))),
            );
          } catch (e) {
            finish(() => p.reject(e instanceof Error ? e : new CommandError("malformed", str(e), rsp.cmd)));
          }
          return;
        }
        this._pending.delete(rsp.req_id);
        clearTimeout(p.timer);
        p.resolve(rsp.data ?? {});
      } else {
        this._pending.delete(rsp.req_id);
        clearTimeout(p.timer);
        const e = rspErrorPayload({ error: rsp.error });
        p.reject(cmdError(rsp.cmd, e.code, e.message, e.details, e.suggestion));
      }
      return;
    }
    const ev = frame as Event;
    // hq.channel:* 一律吞掉：原始 JSON 严格形状 + 本 socket 已确认源匹配才生效，不占 seq/回调。
    if (ev.topic.startsWith("hq.channel:")) {
      let rawObj: unknown = null;
      try { rawObj = JSON.parse(text); } catch { rawObj = null; }
      const ctrl = parseChannelControl(rawObj);
      if (ctrl && this._confirmedChannelKey !== null && channelSourceKey(ctrl.channel) === this._confirmedChannelKey) {
        if (ctrl.code === "channel_stopped") {
          this._silent = true;
          this._setConsistent(false);
        } else if (this._marketOnly) {
          this._silent = false;
          if (this._replayRemaining === 0) this._setConsistent(true);
        } else {
          void this._resyncInternal("channel_resumed").then(() => {
            if (this._consistent) this._silent = false;
          });
        }
      }
      return;
    }
    if (this._marketOnly && !/^[^.]+\.(tick|bar):/.test(ev.topic)) return;
    if (ev.seq > this._lastSeq) this._lastSeq = ev.seq;
    if (this._replayRemaining > 0) {
      if (ev.replay) {
        this._replayRemaining -= 1;
        if (this._replayRemaining === 0) this._setConsistent(true);
      } else {
        // 补发计数未满即见实时帧 → 保守转 REST 快照校准。
        this._replayRemaining = 0;
        void this._resyncInternal("replay-short");
      }
    }
    for (const fn of this._eventHandlers) safeCall(fn, ev);
  }

  private _onClose(ev?: { code?: number; reason?: string }): void {
    this._clearPing();
    if (!this._ws) return;
    this._ws = null;
    const code = ev?.code;
    const reason = typeof ev?.reason === "string" && ev.reason ? ev.reason : "need_login";
    const gate = code === 1008
      ? new GateDeniedError(
          "unauthorized",
          reason === "need_login" ? "[need_login] 请先登录 PowerQuant" : `WS 已关闭（1008）：${reason}`,
          { reason },
          null,
        )
      : null;
    this._confirmedChannelKey = null;
    for (const p of this._pending.values()) {
      clearTimeout(p.timer);
      p.ackCtl.abort();
      p.reject(gate ?? new CommandError("unreachable", "WS 已断开", "ws"));
    }
    this._pending.clear();
    this._setConsistent(false);
    if (gate) {
      // WS 1008（need_login）：停止自动重连，交调用方重新登录/建新客户端。
      this._lastGateError = gate;
      return;
    }
    this._scheduleReconnect();
  }

  private _armPing(): void {
    this._clearPing();
    if (this.pingTimeoutMs <= 0 || this._closed) return;
    this._pingTimer = setTimeout(() => {
      this._setConsistent(false);
      const ws = this._ws;
      this._ws = null;
      if (ws) { try { ws.close(); } catch { /* 判死后的关闭兜底 */ } }
      this._scheduleReconnect();
    }, this.pingTimeoutMs);
  }

  private _clearPing(): void {
    if (this._pingTimer) clearTimeout(this._pingTimer);
    this._pingTimer = null;
  }

  private _clearTimers(): void {
    this._clearPing();
    if (this._reconnectTimer) clearTimeout(this._reconnectTimer);
    this._reconnectTimer = null;
  }

  private _scheduleReconnect(): void {
    if (this._closed || this._reconnectTimer) return;
    this._reconnectTimer = setTimeout(() => {
      this._reconnectTimer = null;
      void this.connect(this._topics, this._filter, this._subscriptionChannel)
        .catch((e: unknown) => {
          // 401/403 身份/权限闸（含握手探活归类）与订阅被拒不循环重连；其余按退避继续。
          if (e instanceof GateDeniedError || isPermanentSubscribeError(e)) return;
          this._scheduleReconnect();
        });
    }, 500);
  }

  private wsRequest(
    cmd: string, params: Json,
    onAck?: (data: Json, isCurrent?: () => boolean, signal?: AbortSignal) => Promise<Json>,
  ): Promise<Json> {
    const ws = this._ws;
    if (!ws) return Promise.reject(new CommandError("unreachable", "WS 未连接", cmd));
    const reqId = newReqId();
    return new Promise<Json>((resolve, reject) => {
      const ackCtl = new AbortController();
      const timer = setTimeout(() => {
        this._pending.delete(reqId);
        ackCtl.abort();
        reject(new CommandError("timeout", "WS 应答超时", cmd));
      }, this.requestTimeoutMs);
      this._pending.set(reqId, { resolve, reject, timer, ackCtl, ...(onAck ? { onAck } : {}) });
      try {
        ws.send(JSON.stringify({ v: ENVELOPE_VERSION, req_id: reqId, cmd, params }));
      } catch (e) {
        this._pending.delete(reqId);
        clearTimeout(timer);
        reject(new CommandError("unreachable", str(e), cmd));
      }
    });
  }

  // ------------------------------------------------------------ REST 面

  private _checkSilent(cmd?: string): void {
    if (!this._silent) return;
    const msg = "交易会话不可用（静默/校准中）——停止下单与交易查询";
    if (cmd === "place_order") throw new PlaceOrderError("trading_session_offline", msg);
    throw new CommandError("trading_session_offline", msg, cmd ?? "rest");
  }

  private async _restGet(path: string, params?: Record<string, string | number | boolean | null | undefined>): Promise<Json> {
    this._checkSilent();
    return this._restGetRaw(path, params);
  }

  private async _restGetRaw(
    path: string, params?: Record<string, string | number | boolean | null | undefined>, signal?: AbortSignal,
  ): Promise<Json> {
    const url = new URL(path, `${this.baseUrl}/`);
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        if (v != null) url.searchParams.set(k, String(v));
      }
    }
    return this._requestHttp(url.toString(), { method: "GET", ...(signal ? { signal } : {}) });
  }

  private async _restCmd(cmd: string, params: Json): Promise<Json> {
    this._checkSilent(cmd);
    const reqId = newReqId();
    const body = JSON.stringify({ v: ENVELOPE_VERSION, req_id: reqId, cmd, params });
    return this._requestHttp(new URL("/api/v1/cmd", `${this.baseUrl}/`).toString(), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
    }, { reqId, cmd });
  }

  private async _requestHttp(
    url: string, init: RequestInit, expect?: { reqId: string; cmd: string },
  ): Promise<Json> {
    if (this._closed) throw new CommandError("unreachable", "客户端已关闭", "close");
    const cmdName = expect?.cmd ?? init.method ?? "GET";
    const orderPath = expect?.cmd === "place_order";
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`); // REST 恒带；token 不进日志
    const ctl = new AbortController();
    let settle!: () => void;
    const done = new Promise<void>((resolve) => { settle = resolve; });
    this._inflight.set(ctl, done);
    const ext = init.signal;
    const onExtAbort = (): void => { try { ctl.abort(ext?.reason); } catch { ctl.abort(); } };
    if (ext) { if (ext.aborted) onExtAbort(); else ext.addEventListener("abort", onExtAbort, { once: true }); }
    const timer = setTimeout(() => {
      try { ctl.abort(new DOMException("请求超时", "TimeoutError")); } catch { ctl.abort(); }
    }, this.requestTimeoutMs);
    try {
      let rsp: Response;
      try {
        rsp = await this._fetchImpl(url, { ...init, headers, signal: ctl.signal });
      } catch (e) {
        if (this._closed) throw new CommandError("unreachable", "客户端已关闭", "close");
        if (isTimeout(e)) throw new CommandError("timeout", "请求超时", cmdName);
        throw new CommandError("unreachable", str(e), cmdName);
      }
      if (rsp.status === 401) throw await gateError(rsp, "unauthorized");
      if (rsp.status === 403) throw await gateError(rsp, "forbidden");
      if (!rsp.ok) throw new CommandError(`http_${rsp.status}`, `HTTP ${rsp.status}`, cmdName);
      let body: Json;
      try {
        body = (await rsp.json()) as Json;
      } catch (e) {
        if (this._closed) throw new CommandError("unreachable", "客户端已关闭", "close");
        if (orderPath) {
          if (isTimeout(e)) throw new CommandError("timeout", "应答读取超时", cmdName);
          throw new CommandError("unreachable", "应答非 JSON 或截断", cmdName);
        }
        throw new CommandError("malformed", "应答非 JSON 或截断", cmdName);
      }
      const invalidCode = orderPath ? "unreachable" : "malformed";
      const invalid = (reason: string): never => {
        throw new CommandError(invalidCode, reason, cmdName);
      };
      if (!body || typeof body !== "object" || Array.isArray(body)) invalid("应答非信封");
      const env = body as Json;
      if (env.v !== ENVELOPE_VERSION) invalid("应答信封版本非 v=1");
      if (env.type !== "rsp") invalid("应答信封 type 非 rsp");
      if (expect) {
        if (env.req_id !== expect.reqId) invalid("应答信封 req_id 与请求不一致");
        if (env.cmd !== expect.cmd) invalid("应答信封 cmd 与请求不一致");
      } else if (typeof env.req_id !== "string" || typeof env.cmd !== "string") {
        invalid("应答信封缺 req_id/cmd");
      }
      if (typeof env.ok !== "boolean") invalid("应答信封缺少 ok");
      if (env.ok) {
        if (!env.data || typeof env.data !== "object" || Array.isArray(env.data)) {
          invalid("成功应答缺少 data 对象");
        }
        if ("error" in env) invalid("成功应答同时携带 error");
        return env.data as Json;
      }
      const err = env.error;
      if (!err || typeof err !== "object" || Array.isArray(err)) invalid("错误信封缺少 error 对象");
      const errObj = err as Json;
      if (typeof errObj.code !== "string" || !errObj.code.trim()) invalid("错误信封缺少 error.code");
      if (typeof errObj.message !== "string") invalid("错误信封缺少 error.message");
      if ("data" in env) invalid("错误信封同时携带 data");
      const e = rspErrorPayload(env);
      throw cmdError(expect?.cmd ?? str(env.cmd), e.code, e.message, e.details, e.suggestion);
    } finally {
      clearTimeout(timer);
      ext?.removeEventListener("abort", onExtAbort);
      this._inflight.delete(ctl);
      settle();
    }
  }

  /** 具名账户同步校准（显式 account 必填）：三路快照成功才置一致，返回 ResyncResult。 */
  async resync(account: string, reason = "manual"): Promise<ResyncResult> {
    return this._resyncImpl(this._requireAccount(account), reason);
  }

  private async _resyncInternal(
    reason: string, isCurrent?: () => boolean, signal?: AbortSignal,
  ): Promise<ResyncResult | undefined> {
    if (this._marketOnly) {
      this._marketGapCount += 1;
      console.warn("[powerquant] 行情缺口无法完整补发，需自行回补", this._subscriptionChannel, reason);
      return;
    }
    return this._resyncImpl(undefined, reason, isCurrent, signal);
  }

  private async _resyncImpl(
    account: string | undefined, reason: string, isCurrent?: () => boolean, signal?: AbortSignal,
  ): Promise<ResyncResult> {
    this._setConsistent(false);
    const generation = this._syncGeneration;
    const alive = (): boolean =>
      generation === this._syncGeneration && !this._closed && !signal?.aborted && (!isCurrent || isCurrent());
    const failed: string[] = [];
    const errors: Record<string, string> = {};
    const qparams = account !== undefined ? { account } : undefined;
    const snapshot: Json = {
      reason, ts_client: 0, partial: true, failed, errors,
      accounts: [], positions: [], orders: [],
    };
    if (account !== undefined) snapshot.account = account;
    const paths = [
      ["accounts", "/api/v1/funds", "accounts", ACCOUNT_VIEW_REQUIRED_KEYS],
      ["positions", "/api/v1/positions", "positions", POSITION_ROW_REQUIRED_KEYS],
      ["orders", "/api/v1/orders", "orders", ORDER_REQUIRED_KEYS],
    ] as const;
    await Promise.all(paths.map(async ([key, path, field, keys]) => {
      try {
        snapshot[key] = rowsOf(await this._restGetRaw(path, qparams, signal), field, keys, path);
      } catch (e) {
        failed.push(key); // 三路任一失败 → 不一致态（不吞失败）
        errors[key] = e instanceof Error ? `${e.name}: ${e.message}` : String(e);
        snapshot[key] = [];
      }
    }));
    const ok = failed.length === 0;
    snapshot.ts_client = Date.now();
    snapshot.partial = !ok;
    if (!alive()) return snapshot as unknown as ResyncResult;
    const typed = snapshot as unknown as ResyncResult;
    for (const fn of this._resyncHandlers) {
      if (!alive()) return typed;
      await fn(typed);
    }
    if (alive()) this._setConsistent(ok);
    return typed;
  }

  private _setConsistent(value: boolean): void {
    if (!value) this._invalidateTicket();
    if (value === this._consistent) return;
    this._consistent = value;
    for (const fn of this._stateHandlers) safeCall(fn, value);
  }

  // ------------------------------------------------------------ 下单 / 查询


  private _invalidateTicket(): void {
    this._syncGeneration++;
    this._ticket = null;
    this._orderSnapshot = null;
  }

  private _checkSyncGeneration(generation: number): void {
    if (generation !== this._syncGeneration || !this._consistent || this._silent ||
        this._closed || (this._identity && !this._ws)) {
      throw new InconsistentStateError("交易会话已变更，须重新校准后下单");
    }
  }

  /**
   * 读权限连接不需要签票。REST-only 无事件流，每笔均重新核对原子快照。
   * forceNew=true（显式重试）：有效 WS 连接下也不复用旧票，走完整签票。
   */
  private async _orderTicket(generation: number, forceNew = false): Promise<string> {
    this._checkSyncGeneration(generation);
    if (this._signing) throw new InconsistentStateError("交易快照校准中，禁止并发或回调内下单");
    if (!forceNew && this._ws && this._ticket && this._ticket.expires > Date.now() + 5000) {
      return this._ticket.id;
    }
    this._signing = true;
    try {
      const transport = this._ws ? "ws" : "rest";
      const session = this._session;
      const init = await this._restCmd("sync_init", { session, transport });
      this._checkSyncGeneration(generation);
      const { watermark_seq: seq, epoch } = init;
      const rows = init.snapshot as Json | undefined;
      if (init.session !== session || init.transport !== transport ||
          typeof seq !== "number" || !Number.isSafeInteger(seq) || seq < 0 ||
          typeof epoch !== "number" || !Number.isSafeInteger(epoch) || epoch < 0 ||
          !rows || !["accounts", "positions", "orders", "trades"].every((k) => Array.isArray(rows[k]))) {
        throw new InconsistentStateError("sync_init 未返回完整的当前会话快照");
      }
      const snapshot: Json = {
        ...rows, reason: "sync_init", watermark_seq: seq, epoch, as_of_ms: init.as_of_ms,
        ts_client: Date.now(), partial: false, failed: [], errors: {},
      };
      for (const fn of this._resyncHandlers) {
        await fn(snapshot as unknown as ResyncResult);
        this._checkSyncGeneration(generation);
      }
      // 只确认原子快照覆盖的水位，不能拿尚未处理完的 _lastSeq 签票。
      const params: Json = { session, applied_seq: seq };
      if (transport === "rest") params.mode = "snapshot_only";
      const result = await this._restCmd("sync_confirm", params);
      this._checkSyncGeneration(generation);
      const t = result.sync_ticket as Json | undefined;
      if (result.consistent !== true || !t || t.session !== session ||
          t.watermark_seq !== seq || t.epoch !== epoch ||
          typeof t.ticket_id !== "string" || isBlank(t.ticket_id) ||
          typeof t.expires_at !== "number" || !Number.isSafeInteger(t.expires_at) ||
          t.expires_at <= Date.now()) {
        throw new InconsistentStateError("同步票据失效或与快照不匹配");
      }
      this._orderSnapshot = snapshot;
      this._ticket = { id: t.ticket_id, expires: t.expires_at };
      return t.ticket_id;
    } catch (e) {
      if (generation === this._syncGeneration) this._setConsistent(false);
      throw e;
    } finally {
      this._signing = false;
    }
  }

  /**
   * 唯一幂等下单入口。offset 显式必填（无默认 open 本地补齐；null = wire 不发键，
   * 股票省略由服务端按 direction 派生）；票据由 SDK 内部自动签发/续期。
   * 交易会话未连接 → `PlaceOrderError(code="trading_session_offline")`；
   * 分歧窗口自动按键对账，仍未知抛 `UnknownOutcomeError`（携带同一 RetryContext，
   * 不自动补发；先按原账户+原键复核，再同上下文同键重试）。
   */
  async placeOrder(p: PlaceOrderParams): Promise<PlaceReceipt> {
    return this._placeOrder(p);
  }

  private issueContext(p: OrderParams): RetryContext {
    const ctx = contextOf(p);
    this._issuedContexts.add(ctx);
    return ctx;
  }

  private async _placeOrder(
    p: PlaceOrderParams, existingContext?: RetryContext,
  ): Promise<PlaceReceipt> {
    this._checkSilent("place_order");
    if (!this._consistent) {
      throw new InconsistentStateError("事件流未一致（缺口补发/重同步未完成）——状态一致前禁止下单");
    }
    if (typeof p.direction !== "string" || !p.direction.trim()) {
      throw new PQError("placeOrder 必须提供非空 direction");
    }
    if (p.offset !== null && (typeof p.offset !== "string" || !p.offset.trim())) {
      throw new PQError("offset 须为非空字符串或 null（期货显式必填；股票省略由服务端派生）");
    }
    if (["source", "sync_ticket", "syncTicket"].some((k) => k in (p as unknown as Json))) {
      throw new PQError("placeOrder 不再接受 source / sync_ticket / syncTicket：来源与票据由服务端绑定/签发");
    }
    const cid = validateClientOrderId(p.clientOrderId === undefined ? this._cid() : p.clientOrderId);
    const orderType = p.orderType ?? "gfd";
    const rawPrice = p.price;
    if (rawPrice === null || rawPrice === undefined) {
      if (orderType !== "market") {
        throw new PQError("非市价单须提供 price（市价单 orderType='market' 可 price=null）");
      }
    } else if (typeof rawPrice !== "number" || !Number.isFinite(rawPrice)) {
      throw new PQError("price 须为有限数字或 null");
    }
    const params: OrderParams = {
      account: p.account, inst: p.inst, direction: p.direction,
      offset: p.offset, orderType,
      price: rawPrice ?? null, volume: p.volume, clientOrderId: cid,
    };
    const wire = wireParams(params);
    const context = existingContext ?? this.issueContext(params);
    // 签票超时尚未下单，不得进入下单结果未知的对账分支。
    const generation = this._syncGeneration;
    const ticket = await this._orderTicket(generation, existingContext !== undefined);
    if (isBlank(ticket)) {
      throw new InconsistentStateError("同步票据须为非空 ticket_id 字符串");
    }
    this._checkSyncGeneration(generation);
    let data: Json;
    try {
      data = await this._restCmd("place_order", { ...wire, sync_ticket: ticket });
    } catch (e) {
      if (e instanceof GateDeniedError) throw e;
      const err = this._toPlaceError(e, cid);
      if (err.code === "inconsistent" && generation === this._syncGeneration) this._setConsistent(false);
      if (this._closed) throw err;
      if (DIVERGENT_CODES.has(err.code)) return this._reconcile(cid, params, context);
      throw err;
    }
    const receipt = parsePlaceResponse(data, params, context);
    if (receipt) return receipt;
    return this._reconcile(cid, params, context);
  }

  /** 持原单重试上下文同键同参重试；只接受本客户端签发的 RetryContext。 */
  async retryPlaceOrder(context: RetryContext): Promise<PlaceReceipt> {
    if (arguments.length > 1) {
      throw new PQError("retryPlaceOrder 不接受覆盖参数（同键重试须原单原参）");
    }
    if (!isRetryContext(context) || !this._issuedContexts.has(context)) {
      throw new PQError(
        "retryPlaceOrder 仅接受本客户端 SDK 签发且未改写的 RetryContext（拒绝副本/重建/改键）",
      );
    }
    return this._placeOrder({
      account: context.account, inst: context.inst, direction: context.direction,
      offset: context.offset, orderType: context.orderType, price: context.price,
      volume: context.volume, clientOrderId: context.clientOrderId,
    }, context);
  }

  private _toPlaceError(e: unknown, cid: string): PlaceOrderError {
    if (e instanceof PlaceOrderError) { e.clientOrderId = cid; return e; }
    if (e instanceof CommandError) {
      return e.code === "inconsistent"
        ? new PlaceOrderInconsistentError(e.code, e.message, cid, e.details, e.suggestion)
        : new PlaceOrderError(e.code, e.message, cid, e.details, e.suggestion);
    }
    return new PlaceOrderError("unknown", str(e), cid);
  }

  private async _reconcile(
    cid: string, p: OrderParams, context: RetryContext,
  ): Promise<PlaceReceipt> {
    let row: Json;
    try {
      row = await this.getOrderByClientId(p.account, cid); // 用原单账户，不从 cid 拆
    } catch (e) {
      const code = e instanceof CommandError ? e.code : "unknown";
      throw new UnknownOutcomeError(
        cid, code === "empty" ? "按键查询无记录（受理镜像未建）" : `按键查询失败（${code}）`, context,
      );
    }
    if (!row || typeof row !== "object" || Array.isArray(row)) {
      throw new UnknownOutcomeError(cid, "按键查询应答非对象", context);
    }
    if (row.account !== p.account || row.client_order_id !== cid) {
      throw new UnknownOutcomeError(
        cid, "按键查询行身份与请求不一致（account/client_order_id 错配）", context,
      );
    }
    const state = typeof row.state === "string" ? row.state : "";
    if (REJECTED_STATES.has(state)) throw rejectedOrderError(state, p, row);
    if (KNOWN_ORDER_STATES.has(state)) {
      if (typeof row.order_ref !== "string" || !row.order_ref ||
          typeof row.source !== "string" || !row.source) {
        throw new UnknownOutcomeError(cid, "按键查询行缺 order_ref/source", context);
      }
      return receiptOf(row, p, context, true);
    }
    throw new UnknownOutcomeError(cid, `按键查询状态 ${state || "unknown"}`, context);
  }

  async getOrderByClientId(account: string, clientOrderId: string): Promise<Json> {
    return this._restCmd("get_order_by_client_id", { account: this._requireAccount(account), client_order_id: clientOrderId });
  }

  async getOrder(account: string, orderId: string): Promise<Order> {
    const acct = this._requireAccount(account);
    const oid = this._requireOrderId(orderId);
    return requireOneRow<Order>(await this._restCmd("get_order", { account: acct, order_id: oid }), ORDER_REQUIRED_KEYS, "getOrder");
  }

  async cancelOrder(account: string, orderId: string): Promise<Json> {
    return this._restCmd("cancel_order", { account: this._requireAccount(account), order_id: this._requireOrderId(orderId) });
  }

  /** 指定账户资金视图（AccountView 行，GET /api/v1/funds?account=）。 */
  async getAccounts(account: string): Promise<AccountView[]> {
    return this.getFunds(account);
  }

  async getFunds(account: string): Promise<AccountView[]> {
    const acct = this._requireAccount(account);
    return rowsOf<AccountView>(await this._restGet("/api/v1/funds", { account: acct }), "accounts", ACCOUNT_VIEW_REQUIRED_KEYS, "getFunds");
  }

  async getPositions(account: string): Promise<PositionRow[]> {
    const acct = this._requireAccount(account);
    return rowsOf<PositionRow>(await this._restGet("/api/v1/positions", { account: acct }), "positions", POSITION_ROW_REQUIRED_KEYS, "getPositions");
  }

  async getPositionDetails(account: string): Promise<PositionDetail[]> {
    const acct = this._requireAccount(account);
    return rowsOf<PositionDetail>(await this._restGet("/api/v1/position_details", { account: acct }), "details", POSITION_DETAIL_REQUIRED_KEYS, "getPositionDetails");
  }

  async getAccountInstruments(account: string, channel: string): Promise<AccountInstrument[]> {
    const acct = this._requireAccount(account);
    const ch = this._requireChannel(channel);
    return rowsOf<AccountInstrument>(
      await this._restGet("/api/v1/account_instruments", { channel: ch, account: acct }),
      "instruments", ACCOUNT_INSTRUMENT_REQUIRED_KEYS, "getAccountInstruments",
    );
  }

  async getOrders(account: string, status?: string, source?: string): Promise<Order[]> {
    const acct = this._requireAccount(account);
    const params: Record<string, string> = { account: acct };
    if (status) params.status = status;
    if (source) params.source = source;
    return rowsOf<Order>(await this._restGet("/api/v1/orders", params), "orders", ORDER_REQUIRED_KEYS, "getOrders");
  }

  async getTrades(account: string): Promise<Trade[]> {
    const acct = this._requireAccount(account);
    return rowsOf<Trade>(await this._restGet("/api/v1/trades", { account: acct }), "trades", TRADE_REQUIRED_KEYS, "getTrades");
  }

  private _requireAccount(account: string): string {
    if (typeof account === "string" && account.trim()) return account.trim();
    throw new PQError(`account 必填且须为非空字符串（显式账户 label），收到 ${String(account)}`);
  }

  private _requireOrderId(orderId: string): string {
    if (typeof orderId === "string" && orderId.trim()) return orderId.trim();
    throw new PQError(`order_id 必填且须为非空字符串，收到 ${String(orderId)}`);
  }

}

