# ---------- Frontend Dockerfile (Next.js 15 standalone 多阶段) ----------
# 项目要求 Node>=20 + pnpm@9.12.3(见 package.json engines / packageManager)。

# ===== Stage 1: deps —— 安装依赖 =====
FROM node:20-alpine AS deps

RUN apk add --no-cache libc6-compat && \
    corepack enable && corepack prepare pnpm@9.12.3 --activate

WORKDIR /app

COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

# ===== Stage 2: builder —— 构建产物(standalone) =====
FROM node:20-alpine AS builder

RUN corepack enable && corepack prepare pnpm@9.12.3 --activate

WORKDIR /app

COPY --from=deps /app/node_modules ./node_modules
COPY . .

# 构建时注入 API 地址(NEXT_PUBLIC_* 会被内联到客户端产物)
# 后端固定 8000(SC-15 强制约束:后端只用 8000,容器内与宿主统一)。
# 注:浏览器端走相对路径 + Next.js rewrites 代理到后端(同源),不依赖此变量;
# 此变量主要供 SSR 端兜底读取。
ENV NEXT_PUBLIC_API_URL=http://localhost:8000 \
    NEXT_TELEMETRY_DISABLED=1

RUN pnpm build

# ===== Stage 3: runner —— 最小运行镜像 =====
FROM node:20-alpine AS runner

ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0 \
    TZ=Asia/Shanghai

RUN addgroup --system --gid 1001 nodejs && \
    adduser --system --uid 1001 nextjs

WORKDIR /app

# 复制 standalone 产物 + 静态资源 + public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static
COPY --from=builder --chown=nextjs:nodejs /app/public ./public

USER nextjs

EXPOSE 3000

CMD ["node", "server.js"]
