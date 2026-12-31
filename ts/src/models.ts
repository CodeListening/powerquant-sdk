/** Canonical 模型与查询/事件 DTO（与桌面 `crates/model` 及查询行结构体同键名同形；键名 snake_case 不 reshape）。
 *
 * - 纯类型声明（`interface` / 联合类型），运行时仍是原对象，不剥可选键或 `extra`；
 * - `?: T` 表示 canonical `skip_serializing_if`（键可缺席）；`key: T | null` 表示键恒出、值可为 null；
 * - 本文件另导出内部校验函数（不从包根导出），供 `client.ts` 做严格 DTO 校验（失败抛 `ProtocolError`）。
 */

import { ProtocolError, type Json } from "./errors.js";

export type Direction = "buy" | "sell";
export type Offset = "open" | "close" | "close_today" | "close_yesterday";
export type OrderType = "gfd" | "fak" | "fok" | "market";
export type OrderStatus =
  | "signal" | "risk_pass" | "risk_rejected" | "submitted" | "reported"
  | "filled" | "cancelled" | "rejected" | "unknown";
export type HedgeFlag = "speculation" | "hedge" | "arbitrage";
export type Period = "M1" | "M2" | "M3" | "M4" | "M5" | "M10" | "M15" | "M30" | "M45" | "H1" | "H2" | "H3" | "H4" | "D1";
export type AssetClass = "stock" | "futures" | "index" | "fund" | "continuous" | "options";
export type CallPut = "call" | "put";
export type SnapshotSource = "broker" | "computed" | "mixed";
export type Permission = "readonly" | "trade" | "admin";

export interface Tick {
  symbol: string;
  ts: number;
  last: number;
  volume: number;
  amount: number | null;
  open_interest: number | null;
  bid_price1: number | null;
  bid_price2: number | null;
  bid_price3: number | null;
  bid_price4: number | null;
  bid_price5: number | null;
  ask_price1: number | null;
  ask_price2: number | null;
  ask_price3: number | null;
  ask_price4: number | null;
  ask_price5: number | null;
  bid_volume1: number | null;
  bid_volume2: number | null;
  bid_volume3: number | null;
  bid_volume4: number | null;
  bid_volume5: number | null;
  ask_volume1: number | null;
  ask_volume2: number | null;
  ask_volume3: number | null;
  ask_volume4: number | null;
  ask_volume5: number | null;
  channel: string;
  pre_settle?: number | null;
  pre_close?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  upper_limit?: number | null;
  lower_limit?: number | null;
  channel_id?: string;
  replay?: boolean;
  extra?: Record<string, unknown>;
}

export interface Bar {
  symbol: string;
  period: Period;
  ts: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  amount: number | null;
  open_interest: number | null;
  channel: string;
  replay?: boolean;
  extra?: Record<string, unknown>;
}

export interface Instrument {
  symbol: string;
  name: string;
  exchange: string;
  class: AssetClass;
  price_tick: number | null;
  multiplier: number | null;
  expire_date: string | null;
  strike_price: number | null;
  call_put: CallPut | null;
  underlying: string | null;
  extra?: Record<string, unknown>;
  lot_size?: number | null;
  board?: string | null;
}

export interface Order {
  order_id: string;
  order_ref: string;
  account: string;
  inst: string;
  direction: Direction;
  offset: Offset;
  order_type: OrderType;
  price: number;
  volume: number;
  traded_volume: number;
  avg_trade_price: number | null;
  status: OrderStatus;
  source: string;
  channel: string;
  ts: number;
  updated_ts: number;
  cause?: string | null;
  dry_run?: boolean;
  client_order_id?: string | null;
  sub_account?: string | null;
}

export interface Trade {
  trade_id: string;
  order_id: string;
  account: string;
  inst: string;
  direction: Direction;
  offset: Offset;
  price: number;
  volume: number;
  ts: number;
  sub_account?: string | null;
}

