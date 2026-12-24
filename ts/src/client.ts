/** PQClient —— REST-first 命令面 + WS 事件流（信封 v1，REST/WS 正交）。
 *
 * - 命令/查询走 REST（POST /api/v1/cmd 同信封 + 既有 GET 面）；
 * - WS 只做 hello/subscribe/unsubscribe/ping + 事件流 + 断线补发；
 * - 一致性守卫：gap 补发 / full_resync 未校准前 placeOrder 本地拒绝。
 */

import {
  CommandError, GateDeniedError, InconsistentStateError, PlaceOrderError,
  PQError, UnknownOutcomeError, rspErrorPayload, type Json,
} from "./errors.js";
import {
  ENVELOPE_VERSION, buildHelloParams, buildSubscribeParams, newReqId, parseFrame,
  validateFilter, validatePattern, wsSubprotocols,
  type Event, type Rsp, type SubscribeFilter,
} from "./protocol.js";
import { createClientOrderIdGenerator } from "./idempotency.js";

const DIVERGENT_CODES = new Set(["timeout", "unreachable", "http_502", "http_503", "http_504"]);
const MD_SOURCES = new Set(["auto", "local", "official"]);
const WS_COMMANDS = new Set(["hello", "subscribe", "unsubscribe", "ping"]);
const ACCEPTED_STATES = new Set(["accepted", "submitted", "reported", "filled", "part_filled"]);

export interface PQClientOptions {
  baseUrl: string;
  wsUrl?: string;
  token?: string;
  /** 断线续传/幂等键前缀；缺省自动生成 pq-<8hex>。 */
  session?: string;
  requestTimeoutMs?: number;
  pingTimeoutMs?: number;
  mdSource?: string;
  fetchImpl?: typeof fetch;
  webSocketFactory?: (url: string, protocols?: string | string[]) => WebSocket;
}

export interface TokenCreateParams {
  id: string;
  name?: string;
  permission?: string;
  token?: string;
}

export interface TokenUpdateParams {
  id: string;
  name?: string;
  permission?: string;
  token?: string;
}

export interface PlaceOrderParams {
  account: string;
  inst: string;
  direction: string;
  offset?: string;
  orderType?: string;
  price?: number | null;
  volume: number;
  clientOrderId?: string;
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
  offset: string;
  orderType: string;
  price: number | null;
  volume: number;
}

export type EventHandler = (event: Event) => void | Promise<void>;
export type ResyncHandler = (snapshot: Json) => void | Promise<void>;
export type StateHandler = (consistent: boolean) => void | Promise<void>;

interface OrderParams {
  account: string;
  inst: string;
  direction: string;
  offset: string;
  orderType: string;
  price: number | null;
  volume: number;
  clientOrderId: string;
}

interface Pending {
  resolve: (data: Json) => void;
  reject: (err: Error) => void;
  timer: ReturnType<typeof setTimeout>;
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
    account: p.account, inst: p.inst, direction: p.direction, offset: p.offset,
    order_type: p.orderType, price: p.price ?? 0, // 服务端 market 单 0 = 参考最新价
    volume: p.volume, client_order_id: p.clientOrderId,
  };
}

function receiptOf(data: Json, p: OrderParams, reconciled = false): PlaceReceipt {
  return {
    orderRef: str(data.order_ref),
    clientOrderId: str(data.client_order_id ?? p.clientOrderId) || null,
    state: str(data.state ?? "accepted"),
    source: str(data.source),
    deduped: data.deduped === true,
    reconciled,
    raw: data,
    account: p.account, inst: p.inst, direction: p.direction,
    offset: p.offset, orderType: p.orderType, price: p.price, volume: p.volume,
  };
}

async function errMsg(rsp: Response): Promise<string> {
  try {
    const body = (await rsp.json()) as Json;
    return str(rspErrorPayload(body).message) || rsp.statusText;
  } catch {
    return rsp.statusText;
  }
}

function isTimeout(err: unknown): boolean {
  return err instanceof Error && (err.name === "TimeoutError" || err.name === "AbortError");
}

export class PQClient {
  readonly baseUrl: string;
  readonly wsUrl: string;
  readonly token?: string;
  readonly requestTimeoutMs: number;
  readonly pingTimeoutMs: number;
  readonly mdSource?: string;

