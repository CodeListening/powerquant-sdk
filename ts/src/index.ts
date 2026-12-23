/** powerquant 0.4.0 公开面（BREAKING：交易类 topic 去 asset 前缀等；身份=token id）。 */

export const VERSION = "0.4.0";

export {
  PQClient, type PQClientOptions, type PlaceOrderParams, type PlaceReceipt,
  type TokenCreateParams, type TokenUpdateParams,
  type EventHandler, type ResyncHandler, type StateHandler,
} from "./client.js";
export {
  Strategy, type RunOptions,
} from "./strategy.js";
export {
  ENVELOPE_VERSION, ERROR_CODES, FILTER_KEYS, PERIODS, TOPIC_ASSETS, TOPIC_KINDS,
  WS_PROTOCOL, WS_TOKEN_PREFIX,
  b64urlNoPad, buildHelloParams, buildSubscribeParams, newReqId, parseFrame,
  validateFilter, validateTopic, validatePattern, wsSubprotocols,
  type SubscribeFilter, type Req, type Rsp, type Event,
} from "./protocol.js";
export {
  PQError, CommandError, PlaceOrderError, UnknownOutcomeError,
  InconsistentStateError, GateDeniedError, rspErrorPayload,
} from "./errors.js";
export { createClientOrderIdGenerator } from "./idempotency.js";