/** 模型 `Position`（model::trade::Position）。 */
export interface Position {
  account: string;
  inst: string;
  direction: Direction | null;
  volume: number;
  avg_price: number;
  today_position: number;
  margin: number;
  float_profit: number;
  yd_position: number;
  frozen: number;
  hedge: HedgeFlag | null;
  open_avg_price?: number | null;
  pre_settlement_price?: number | null;
  close_profit?: number | null;
  close_profit_by_date?: number | null;
  close_profit_by_trade?: number | null;
  commission?: number | null;
  pre_margin?: number | null;
  exchange_margin?: number | null;
  frozen_margin?: number | null;
  open_cost?: number | null;
  settlement_price?: number | null;
  trading_day?: string | null;
  open_volume?: number | null;
  close_volume?: number | null;
  open_amount?: number | null;
  close_amount?: number | null;
  comb_position?: number | null;
  comb_long_frozen?: number | null;
  comb_short_frozen?: number | null;
  margin_rate_by_money?: number | null;
  margin_rate_by_volume?: number | null;
  position_date?: number | null;
  sellable_qty?: number | null;
  locked_qty?: number | null;
  lock_reason?: string | null;
  cost_price?: number | null;
}

/** 查询行 `PositionRow`（`get_positions` 与 `position:*` payload 内行）。 */
export interface PositionRow {
  account: string;
  avg_price: number;
  direction: Direction;
  float_profit: number;
  frozen: number;
  has_last: boolean;
  inst: string;
  margin: number;
  position_model: string;
  today_position: number;
  volume: number;
  yd_position: number;
  close_amount?: number | null;
  close_profit?: number | null;
  close_profit_by_date?: number | null;
  close_profit_by_trade?: number | null;
  close_volume?: number | null;
  commission?: number | null;
  exchange_margin?: number | null;
  float_profit_computed?: number | null;
  frozen_margin?: number | null;
  hedge?: HedgeFlag | null;
  open_amount?: number | null;
  open_avg_price?: number | null;
  open_cost?: number | null;
  open_volume?: number | null;
  pnl_source?: string | null;
  pre_margin?: number | null;
  pre_settlement_price?: number | null;
  settlement_price?: number | null;
  trading_day?: string | null;
  sellable_qty?: number | null;
  locked_qty?: number | null;
  lock_reason?: string | null;
  cost_price?: number | null;
}

export interface PositionSnapshot {
  account: string;
  positions: PositionRow[];
  source: SnapshotSource;
  stale: boolean;
  as_of?: number | null;
}

export interface PositionDetail {
  account: string;
  inst: string;
  direction: Direction | null;
  hedge: HedgeFlag | null;
  trade_id: string;
  volume: number;
  open_price: number;
  open_date: string;
  trade_type: string;
  position_profit_by_date: number;
  position_profit_by_trade: number;
  close_profit_by_date: number;
  close_profit_by_trade: number;
  margin: number;
  exchange_margin: number;
  last_settlement_price: number;
  settlement_price: number;
  trading_day: string;
  comb_inst: string;
  close_volume?: number | null;
  close_amount?: number | null;
}

/** 模型 `Account`（带 `refreshed_at` / `stale`）。 */
export interface Account {
  account: string;
  trading_day: string;
  static_balance: number;
  dynamic_balance: number;
  available: number;
  margin: number;
  frozen: number;
  commission: number;
  close_profit: number;
  position_profit: number;
  market_value: number;
  refreshed_at: string;
  stale: boolean;
  as_of?: number | null;
  source?: SnapshotSource | null;
  session_epoch?: number | null;
}

/** 查询 DTO `AccountView`（`/api/v1/funds`、`get_accounts` 行；无 `stale` 键）。 */
export interface AccountView {
  account: string;
  available: number;
  close_profit: number;
  commission: number;
  dynamic_balance: number;
  frozen: number;
  margin: number;
  position_model: string;
  position_profit: number;
  static_balance: number;
  market_value: number;
  trading_day: string;
  source: SnapshotSource;
  as_of?: number | null;
  session_epoch?: number | null;
}

export interface RowMargin {
  long_by_money: number | null;
  short_by_money: number | null;
}

export interface RowCommission {
  open_by_money: number | null;
  open_by_volume: number | null;
  close_by_money: number | null;
  close_by_volume: number | null;
  close_today_by_money: number | null;
  close_today_by_volume: number | null;
  strike_by_money: number | null;
  strike_by_volume: number | null;
  source: string | null;
}

export interface AccountInstrument {
  symbol: string;
  name: string;
  exchange: string;
  product_class: string;
  product_id: string;
  expire_date: string;
  margin: RowMargin;
  commission: RowCommission;
  price_tick?: number | null;
  multiplier?: number | null;
}

