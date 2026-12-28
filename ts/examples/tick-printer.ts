/** WS 事件流最小示例：node examples 编译产物 或 浏览器直接打包。 */
import { PQClient } from "../src/index.js";

const client = new PQClient({
  baseUrl: "http://127.0.0.1:9600",
  token: "<token>", // 鉴权恒开：REST 自动带 Authorization: Bearer；WS 自动走 pq-token.<base64url> 子协议
  // token 永不进 URL；远程部署须 wss/TLS + 受控代理（默认仅 loopback）。
  session: "tick-printer/i-1", // 续传基线（缺省自动生成；非身份）
});

client.addEventHandler((event) => {
  if (event.topic.startsWith("fut.tick:")) console.log(event.topic, event.data);
});

await client.connect(["fut.tick:*"], undefined, "md:ctp:default"); // 行情订阅须显式 channel（改为本机实际通道）
// 进程退出前：await client.close()
