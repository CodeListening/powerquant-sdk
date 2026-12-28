/** REST-first 下单示例：命令走 POST /api/v1/cmd，事件仍走 WS。 */
import { PQClient } from "../src/index.js";

const client = new PQClient({
  baseUrl: "http://127.0.0.1:9600",
  token: "<trade-token>", // 身份=token id：订单 source = strategy:<token-id>
  // REST 走 Bearer、WS 走 pq-token.* 子协议；token 永不进 URL（远程部署须 wss/TLS + 受控代理）。
  session: "demo/i-1",
});

// 一致性守卫：未校准前下单被拒；filter 可选（pre-seq，字段内 OR、字段间 AND）
await client.connect(["order:*", "trade:*"]);

const receipt = await client.placeOrder({
  account: "你的账户名", inst: "au2612.SHFE", direction: "buy", offset: "open",
  price: 3000, volume: 1,
});
console.log(receipt.orderRef, receipt.clientOrderId, receipt.source, receipt.state); // 受理 ≠ 成交

const row = await client.getOrderByClientId("你的账户名", String(receipt.clientOrderId));
if (typeof row.order_id === "string") await client.cancelOrder("你的账户名", row.order_id);
await client.close();