/** `getInstruments`（wire `get_security_list`）的 `securities[]` 行（SecurityRowOut，非 canonical Instrument）。 */
export interface SecurityRow {
  symbol: string;
  name: string;
  exchange: string;
  kind: string;
  price_tick: number;
  lot_size: number;
  alias_of?: string;
}

export interface SecurityListPage {
  channel: string;
  gateway: string;
  data_date: string;
  total: number;
  offset: number;
  limit: number;
  securities: SecurityRow[];
  note?: string;
}

/** `getOrderByClientId` 幂等镜像行（`state` 是镜像真源键，非 Order.status）。 */
export interface OrderMirror {
  account: string;
  client_order_id: string;
  order_ref: string;
  source: string;
  state: string;
  order_id?: string | null;
  accepted_ms?: number;
}

export interface DiscoverChannel {
  id: string;
  type: string;
  label: string;
  display_name: string;
  status: string;
  connected: boolean;
  requires_login: boolean;
  ops: string[];
  ops_count: number;
  caps_count: number;
  latency_ms: number | null;
  last_data_ts: number | null;
}

export interface TradingRules {
  order_types: string[];
  offset_required: boolean;
  quantity_unit: string;
  simulation: boolean;
}

export interface DiscoverAccount {
  account_id?: string;
  status?: string;
  trading_rules?: TradingRules;
  id: string;
  type: string;
  label: string;
  enabled: boolean;
  ops: string[];
  ops_count: number;
}

export interface DiscoverPermissions {
  permission: string;
  local_session: boolean;
  visible_scopes: string[];
  accounts_visible: boolean;
}

export interface DiscoverResult {
  count: number;
  channels: DiscoverChannel[];
  accounts: DiscoverAccount[];
  permissions: DiscoverPermissions;
}

export interface ResyncResult {
  reason: string;
  ts_client: number;
  partial: boolean;
  failed: string[];
  errors: Record<string, string>;
  accounts: AccountView[];
  positions: PositionRow[];
  orders: Order[];
  account?: string;
  trades?: Trade[];
  watermark_seq?: number;
  epoch?: number;
  as_of_ms?: number | null;
}

// ------------------------------------------------------------ 内部运行时校验（不从包根导出）

export function rowValidator(requiredKeys: readonly string[]) {
  return (row: unknown): row is Json => {
    if (row === null || typeof row !== "object" || Array.isArray(row)) return false;
    const obj = row as Json;
    return requiredKeys.every((k) => Object.prototype.hasOwnProperty.call(obj, k));
  };
}

export const ORDER_REQUIRED_KEYS = [
  "order_id", "order_ref", "account", "inst", "direction", "offset", "order_type", "price",
  "volume", "traded_volume", "avg_trade_price", "status", "source", "channel", "ts", "updated_ts",
] as const;

export const POSITION_ROW_REQUIRED_KEYS = [
  "account", "avg_price", "direction", "float_profit", "frozen", "has_last",
  "inst", "margin", "position_model", "today_position", "volume", "yd_position",
] as const;

export const TRADE_REQUIRED_KEYS = [
  "trade_id", "order_id", "account", "inst", "direction", "offset", "price", "volume", "ts",
] as const;

export const ACCOUNT_VIEW_REQUIRED_KEYS = [
  "account", "available", "close_profit", "commission", "dynamic_balance", "frozen",
  "margin", "position_model", "position_profit", "static_balance", "market_value", "trading_day", "source",
] as const;

export const POSITION_DETAIL_REQUIRED_KEYS = [
  "account", "inst", "direction", "hedge", "trade_id", "volume", "open_price", "open_date", "trade_type",
  "position_profit_by_date", "position_profit_by_trade", "close_profit_by_date", "close_profit_by_trade",
  "margin", "exchange_margin", "last_settlement_price", "settlement_price", "trading_day", "comb_inst",
] as const;

export const ACCOUNT_INSTRUMENT_REQUIRED_KEYS = [
  "symbol", "name", "exchange", "product_class", "product_id", "expire_date", "margin", "commission",
] as const;

export const SECURITY_ROW_REQUIRED_KEYS = [
  "symbol", "name", "exchange", "kind", "price_tick", "lot_size",
] as const;

