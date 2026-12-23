/** SDK 错误类型（fail-visible；与 Python 0.2.0 同形）。 */

export type Json = Record<string, unknown>;

export class PQError extends Error {
  constructor(message: string) {
    super(message);
    this.name = new.target.name;
  }
}

/** 通用命令失败（信封 ok=false；code/message 原样透出；code 含 malformed/forbidden/trading_session_offline 等）。 */
export class CommandError extends PQError {
  readonly code: string;
  readonly cmd: string;

  constructor(code: string, message: string, cmd: string) {
    super(message);
    this.code = code;
    this.cmd = cmd;
  }
}

/** 下单专用错误（带本次幂等键；code 含 risk_rejected/malformed/trading_session_offline 等）。 */
export class PlaceOrderError extends CommandError {
  clientOrderId: string | null;

  constructor(code: string, message: string, clientOrderId: string | null = null) {
    super(code, message, "place_order");
    this.clientOrderId = clientOrderId;
  }
}

/** 分歧窗口且对账仍未知：禁止换键自动补发。 */
export class UnknownOutcomeError extends PQError {
  readonly clientOrderId: string | null;
  readonly detail: string;

  constructor(clientOrderId: string | null, detail: string) {
    super(`结果未知（${detail}）；按键查询对账后再以同一 clientOrderId 重试`);
    this.clientOrderId = clientOrderId;
    this.detail = detail;
  }
}

/** 一致性守卫拒绝（缺口补发 / full_resync 未校准）。 */
export class InconsistentStateError extends PQError {}

/** 身份闸拒绝（HTTP 401/403）。 */
export class GateDeniedError extends PQError {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

export function rspErrorPayload(rsp: Json): { code: string; message: string } {
  const err = rsp.error;
  if (err && typeof err === "object") {
    const e = err as Json;
    return {
      code: typeof e.code === "string" ? e.code : "unknown",
      message: typeof e.message === "string" ? e.message : "",
    };
  }
  return { code: "unknown", message: "" };
}
