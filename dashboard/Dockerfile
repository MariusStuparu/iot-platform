# ── Build stage ───────────────────────────────────────────────────────
FROM node:22-alpine AS build
WORKDIR /build

# Enable corepack so pnpm version is taken from package.json#packageManager
RUN corepack enable

COPY dashboard/package.json dashboard/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY dashboard/index.html dashboard/vite.config.mjs ./
COPY dashboard/src ./src

# VITE_API_BASE intentionally left unset — nginx proxies API routes internally
RUN pnpm build

# ── Serve stage ───────────────────────────────────────────────────────
FROM nginx:alpine
COPY --from=build /build/dist /usr/share/nginx/html
COPY dashboard/nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80