  private readonly _opts: PQClientOptions;
  private readonly _fetchImpl: typeof fetch;
  private readonly _session: string;
  private readonly _cid: () => string;
  private readonly _eventHandlers: EventHandler[] = [];
  private readonly _resyncHandlers: ResyncHandler[] = [];
  private readonly _stateHandlers: StateHandler[] = [];
  private readonly _pending = new Map<string, Pending>();
  private readonly _inflight = new Map<AbortController, Promise<void>>();

  private _ws: WebSocket | null = null;
  private _topics: string[] = [];
  private _filter: SubscribeFilter | null = null;
  private _lastSeq = 0;
  private _replayRemaining = 0;
  private _identity: Json | null = null;
  private _consistent = false;
  private _silent = false;
  private _closed = false;
  private _pingTimer: ReturnType<typeof setTimeout> | null = null;
  private _reconnectTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(opts: PQClientOptions) {
    this._opts = opts;
    this.baseUrl = opts.baseUrl.replace(/\/$/, "");
    this.wsUrl = wsUrlOf(this.baseUrl, opts.wsUrl);
    this.token = opts.token;
    this.requestTimeoutMs = opts.requestTimeoutMs ?? 15000;
    this.pingTimeoutMs = opts.pingTimeoutMs ?? 30000;
    const md = opts.mdSource;
    if (md && !MD_SOURCES.has(md)) throw new PQError(`md_source 词表外（auto/local/official）: ${md}`);
    this.mdSource = md || undefined;
    this._session = opts.session || `pq-${crypto.randomUUID().replace(/-/g, "").slice(0, 8)}`;
    this._cid = createClientOrderIdGenerator(this._session);
    this._fetchImpl = opts.fetchImpl ?? globalThis.fetch;
  }

  get consistent(): boolean { return this._consistent; }
  /** 交易会话静默（channel_stopped → 仅心跳/保活，停下单与交易查询）。 */
  get silent(): boolean { return this._silent; }
  get lastSeq(): number { return this._lastSeq; }
  get identity(): Json | null { return this._identity; }
  get session(): string { return this._session; }
  get filter(): SubscribeFilter | null { return this._filter; }

  addEventHandler(fn: EventHandler): void { this._eventHandlers.push(fn); }
  addResyncHandler(fn: ResyncHandler): void { this._resyncHandlers.push(fn); }
  addStateHandler(fn: StateHandler): void { this._stateHandlers.push(fn); }

  // ------------------------------------------------------------ 生命周期

