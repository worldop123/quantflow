import { NextResponse, type NextRequest } from "next/server";
import { jwtVerify } from "jose";

/**
 * 服务端鉴权中间件(SC-2):在 HTML 下发前校验登录态,覆盖全部需登录的业务页面。
 *
 * 背景:此前仅 /admin/* 在服务端鉴权,其余业务页(/positions /traders /balance 等)
 * 只靠客户端 useAuth 兜底,SSR 阶段页面骨架 HTML 已下发(M14:泄露 UI 结构 +
 * 未登录用户可看到页面框架)。本 middleware 在服务端硬拦截全部需登录路由:
 *
 * - cookie cc_auth 镜像 access_token(httpOnly,前端 JS 读不到;由后端 login/refresh
 *   双写 Set-Cookie 下发)
 * - jose 在 Edge runtime 验签 HS256(与后端 python-jose 共享同一 SECRET_KEY;
 *   jsonwebtoken 依赖 Node crypto 在 Edge 不可用,故选 jose)
 *
 * 鉴权决策(按路径分流):
 * - /admin/*:需 role === "super_admin",否则 redirect /forbidden
 * - /dev/*:需 role ∈ {super_admin, developer},否则 redirect /forbidden
 * - 其余匹配路由:仅需有效 token(任意 role),无 token / 验签失败 → redirect /login
 *
 * 公开路由(matcher 排除,不进 middleware):
 *   / /market /login /register /forgot-password /reset-password /verify-email
 *   /forbidden /oauth /debug-cookies /api/* /_next/* /icon.svg /favicon* /robots.txt
 *
 * 密钥配置:process.env.AUTH_JWT_SECRET 必须等于后端 SECRET_KEY(见 docker-compose
 * frontend service 的 AUTH_JWT_SECRET: ${SECRET_KEY} / 本地 frontend/.env.local)。
 *
 * H20(2026-07-26):未配置密钥时 fail-closed(原 fail-open 导致鉴权完全失效)。
 * 生产环境返回 500 防止无鉴权访问;开发环境降级放行 + 告警(便于本地未配置时调试)。
 * M14(2026-07-26):matcher 从仅 /admin/:path* 扩展到全部需登录业务页,
 *   阻止 SSR 阶段未登录用户看到业务页骨架。
 */

const AUTH_COOKIE_NAME = "cc_auth";

export async function middleware(request: NextRequest) {
  const secret = process.env.AUTH_JWT_SECRET;
  if (!secret) {
    // H20:未配置密钥 —— 生产 fail-closed(500),开发降级放行 + 告警。
    if (process.env.NODE_ENV === "production") {
      return new NextResponse(
        JSON.stringify({ error: "AUTH_JWT_SECRET 未配置,服务端鉴权不可用" }),
        { status: 500, headers: { "Content-Type": "application/json" } },
      );
    }
    console.error(
      "[middleware] AUTH_JWT_SECRET 未配置,服务端鉴权未生效(开发降级放行)。" +
        "请在 frontend/.env.local 设置与后端 SECRET_KEY 相同的值。",
    );
    return NextResponse.next();
  }

  const path = request.nextUrl.pathname;
  const isAdmin = path.startsWith("/admin");
  const isDev = path.startsWith("/dev");

  const token = request.cookies.get(AUTH_COOKIE_NAME)?.value;
  if (!token) {
    // 未登录:跳登录页(保留 from 参数便于登录后回跳)
    const url = new URL("/login", request.url);
    url.searchParams.set("from", isAdmin ? "admin" : "app");
    return NextResponse.redirect(url);
  }

  let payload;
  try {
    ({ payload } = await jwtVerify(token, new TextEncoder().encode(secret), {
      algorithms: ["HS256"],
    }));
  } catch (err: unknown) {
    // 区分"JWT 过期"与"签名无效/格式错误":
    // - JWT 过期(ERR_JWT_EXPIRED):cookie 仍在 = 用户本轮会话已建立过。
    //   access_token 30min 过期,但 localStorage 的 refresh_token(7 天)仍有效。
    //   放行 → 页面加载后客户端 API 拦截器检测到 401 → 用 refresh_token 换新
    //   access_token + 新 cc_auth cookie(后端 /refresh 双写)。避免"cookie 过期
    //   但 localStorage 仍有 token"导致的 / ↔ /login 死循环。
    // - 签名无效/格式错误:cookie 被篡改或伪造,清 cookie + 跳登录。
    const code = (err as { code?: string })?.code;
    if (code === "ERR_JWT_EXPIRED") {
      return NextResponse.next();
    }
    const url = new URL("/login", request.url);
    url.searchParams.set("from", isAdmin ? "admin" : "app");
    const res = NextResponse.redirect(url);
    res.cookies.delete(AUTH_COOKIE_NAME);
    return res;
  }

  // 角色分级:/admin 仅 super_admin;/dev 需 developer 或 super_admin;其余仅需有效 token
  if (isAdmin && payload.role !== "super_admin") {
    return NextResponse.redirect(new URL("/forbidden", request.url));
  }
  if (
    isDev &&
    payload.role !== "super_admin" &&
    payload.role !== "developer"
  ) {
    return NextResponse.redirect(new URL("/forbidden", request.url));
  }
  return NextResponse.next();
}

export const config = {
  // M14:拦截全部需登录的业务路由。用负向先行断言排除公开路由与静态资源,
  // 其余路径(含 / /account /positions /traders /admin/* /dev/* 等)均进 middleware。
  // 公开:根 / / /market / /login / /register / /forgot-password / /reset-password /
  //       /verify-email / /forbidden / /oauth / /debug-cookies / /api/* / /_next/* /
  //       /icon.svg / /favicon* / /robots.txt
  matcher: [
    "/((?!api|_next/static|_next/image|favicon|icon\\.svg|robots\\.txt|login|register|forgot-password|reset-password|verify-email|forbidden|oauth|debug-cookies|market).*)",
  ],
};
