/** 幂等键生成器（0.3.0：种子 = session）：`<session>/<yyyymmdd>/<rand6>/<seq:04d>`。
 *
 * rand6 为进程启动随机因子（跨进程重启不撞旧单）；日期为北京时间交易日口径。
 * 含空白或超长前缀替换空白/截断并追加 8 位哈希，前缀按序号最大 20 位预留，
 * 保证完整键恒为 1~128 UTF-8 字节。
 */

const PREFIX_MAX = 128 - (1 + 8 + 1 + 6 + 1 + 20); // 序号最大预留 20 位
const WS_RE = /[\s\u0085]/g;
const enc = new TextEncoder();

function shortHash(s: string): string {
  let h = 0x811c9dc5;
  for (const b of enc.encode(s)) {
    h ^= b;
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

function truncateUtf8(s: string, maxBytes: number): string {
  let out = "";
  let n = 0;
  for (const ch of s) {
    const b = enc.encode(ch).length;
    if (n + b > maxBytes) break;
    out += ch;
    n += b;
  }
  return out;
}

function prefixOf(session: string): string {
  const slashFixed = session.replace(/\//g, "_");
  const cleaned = slashFixed.replace(WS_RE, "_");
  if (cleaned === slashFixed && cleaned.length > 0 && enc.encode(cleaned).length <= PREFIX_MAX) {
    return cleaned;
  }
  const digest = shortHash(session);
  const head = truncateUtf8(cleaned, PREFIX_MAX - 9) || "s";
  return `${head}_${digest}`;
}

export function createClientOrderIdGenerator(session: string): () => string {
  const prefix = prefixOf(session);
  const rand = Array.from(crypto.getRandomValues(new Uint8Array(3)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
  let seq = 0;
  return () => {
    const day = new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 10).replace(/-/g, "");
    const seqS = (++seq).toString().padStart(4, "0");
    const over = enc.encode(`${prefix}/${day}/${rand}/${seqS}`).length - 128;
    const p = over > 0 ? truncateUtf8(prefix, enc.encode(prefix).length - over) || "s" : prefix;
    return `${p}/${day}/${rand}/${seqS}`;
  };
}