  async connect(topics: string[] = this._topics, filter?: SubscribeFilter | null): Promise<void> {
    for (const t of topics) validatePattern(t);
    this._topics = [...topics];
    // filter === undefined 时保留当前 filter（重连）；显式 null 清空；有值整体替换。
    if (filter !== undefined) {
      this._filter = filter === null ? null : validateFilter(filter);
    }
    this._closed = false;
    const protocols = wsSubprotocols(this.token);
    const factory = this._opts.webSocketFactory ?? ((u: string, p?: string | string[]) => new WebSocket(u, p));
    const ws = factory(this.wsUrl, protocols);
    this._ws = ws;
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        reject(new CommandError("timeout", "WS 连接超时", "connect"));
      }, this.requestTimeoutMs);
      ws.onopen = () => { clearTimeout(timer); resolve(); };
      ws.onerror = () => { clearTimeout(timer); reject(new CommandError("unreachable", "WS 连接失败", "connect")); };
      ws.onmessage = (ev) => this._onFrame(String(ev.data));
      ws.onclose = () => this._onClose();
      if (ws.readyState === ws.OPEN) { clearTimeout(timer); resolve(); }
    });
    const hello = buildHelloParams(this.mdSource);
    this._identity = await this.wsRequest("hello", hello);
    await this._subscribe();
    this._armPing();
  }

  async subscribe(topics: string[], filter?: SubscribeFilter | null): Promise<void> {
    for (const t of topics) validatePattern(t);
    this._topics = [...topics];
    this._filter = filter === undefined || filter === null ? null : validateFilter(filter);
    await this._subscribe();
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
  }

  async close(): Promise<void> {
    this._closed = true;
    this._clearTimers();
    const ws = this._ws;
    this._ws = null;
    if (ws) { try { ws.close(); } catch { /* 关闭失败不影响收尾 */ } }
    for (const p of this._pending.values()) {
      clearTimeout(p.timer);
      p.reject(new CommandError("unreachable", "客户端已关闭", "close"));
    }
    this._pending.clear();
    const inflight = [...this._inflight.entries()];
    for (const [ctl] of inflight) {
      try { ctl.abort(new DOMException("客户端已关闭", "AbortError")); } catch { ctl.abort(); }
    }
    await Promise.all(inflight.map(([, done]) => done));
    this._setConsistent(false);
  }

  // ------------------------------------------------------------ WS 帧泵

  private _subscribe(): Promise<Json> {
    const params = buildSubscribeParams(this._topics, this._session, {
      filter: this._filter,
      lastSeq: this._lastSeq,
    });
    return this.wsRequest("subscribe", params).then(async (rsp) => {
      await this._handleGap((rsp.gap && typeof rsp.gap === "object" ? rsp.gap : {}) as Json);
      return rsp;
    });
  }

  private async _handleGap(gap: Json): Promise<void> {
    const advice = gap.advice;
    if (!advice || advice === "none") { this._setConsistent(true); return; }
    if (advice === "replay") {
      const n = Number(gap.replayed ?? 0);
      this._replayRemaining = Number.isFinite(n) && n > 0 ? n : 0;
      this._setConsistent(this._replayRemaining === 0);
      // shortcut: replay 帧数由服务端给出，不自行审计内容；计数耗尽即恢复一致。
    } else if (advice === "full_resync") {
      this._setConsistent(false);
      await this.resync("full_resync");
    } else {
      console.warn("[powerquant] 未知 gap.advice，按 full_resync 保守校准:", advice);
      this._setConsistent(false);
      await this.resync("unknown-advice");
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
      if (!p) return;
      this._pending.delete(rsp.req_id);
      clearTimeout(p.timer);
      if (rsp.ok) p.resolve(rsp.data ?? {});
      else {
        const e = rspErrorPayload({ error: rsp.error });
        p.reject(new CommandError(e.code, e.message, rsp.cmd));
      }
      return;
    }
    const ev = frame as Event;
    // 控制面会话可用信号（desktop note_status → hq.channel:<id> push_direct）；
    // 不占补发计数、不进业务事件回调。
    if (ev.topic.startsWith("hq.channel:")) {
      const code = ev.data.code;
      if (code === "channel_stopped") {
        this._silent = true;
        this._setConsistent(false);
      } else if (code === "channel_resumed") {
        // 校准完成前保持静默（下单沿用卡 D trading_session_offline 快速失败）
        void this.resync("channel_resumed").then(() => {
          if (this._consistent) this._silent = false;
        });
      }
      return;
    }
    if (ev.seq > this._lastSeq) this._lastSeq = ev.seq;
    if (this._replayRemaining > 0) {
      if (ev.replay) {
        this._replayRemaining -= 1;
        if (this._replayRemaining === 0) this._setConsistent(true);
      } else {
        // 补发计数未满即见实时帧 → 保守转 REST 快照校准。
        this._replayRemaining = 0;
        void this.resync("replay-short");
      }
    }
    for (const fn of this._eventHandlers) safeCall(fn, ev);
  }

  private _onClose(): void {
    this._clearPing();
    if (!this._ws) return;
    this._ws = null;
    for (const p of this._pending.values()) {
      clearTimeout(p.timer);
      p.reject(new CommandError("unreachable", "WS 已断开", "ws"));
    }
    this._pending.clear();
    this._setConsistent(false);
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
      void this.connect().catch(() => this._scheduleReconnect());
    }, 500);
  }

  private wsRequest(cmd: string, params: Json): Promise<Json> {
    const ws = this._ws;
    if (!ws) return Promise.reject(new CommandError("unreachable", "WS 未连接", cmd));
    const reqId = newReqId();
    return new Promise<Json>((resolve, reject) => {
      const timer = setTimeout(() => {
        this._pending.delete(reqId);
        reject(new CommandError("timeout", "WS 应答超时", cmd));
      }, this.requestTimeoutMs);
      this._pending.set(reqId, { resolve, reject, timer });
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

  async restGet(path: string, params?: Record<string, string | number | boolean | null | undefined>): Promise<Json> {
    this._checkSilent();
    return this._restGetRaw(path, params);
  }

  private async _restGetRaw(path: string, params?: Record<string, string | number | boolean | null | undefined>): Promise<Json> {
    const url = new URL(path, `${this.baseUrl}/`);
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        if (v != null) url.searchParams.set(k, String(v));
      }
    }
    return this._requestHttp(url.toString(), { method: "GET" });
  }

  async restCmd(cmd: string, params: Json): Promise<Json> {
    this._checkSilent(cmd);
    const body = JSON.stringify({ v: ENVELOPE_VERSION, req_id: newReqId(), cmd, params });
    return this._requestHttp(new URL("/api/v1/cmd", `${this.baseUrl}/`).toString(), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
    });
  }

  private async _requestHttp(url: string, init: RequestInit): Promise<Json> {
    if (this._closed) throw new CommandError("unreachable", "客户端已关闭", "close");
    const headers = new Headers(init.headers);
    headers.set("Accept", "application/json");
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`); // REST 恒带；token 不进日志
    const ctl = new AbortController();
    let settle!: () => void;
    const done = new Promise<void>((resolve) => { settle = resolve; });
    this._inflight.set(ctl, done);
    const timer = setTimeout(() => {
      try { ctl.abort(new DOMException("请求超时", "TimeoutError")); } catch { ctl.abort(); }
    }, this.requestTimeoutMs);
    try {
      let rsp: Response;
      try {
        rsp = await this._fetchImpl(url, { ...init, headers, signal: ctl.signal });
      } catch (e) {
        if (this._closed) throw new CommandError("unreachable", "客户端已关闭", "close");
        if (isTimeout(e)) throw new CommandError("timeout", "请求超时", init.method ?? "GET");
        throw new CommandError("unreachable", str(e), init.method ?? "GET");
      }
      if (rsp.status === 401) throw new GateDeniedError("unauthorized", await errMsg(rsp));
      if (rsp.status === 403) throw new GateDeniedError("forbidden", await errMsg(rsp));
      if (!rsp.ok) throw new CommandError(`http_${rsp.status}`, `HTTP ${rsp.status}`, init.method ?? "GET");
      let body: Json;
      try { body = (await rsp.json()) as Json; } catch {
        if (this._closed) throw new CommandError("unreachable", "客户端已关闭", "close");
        throw new CommandError("malformed", "应答非 JSON", init.method ?? "GET");
      }
      if (!body || typeof body !== "object") throw new CommandError("malformed", "应答非信封", init.method ?? "GET");
      if (!body.ok) {
        const e = rspErrorPayload(body);
        throw new CommandError(e.code, e.message, str(body.cmd));
      }
      return body.data && typeof body.data === "object" ? (body.data as Json) : {};
    } finally {
      clearTimeout(timer);
      this._inflight.delete(ctl);
      settle();
    }
  }

  /** 通用命令（缺省 REST；ws transport 仅四个连接命令合法）。 */
  async request(cmd: string, params: Json = {}, opts: { transport?: "rest" | "ws" } = {}): Promise<Json> {
    if (opts.transport === "ws") {
      if (!WS_COMMANDS.has(cmd)) {
        throw new CommandError("malformed", `WS 仅支持 ${[...WS_COMMANDS].join("/")}`, cmd);
      }
      return this.wsRequest(cmd, params);
    }
    return this.restCmd(cmd, params);
  }

  async resync(reason: string): Promise<void> {
    const snapshot: Json = { reason };
    const failed: string[] = [];
    const errors: Record<string, string> = {};
    const paths = [
      ["accounts", "/api/v1/accounts", "accounts"],
      ["positions", "/api/v1/positions", "positions"],
      ["orders", "/api/v1/orders", "orders"],
    ] as const;
    await Promise.all(paths.map(async ([key, path, field]) => {
      try {
        const data = await this._restGetRaw(path);
        snapshot[key] = data[field] ?? [];
      } catch (e) {
        failed.push(key); // 三路任一失败 → 不一致态（不吞失败）
        errors[key] = e instanceof Error ? `${e.name}: ${e.message}` : String(e);
      }
    }));
    const ok = failed.length === 0;
    snapshot.partial = !ok;
    snapshot.failed = failed;
    snapshot.errors = errors;
    for (const fn of this._resyncHandlers) safeCall(fn, snapshot);
    this._setConsistent(ok);
  }

  private _setConsistent(value: boolean): void {
    this._consistent = value;
    for (const fn of this._stateHandlers) safeCall(fn, value);
  }

  // ------------------------------------------------------------ 下单 / 查询

  /**
   * 幂等下单。同键重试时 overrides 不生效（服务端去重返回原单），改价须换 clientOrderId。
   * 交易会话未连接（账户网关非 connected）→ 服务端前置快速失败
   * `PlaceOrderError(code="trading_session_offline")`（不占幂等键/不扣风控预留，
   * 不进分歧对账；按提示自动登录或 account_connect 后同键重试）。
   */
  async placeOrder(p: PlaceOrderParams): Promise<PlaceReceipt> {
    this._checkSilent("place_order");
    if (!this._consistent) {
      throw new InconsistentStateError("事件流未一致（缺口补发/重同步未完成）——状态一致前禁止下单");
    }
    const cid = p.clientOrderId ?? this._cid();
    const params: OrderParams = {
      account: p.account, inst: p.inst, direction: p.direction,
      offset: p.offset ?? "open", orderType: p.orderType ?? "gfd",
      price: p.price ?? null, volume: p.volume, clientOrderId: cid,
    };
    try {
      return receiptOf(await this.restCmd("place_order", wireParams(params)), params);
    } catch (e) {
      const err = this._toPlaceError(e, cid);
      if (this._closed) throw err;
      if (DIVERGENT_CODES.has(err.code)) return this._reconcile(cid, params);
      throw err;
    }
  }

  /** 持同一 clientOrderId 重试。同键重试时 overrides 不生效（服务端去重返回原单），改价须换 clientOrderId。 */
  async retryPlaceOrder(receipt: PlaceReceipt, overrides: Partial<PlaceOrderParams> = {}): Promise<PlaceReceipt> {
    const cid = receipt.clientOrderId;
    if (!cid) throw new CommandError("malformed", "重试须有 clientOrderId", "place_order");
    const base: PlaceOrderParams = {
      account: receipt.account, inst: receipt.inst, direction: receipt.direction,
      offset: receipt.offset, orderType: receipt.orderType, price: receipt.price,
      volume: receipt.volume, clientOrderId: cid,
    };
    return this.placeOrder({ ...base, ...overrides, clientOrderId: cid });
  }

  private _toPlaceError(e: unknown, cid: string): PlaceOrderError {
    if (e instanceof PlaceOrderError) { e.clientOrderId = cid; return e; }
    if (e instanceof CommandError) return new PlaceOrderError(e.code, e.message, cid);
    return new PlaceOrderError("unknown", str(e), cid);
  }

  private async _reconcile(cid: string, p: OrderParams): Promise<PlaceReceipt> {
    let row: Json;
    try {
      row = await this.getOrderByClientId(p.account, cid); // 用原单账户，不从 cid 拆
    } catch (e) {
      const code = e instanceof CommandError ? e.code : "unknown";
      throw new UnknownOutcomeError(cid, code === "empty" ? "按键查询无记录（受理镜像未建）" : `按键查询失败（${code}）`);
    }
    const state = str(row.state ?? "unknown");
    if (ACCEPTED_STATES.has(state)) return receiptOf(row, p, true);
    throw new UnknownOutcomeError(cid, `按键查询状态 ${state}`);
  }

  async getOrderByClientId(account: string, clientOrderId: string): Promise<Json> {
    return this.restCmd("get_order_by_client_id", { account, client_order_id: clientOrderId });
  }

  async getOrder(orderId: string): Promise<Json> {
    return this.restCmd("get_order", { order_id: orderId });
  }

  async cancelOrder(orderId: string): Promise<Json> {
    return this.restCmd("cancel_order", { order_id: orderId });
  }

  async getStrategies(): Promise<Json[]> {
    const data = await this.restCmd("get_strategies", {});
    return Array.isArray(data.strategies) ? (data.strategies as Json[]) : [];
  }

  // ------------------------------------------------------------ Token 管理（admin 级）

  /** 新建 token（admin；缺省 permission=readonly；id 新建执法）。 */
  async createToken(p: TokenCreateParams): Promise<Json> {
    const params: Json = { id: p.id };
    if (p.name !== undefined) params.name = p.name;
    if (p.permission !== undefined) params.permission = p.permission;
    if (p.token !== undefined) params.token = p.token;
    return this.restCmd("token_create", params);
  }

  /** 列出 token 行（admin；行不含 secret）。 */
  async getTokens(): Promise<Json[]> {
    const data = await this.restCmd("get_tokens", {});
    return Array.isArray(data.tokens) ? (data.tokens as Json[]) : [];
  }

  /** 更新 token 名称/权限/轮换密钥（admin；id 不可改）。 */
  async updateToken(p: TokenUpdateParams): Promise<Json> {
    const params: Json = { id: p.id };
    if (p.name !== undefined) params.name = p.name;
    if (p.permission !== undefined) params.permission = p.permission;
    if (p.token !== undefined) params.token = p.token;
    return this.restCmd("token_update", params);
  }

  /** 取 token 明文（admin 级唯一出声面；命令 token_secret_get）。 */
  async getTokenSecret(id: string): Promise<Json> {
    return this.restCmd("token_secret_get", { id });
  }

  /** 撤销 token（admin；墓碑保留、id 永不复用）。 */
  async revokeToken(id: string): Promise<Json> {
    return this.restCmd("token_revoke", { id });
  }

  /** 物理删除 token（admin；不留墓碑、id 可复用；保留/保护行拒）。 */
  async deleteToken(id: string): Promise<Json> {
    return this.restCmd("token_delete", { id });
  }

  async closePosition(p: { account: string; inst: string; volume?: number }): Promise<PlaceReceipt> {
    const positions = await this.getPositions(p.account);
    const row = positions.find((r) => r.inst === p.inst && Number(r.volume) > 0);
    if (!row || !row.direction) throw new CommandError("empty", `无 ${p.inst} 持仓`, "close_position");
    return this.placeOrder({
      account: p.account, inst: p.inst,
      direction: row.direction === "buy" ? "sell" : "buy",
      offset: "close", orderType: "market", price: null,
      volume: p.volume ?? Number(row.volume),
    });
  }

  async getAccounts(): Promise<Json[]> {
    return listOf(await this.restGet("/api/v1/accounts"), "accounts");
  }

  async getPositions(account?: string): Promise<Json[]> {
    return listOf(await this.restGet("/api/v1/positions", account ? { account } : undefined), "positions");
  }

  async getPositionDetails(account?: string): Promise<Json[]> {
    // 服务端键位为 details（与 positions 不同）。
    return listOf(await this.restGet("/api/v1/position_details", account ? { account } : undefined), "details");
  }

  async getAccountInstruments(channel = "ctp", account?: string): Promise<Json> {
    return this.restGet("/api/v1/account_instruments", account ? { channel, account } : { channel });
  }

  async getOrders(account?: string, status?: string, source?: string): Promise<Json[]> {
    const params: Record<string, string> = {};
    if (account) params.account = account;
    if (status) params.status = status;
    if (source) params.source = source;
    return listOf(await this.restGet("/api/v1/orders", params), "orders");
  }

  async getTrades(account?: string): Promise<Json[]> {
    return listOf(await this.restGet("/api/v1/trades", account ? { account } : undefined), "trades");
  }

  async quote(symbols: string): Promise<Json> {
    return this.restGet("/api/v1/quote", { symbols });
  }

  /**
   * 历史 K 线范围查询（REST GET /api/v1/kline）。
   * - limit 缺省 100；传 null 或显式 undefined 省略该键（不截断）。
   * - beginDate / endDate：epoch ms（非负整数，半开 [begin, end)），映射 wire begin_date/end_date；
   *   给值才进参数，beginDate > endDate 本地拒。
   * - source 词表 auto/local/official；词表外本地拒。
   * - 空结果返回 ok 空页（bars: []，actual_begin_ts/actual_end_ts 为 null），不抛 empty。
   */
  async kline(
    symbol: string,
    period = "M1",
    limit?: number | null,
    source?: string,
    beginDate?: number | null,
    endDate?: number | null,
  ): Promise<Json> {
    // 缺省（未传第 3 参）= 100；显式 undefined/null = 省略 limit 键（不截断）。
    const lim = arguments.length < 3 ? 100 : limit;
    if (lim != null && (typeof lim !== "number" || !Number.isInteger(lim) || lim < 1)) {
      throw new PQError(`limit 须为正整数: ${String(lim)}`);
    }
    if (beginDate != null && (typeof beginDate !== "number" || !Number.isInteger(beginDate) || beginDate < 0)) {
      throw new PQError(`begin_date 须为非负整数 epoch 毫秒: ${String(beginDate)}`);
    }
    if (endDate != null && (typeof endDate !== "number" || !Number.isInteger(endDate) || endDate < 0)) {
      throw new PQError(`end_date 须为非负整数 epoch 毫秒: ${String(endDate)}`);
    }
    if (beginDate != null && endDate != null && beginDate > endDate) {
      throw new PQError(`begin_date 不能晚于 end_date: ${beginDate} > ${endDate}`);
    }
    if (source && !MD_SOURCES.has(source)) throw new PQError(`source 词表外（auto/local/official）: ${source}`);
    const params: Record<string, string | number> = { symbol, period };
    if (lim != null) params.limit = lim;
    if (source) params.source = source;
    if (beginDate != null) params.begin_date = beginDate;
    if (endDate != null) params.end_date = endDate;
    return this.restGet("/api/v1/kline", params);
  }
}

function listOf(data: Json, key: string): Json[] {
  return Array.isArray(data[key]) ? (data[key] as Json[]) : [];
}
