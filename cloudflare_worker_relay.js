/**
 * Cloudflare Worker Relay cho Discord API (Miễn phí 100.000 request/ngày)
 * Giải quyết triệt để lỗi HTTP 429 do IP dùng chung của Render bị Cloudflare Discord chặn.
 *
 * Cách triển khai nhanh (30 giây):
 * 1. Vào https://dash.cloudflare.com -> Workers & Pages -> Create -> Create Worker
 * 2. Dán toàn bộ code này -> bấm Deploy
 * 3. (Tùy chọn bảo mật) Vào Settings -> Variables -> thêm RELAY_SECRET = <chuỗi bí mật>
 * 4. Trên Render Dashboard (dat-manager-pro) -> Environment -> thêm:
 *      DISCORD_API_BASE = https://<ten-worker-cua-ban>.workers.dev
 *      DISCORD_RELAY_SECRET = <chuỗi bí mật giống bước 3 (nếu có)>
 */
export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    // Health check nhanh
    if (url.pathname === "/" || url.pathname === "/health") {
      return new Response(JSON.stringify({ ok: true, service: "discord-api-relay" }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }

    // Chỉ cho phép forward các đường dẫn Discord API (/api/...)
    if (!url.pathname.startsWith("/api/")) {
      return new Response("Forbidden path", { status: 403 });
    }

    // Kiểm tra secret header nếu có cấu hình RELAY_SECRET trên Worker
    if (env && env.RELAY_SECRET) {
      const provided = request.headers.get("X-Relay-Secret") || "";
      if (provided !== env.RELAY_SECRET) {
        return new Response("Unauthorized", { status: 401 });
      }
    }

    const targetUrl = `https://discord.com${url.pathname}${url.search}`;
    const fwdHeaders = new Headers(request.headers);
    fwdHeaders.delete("host");
    fwdHeaders.delete("cf-connecting-ip");
    fwdHeaders.delete("cf-ipcountry");
    fwdHeaders.delete("cf-ray");
    fwdHeaders.delete("cf-visitor");
    fwdHeaders.delete("x-forwarded-for");
    fwdHeaders.delete("x-forwarded-proto");
    fwdHeaders.delete("x-real-ip");
    fwdHeaders.delete("x-relay-secret");

    const init = {
      method: request.method,
      headers: fwdHeaders,
      redirect: "manual",
    };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = request.body;
    }

    const resp = await fetch(targetUrl, init);
    return new Response(resp.body, {
      status: resp.status,
      statusText: resp.statusText,
      headers: resp.headers,
    });
  },
};
