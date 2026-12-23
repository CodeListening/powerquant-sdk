import test from "node:test";
import assert from "node:assert/strict";

import { createClientOrderIdGenerator } from "../src/idempotency.js";

test("幂等键（session 种子）格式与序列递增", () => {
  const gen = createClientOrderIdGenerator("ma/cross");
  const first = gen();
  assert.match(first, /^ma_cross\/\d{8}\/[0-9a-f]{6}\/0001$/);
  assert.equal(gen().split("/")[3], "0002");
  assert.equal(first.split("/")[0], "ma_cross"); // / 洗涤为 _
});

test("跨进程重启不撞（启动随机因子）", () => {
  const a = createClientOrderIdGenerator("ma")();
  const b = createClientOrderIdGenerator("ma")();
  assert.notEqual(a.split("/")[2], b.split("/")[2]);
});
