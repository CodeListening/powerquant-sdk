/** SDK 错误类型（fail-visible；与 Python 同形）。 */

export type Json = Record<string, unknown>;

export class PQError extends Error {
  constructor(message: string) {
    super(message);
    this.name = new.target.name;
  }
}

/** 通用命令失败（信封 ok=false；code/message/details/suggestion 原样透出）。 */
export class CommandError extends PQError {
  readonly code: string;
  readonly cmd: string | null;
  readonly details: Json | null;
  readonly suggestion: string | null;

  constructor(
    code: string,
    message: string,
    cmd: string | null = null,
    details: Json | null = null,
    suggestion: string | null = null,
  ) {
    super(message);
    this.code = code;
    this.cmd = cmd;
    this.details = details && typeof details === "object" && !Array.isArray(details) ? details : null;
    this.suggestion = typeof suggestion === "string" ? suggestion : null;
  }
}

/** 目标通道 / 当前桌面端不支持该能力（code == "unsupported"；message 原样透传服务端文案）。 */
export class UnsupportedFeatureError extends CommandError {}

/** SDK 本地协议 / DTO 形状错误（信封或 canonical DTO 缺必填键、类型错配；非 wire 码位、非能力不支持）。 */
export class ProtocolError extends CommandError {
  constructor(message: string, cmd: string | null = null, details: Json | null = null) {
    super("protocol_error", message, cmd, details);
  }
}

/** 本地参数异常：显式 channel 缺失或为空白（请求发出前；与 UnsupportedFeatureError 分离）。 */
export class ChannelRequiredError extends PQError {}

/** 下单专用错误（带本次幂等键与 details；code 含 risk_rejected/malformed/trading_session_offline/inconsistent 等）。 */
export class PlaceOrderError extends CommandError {
  clientOrderId: string | null;

  constructor(
    code: string,
    message: string,
    clientOrderId: string | null = null,
    details: Json | null = null,
    suggestion: string | null = null,
  ) {
    super(code, message, "place_order", details, suggestion);
    this.clientOrderId = clientOrderId;
  }
}

/** 服务端 code=="inconsistent"：票据失效/过期/缺口/epoch 变——重同步后再试。 */
export class SyncInconsistentError extends CommandError {
  readonly resyncRequired = true;
  readonly resyncHint: string;
  readonly clientOrderId: string | null;

  constructor(
    code: string,
    message: string,
    cmd: string,
    details: Json | null = null,
    suggestion: string | null = null,
    clientOrderId: string | null = null,
  ) {
    super(code, message, cmd, details, suggestion);
    this.clientOrderId = clientOrderId;
    const hint = details && typeof details.resync_hint === "string" ? details.resync_hint : null;
    this.resyncHint = suggestion || hint || "请重新同步（sync_init → 应用快照 → sync_confirm）后再试";
  }
}

/** 下单被服务端 inconsistent 拒绝（仍是 PlaceOrderError，兼容既有捕获）。 */
export class PlaceOrderInconsistentError extends PlaceOrderError {
  readonly resyncRequired = true;
  readonly resyncHint: string;

  constructor(
    code: string,
    message: string,
    clientOrderId: string | null = null,
    details: Json | null = null,
    suggestion: string | null = null,
  ) {
    super(code, message, clientOrderId, details, suggestion);
    const hint = details && typeof details.resync_hint === "string" ? details.resync_hint : null;
    this.resyncHint = suggestion || hint || "请重新同步（sync_init → 应用快照 → sync_confirm）后再试";
  }
}

/** 下单结果未知（分歧窗口且对账仍未知）：携带原 RetryContext 与订单键，禁止换键自动补发。 */
export class UnknownOutcomeError extends PQError {
  readonly clientOrderId: string | null;
  readonly detail: string;
  readonly context: import("./client.js").RetryContext | null;
  readonly queryCmd = "get_order_by_client_id";

  constructor(
    clientOrderId: string | null,
    detail: string,
    context: import("./client.js").RetryContext | null = null,
  ) {
    super(`结果未知（${detail}）；按键查询对账后再以同一 clientOrderId 重试`);
    this.clientOrderId = clientOrderId;
    this.detail = detail;
    this.context = context;
  }
}

/** 一致性守卫拒绝（缺口补发 / full_resync 未校准）。 */
export class InconsistentStateError extends PQError {}

/** 身份闸拒绝（HTTP 401/403）；继承 CommandError，payload 字段与其余命令错误一致。
 *
 * `details` 原样保留（含 `reason`：`need_login` / `scope_denied` / `policy_unavailable` 等），
 * `reason` 属性便捷取 `details.reason`。403 `scope_denied` 属权限/权益问题，调用方不应循环重扫登录二维码。
 */
export class GateDeniedError extends CommandError {
  readonly reason: string | null;

  constructor(
    code: string,
    message: string,
    details: Json | null = null,
    suggestion: string | null = null,
  ) {
    super(code, message, null, details, suggestion);
    this.reason = details && typeof details.reason === "string" ? details.reason : null;
  }
}

/** 订阅品种数超上限（code == "subscription_limit"）。
 *
 * 容量上限非时间限流：须先退订释放名额后重试，不可按 `retry_after` 自动重试。
 * `details` 精确键：`scope` / `policy_version` / `limit_type:"subscription"` / `limit` /
 * `used_symbols` / `requested_new_symbols` / `channel?` / `op?`（无 `kind` 与 `retry_after*`）。
 */
export class SubscriptionLimitError extends CommandError {
  readonly limitType: string | null;
  readonly limit: number | null;
  readonly usedSymbols: number | null;
  readonly requestedNewSymbols: number | null;
  readonly policyVersion: number | null;

  constructor(
    code: string,
    message: string,
    cmd: string | null = null,
    details: Json | null = null,
    suggestion: string | null = null,
  ) {
    super(code, message, cmd, details, suggestion);
    const d = details ?? {};
    this.limitType = typeof d.limit_type === "string" ? d.limit_type : null;
    this.limit = typeof d.limit === "number" ? d.limit : null;
    this.usedSymbols = typeof d.used_symbols === "number" ? d.used_symbols : null;
    this.requestedNewSymbols = typeof d.requested_new_symbols === "number" ? d.requested_new_symbols : null;
    this.policyVersion = typeof d.policy_version === "number" ? d.policy_version : null;
  }
}

export function rspErrorPayload(rsp: Json): {
  code: string;
  message: string;
  details: Json | null;
  suggestion: string | null;
} {
  const err = rsp.error;
  if (err && typeof err === "object" && !Array.isArray(err)) {
    const e = err as Json;
    const details =
      e.details && typeof e.details === "object" && !Array.isArray(e.details)
        ? (e.details as Json)
        : null;
    return {
      code: typeof e.code === "string" ? e.code : "unknown",
      message: typeof e.message === "string" ? e.message : "",
      details,
      suggestion: typeof e.suggestion === "string" ? e.suggestion : null,
    };
  }
  return { code: "unknown", message: "", details: null, suggestion: null };
}
