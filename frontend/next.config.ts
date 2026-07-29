import type { NextConfig } from "next";
import createNextIntlPlugin from "next-intl/plugin";

// 接入 next-intl:默认读取 ./i18n/request.ts 作为请求配置(非路由模式)
const withNextIntl = createNextIntlPlugin();

// 后端服务地址(rewrites 代理目标)。
// - 本地开发:BACKEND_URL 默认 http://localhost:8000(由根目录 .env 的 BACKEND_PORT=8000 对齐)
// - Docker 部署:docker-compose 注入 BACKEND_URL=http://backend:8000(容器内服务名)
// rewrites 在 Next.js 服务端执行,需用 Next.js 进程可达的后端地址(非浏览器地址)。
const BACKEND_URL =
  process.env.BACKEND_URL ??
  process.env.NEXT_PUBLIC_API_BASE ??
  "http://localhost:8000";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // 启用 standalone 输出:多阶段 Docker 构建仅打包运行所需文件(不含 node_modules)。
  output: "standalone",
  // 性能优化:按需打包大型库,避免全量引入导致首屏 bundle 过大。
  // - lucide-react:数千图标,仅打包用到的
  // - echarts / echarts-for-react:图表库按需加载
  // - lightweight-charts:K 线图库按需加载
  experimental: {
    optimizePackageImports: [
      "lucide-react",
      "echarts",
      "echarts-for-react",
      "lightweight-charts",
    ],
  },
  // SC-2/solo-003:跨端口认证架构修复。
  // 前端 3000 与后端 8000 跨端口,后端 Set-Cookie 下发的 httpOnly cc_auth cookie
  // 默认 host-only 绑定到 8000,前端 3000 的 middleware.ts 读不到 → 管理端守卫失效/重定向循环。
  // 解法:Next.js rewrites 把 /api/* 与 /health 代理到后端,使浏览器看到的请求是同源(3000),
  // 后端 Set-Cookie 经代理返回时落到前端域(3000),middleware 即可读 cc_auth 验签。
  // 浏览器端 fetch 改走相对路径(见 lib/api.ts API_BASE 在浏览器端为空串)。
  // 注:rewrites 仅代理 HTTP,WebSocket 不走此通道(ws.ts 仍直连后端 + token 参数)。
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${BACKEND_URL}/api/:path*` },
      { source: "/health", destination: `${BACKEND_URL}/health` },
    ];
  },
  // H21:安全响应头(Content-Security-Policy / X-Frame-Options / HSTS 等)。
  // 原配置完全缺失,导致点击劫持 / MIME 嗅探 / 降级中间人等风险敞口。
  // CSP 采用中等强度:允许 'self' + inline(Turbopack/Next.js 运行时需要)+
  //   connect-src 含后端 API + WebSocket(行情/AI 决策实时推送)。
  // QF-P2-3(2026-07-26 修复):CSP 关键字 'self' 必须带单引号,否则浏览器将其视为
  //   字面源 "self"(不匹配任何域),导致所有 _next/static/chunks 脚本加载失败。
  async headers() {
    const isDev = process.env.NODE_ENV !== "production";
    // 开发环境放宽 script-src(Turbopack HMR / eval-source-map 需要 'unsafe-eval')
    const scriptSrc = isDev
      ? "'self' 'unsafe-inline' 'unsafe-eval'"
      : "'self' 'unsafe-inline'";
    return [
      {
        source: "/:path*",
        headers: [
          {
            key: "Content-Security-Policy",
            value: [
              `default-src 'self'`,
              `script-src ${scriptSrc}`,
              `style-src 'self' 'unsafe-inline'`,
              `img-src 'self' data: https: blob:`,
              `font-src 'self' data:`,
              `connect-src 'self' ws: wss: http://localhost:8000 http://127.0.0.1:8000`,
              `frame-ancestors 'none'`,
              `base-uri 'self'`,
              `form-action 'self'`,
              `object-src 'none'`,
            ].join("; "),
          },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          {
            key: "Strict-Transport-Security",
            value: "max-age=31536000; includeSubDomains",
          },
          { key: "X-DNS-Prefetch-Control", value: "off" },
        ],
      },
    ];
  },
};

export default withNextIntl(nextConfig);
