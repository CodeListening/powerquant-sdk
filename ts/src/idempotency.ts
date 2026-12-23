/** 幂等键生成器（0.3.0：种子 = session）：`<session>/<yyyymmdd>/<rand6>/<seq:04d>`。
 *
 * rand6 为进程启动随机因子（跨进程重启不撞旧单）；日期为北京时间交易日口径。
 */

export function createClientOrderIdGenerator(session: string): () => string {
  const prefix = session.replace(/\//g, "_");
  const rand = Array.from(crypto.getRandomValues(new Uint8Array(3)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
  let seq = 0;
  return () => {
    const day = new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 10).replace(/-/g, "");
    return `${prefix}/${day}/${rand}/${(++seq).toString().padStart(4, "0")}`;
  };
}