/** 严格提取列表字段并逐行校验 canonical 必填键（缺失/错型一律抛 ProtocolError，不静默 []）。 */
export function rowsOf<T>(data: unknown, key: string, requiredKeys: readonly string[], cmd: string): T[] {
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new ProtocolError(`${cmd} data 非对象`, cmd);
  }
  const list = (data as Json)[key];
  if (!Array.isArray(list)) {
    throw new ProtocolError(`${cmd} 响应缺列表键 ${key}（或类型非数组）`, cmd, { field: key });
  }
  for (let i = 0; i < list.length; i++) {
    const row = list[i];
    if (!rowValidator(requiredKeys)(row)) {
      throw new ProtocolError(`${cmd} 第 ${i} 行缺 canonical 必填键（${requiredKeys.join("/")}）`, cmd, {
        field: key, index: i, missing: requiredKeys.filter(
          (k) => !row || typeof row !== "object" || !Object.prototype.hasOwnProperty.call(row, k),
        ),
      });
    }
  }
  return list as T[];
}

export function requireOneRow<T>(data: unknown, requiredKeys: readonly string[], cmd: string): T {
  if (!rowValidator(requiredKeys)(data)) {
    throw new ProtocolError(`${cmd} 行缺 canonical 必填键`, cmd);
  }
  return data as T;
}

function isObj(v: unknown): v is Json {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}
function isStr(v: unknown): v is string { return typeof v === "string"; }
function isBool(v: unknown): v is boolean { return typeof v === "boolean"; }
function isInt(v: unknown): v is number { return typeof v === "number" && Number.isInteger(v); }
function isNumOrNull(v: unknown): boolean { return v === null || (typeof v === "number" && Number.isFinite(v)); }
function isIntOrNull(v: unknown): boolean { return v === null || isInt(v); }
function isStrArr(v: unknown): v is string[] { return Array.isArray(v) && v.every(isStr); }

/** 行情权限策略现行版/待生效版（5 键）。 */
export interface MdPermissionPolicy {
  policy_version: number;
  qps_per_sec: number;
  daily_limit: number;
  subscription_symbol_limit: number;
  effective_at_ms: number;
}

export const MD_POLICY_SOURCES = ["server", "cache", "default"] as const;

/** `get_md_permission_policy` 成功应答（13 键；无可用策略时服务端回 unreachable）。
 *
 * `policy` 必为 5 键策略对象（不得 null；容忍旧 `qps_burst` 等扩展键原样保留），
 * `pending` 同形或 null，`source` 仅 `server`/`cache`/`default`。
 */
export interface MdPermissionPolicyView {
  policy: MdPermissionPolicy;
  pending: MdPermissionPolicy | null;
  source: (typeof MD_POLICY_SOURCES)[number];
  policy_version: number;
  qps_per_sec: number;
  day: string;
  day_used: number;
  day_limit: number;
  subscription_symbol_limit: number;
  used_symbols: number;
  last_fetch_ms: number | null;
  last_fetch_ok: boolean | null;
  last_reject_reason: string | null;
}

/** `get_md_status` / `md_status` 的 `md_permission` 6 键摘要（无策略时六键全 0）。 */
export interface MdPermissionSummary {
  policy_version: number;
  qps_per_sec: number;
  day_limit: number;
  day_used: number;
  subscription_symbol_limit: number;
  used_symbols: number;
}

export const MD_PERMISSION_POLICY_KEYS = [
  "policy_version", "qps_per_sec", "daily_limit", "subscription_symbol_limit", "effective_at_ms",
] as const;

export const MD_PERMISSION_SUMMARY_KEYS = [
  "policy_version", "qps_per_sec", "day_limit", "day_used", "subscription_symbol_limit", "used_symbols",
] as const;

function validPolicy(p: unknown): boolean {
  if (!isObj(p)) return false;
  return MD_PERMISSION_POLICY_KEYS.every((k) => isInt(p[k]));
}

