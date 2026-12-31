/** powerquant 0.5.0 公开面（根面只保留客户端/配置/策略、事件信封、canonical DTO 与错误判别类）。 */

export const VERSION = "0.5.0";

export {
  PQClient, type PQClientOptions, type PlaceOrderParams,
  type RetryContext, type PlaceReceipt,
  type EventHandler, type ResyncHandler, type StateHandler, type MarketWatch,
} from "./client.js";
export {
  Strategy, type RunOptions,
} from "./strategy.js";
export {
  type Req, type Rsp, type Event, type SubscribeFilter,
} from "./protocol.js";
export {
  PQError, CommandError, ChannelRequiredError, PlaceOrderError, UnknownOutcomeError,
  InconsistentStateError, GateDeniedError, ProtocolError, UnsupportedFeatureError,
  SyncInconsistentError, PlaceOrderInconsistentError, SubscriptionLimitError,
} from "./errors.js";
export type {
  Direction, Offset, OrderType, OrderStatus, HedgeFlag, Period, AssetClass, CallPut,
  SnapshotSource, Permission, Tick, Bar, Instrument, Order, Trade, Position,
  PositionRow, PositionSnapshot, PositionDetail, Account, AccountView, RowMargin,
  RowCommission, AccountInstrument, SecurityRow, SecurityListPage, OrderMirror,
  DiscoverChannel, DiscoverAccount, DiscoverPermissions, DiscoverResult, ResyncResult, TradingRules,
  MdPermissionPolicy, MdPermissionPolicyView, MdPermissionSummary,
} from "./models.js";
