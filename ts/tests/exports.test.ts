import test from "node:test";
import assert from "node:assert/strict";

import * as root from "../src/index.js";

test("根导出清单收敛（低层构造/词表/键生成/BarGenerator 与异常别名不根导出）", () => {
  assert.deepEqual(Object.keys(root).sort(), [
    "ChannelRequiredError",
    "CommandError",
    "GateDeniedError",
    "InconsistentStateError",
    "PQClient",
    "PQError",
    "PlaceOrderError",
    "PlaceOrderInconsistentError",
    "ProtocolError",
    "Strategy",
    "SubscriptionLimitError",
    "SyncInconsistentError",
    "UnknownOutcomeError",
    "UnsupportedFeatureError",
    "VERSION",
  ].sort());
});