/** 严格校验 `get_md_permission_policy` 13 键应答（缺键/错型抛 ProtocolError，不静默补 0）。 */
export function parseMdPermissionPolicyView(data: unknown, cmd = "get_md_permission_policy"): MdPermissionPolicyView {
  const bad = (why: string): never => {
    throw new ProtocolError(`${cmd} 响应协议形状非法: ${why}`, cmd, { reason: why });
  };
  if (!isObj(data)) return bad("data 非对象");
  if (!("policy" in data)) bad("缺 policy 键");
  if (!validPolicy(data.policy)) bad("policy 须为 5 键策略对象（不得为 null）");
  if (!("pending" in data)) bad("缺 pending 键");
  if (data.pending !== null && !validPolicy(data.pending)) {
    bad("pending 须为 5 键策略对象或 null");
  }
  for (const k of [
    "policy_version", "qps_per_sec", "day_used", "day_limit",
    "subscription_symbol_limit", "used_symbols",
  ] as const) {
    if (!isInt(data[k])) bad(`${k} 缺失或非整数`);
  }
  if (!isStr(data.source) || !(MD_POLICY_SOURCES as readonly string[]).includes(data.source)) {
    bad("source 缺失或非 server/cache/default");
  }
  if (!isStr(data.day)) bad("day 缺失或非字符串");
  if (!("last_fetch_ms" in data) || !isIntOrNull(data.last_fetch_ms)) bad("last_fetch_ms 须为整数或 null");
  if (!("last_fetch_ok" in data) || (data.last_fetch_ok !== null && !isBool(data.last_fetch_ok))) {
    bad("last_fetch_ok 须为布尔或 null");
  }
  if (!("last_reject_reason" in data) ||
      (data.last_reject_reason !== null && !isStr(data.last_reject_reason))) {
    bad("last_reject_reason 须为字符串或 null");
  }
  return data as unknown as MdPermissionPolicyView;
}

/** 严格校验 GET /api/v1/discover 响应 DTO；残缺或类型错抛 ProtocolError（绝非 UnsupportedFeature）。 */
export function parseDiscover(data: unknown): DiscoverResult {
  const bad = (why: string): never => {
    throw new ProtocolError(`discover 响应协议形状非法: ${why}`, "discover", { reason: why });
  };
  if (!isObj(data)) return bad("data 非对象") as never;
  if (!isInt(data.count)) bad("count 缺失或非整数");
  if (!Array.isArray(data.channels)) bad("channels 缺失或非数组");
  if (!Array.isArray(data.accounts)) bad("accounts 缺失或非数组");
  if (!isObj(data.permissions)) bad("permissions 缺失或非对象");
  for (const [i, raw] of (data.channels as unknown[]).entries()) {
    if (!isObj(raw)) bad(`channels[${i}] 非对象`);
    const r = raw as Json;
    if (!isStr(r.id) || !isStr(r.type) || !isStr(r.label) || !isStr(r.display_name) || !isStr(r.status)) {
      bad(`channels[${i}] 字符串必填键缺失`);
    }
    if (!isBool(r.connected) || !isBool(r.requires_login)) bad(`channels[${i}] 布尔键缺失`);
    if (!isStrArr(r.ops)) bad(`channels[${i}].ops 非字符串数组`);
    if (!isInt(r.ops_count) || !isInt(r.caps_count)) bad(`channels[${i}] 计数键缺失`);
    if (!isNumOrNull(r.latency_ms) || !isIntOrNull(r.last_data_ts)) bad(`channels[${i}] latency/last_data 键缺失或类型错`);
  }
  for (const [i, raw] of (data.accounts as unknown[]).entries()) {
    if (!isObj(raw)) bad(`accounts[${i}] 非对象`);
    const r = raw as Json;
    if (!isStr(r.id) || !isStr(r.type) || !isStr(r.label)) bad(`accounts[${i}] 字符串必填键缺失`);
    if (!isBool(r.enabled) || !isStrArr(r.ops) || !isInt(r.ops_count)) bad(`accounts[${i}] 必填键类型错`);
    if (("account_id" in r && !isStr(r.account_id)) || ("status" in r && !isStr(r.status))) {
      bad("账户标识或状态类型错");
    }
    const rules = r.trading_rules;
    if ("trading_rules" in r && (!isObj(rules) || !isStrArr(rules.order_types) ||
        !isBool(rules.offset_required) || !isStr(rules.quantity_unit) || !isBool(rules.simulation))) {
      bad("账户 trading_rules 类型错");
    }
  }
  const p = data.permissions as Json;
  if (!isStr(p.permission) || !isBool(p.local_session) || !isStrArr(p.visible_scopes) || !isBool(p.accounts_visible)) {
    bad("permissions 必填键缺失或类型错");
  }
  return data as unknown as DiscoverResult;
}
