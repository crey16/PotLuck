# syntax=docker/dockerfile:1
#
# PotLuck web — Next.js standalone server.
#
# Build with DEPLOY_TARGET=container, which switches next.config.ts to
# `output: "standalone"` and to rewriting /api/* to API_ORIGIN.
#
# Build arguments are the ONLY configuration baked in, and all of them are
# public by construction:
#   - NEXT_PUBLIC_* are inlined into the browser bundle at build time, so they
#     must be present here, and anything in them is visible to every visitor.
#   - API_ORIGIN is compiled into the routes manifest (Next evaluates
#     rewrites() at build time, not when server.js starts), so changing where
#     /api goes means rebuilding the image.
# Server-only secrets (SUPABASE_SERVICE_ROLE_KEY, DATABASE_URL, ...) are never
# build arguments of this image; supply them at runtime if at all.

ARG NODE_VERSION=22

FROM node:${NODE_VERSION}-bookworm-slim AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

FROM node:${NODE_VERSION}-bookworm-slim AS builder
WORKDIR /app
ARG NEXT_PUBLIC_SUPABASE_URL
ARG NEXT_PUBLIC_SUPABASE_ANON_KEY
ARG NEXT_PUBLIC_SITE_URL
ARG API_ORIGIN=http://api:8000
ENV DEPLOY_TARGET=container \
    API_ORIGIN=${API_ORIGIN} \
    NEXT_PUBLIC_SUPABASE_URL=${NEXT_PUBLIC_SUPABASE_URL} \
    NEXT_PUBLIC_SUPABASE_ANON_KEY=${NEXT_PUBLIC_SUPABASE_ANON_KEY} \
    NEXT_PUBLIC_SITE_URL=${NEXT_PUBLIC_SITE_URL} \
    NEXT_TELEMETRY_DISABLED=1
# An empty Supabase URL builds fine and then fails in every browser, so refuse
# it here. With compose: `docker compose --env-file .env.local build`.
RUN test -n "$NEXT_PUBLIC_SUPABASE_URL" && test -n "$NEXT_PUBLIC_SUPABASE_ANON_KEY" \
  || { echo "NEXT_PUBLIC_SUPABASE_URL and NEXT_PUBLIC_SUPABASE_ANON_KEY build args are required" >&2; exit 1; }
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# `prebuild` runs scripts/sync-solve-pack.mjs, which publishes solver/pack into
# public/solves/<spot>/<fingerprint>/ for the browser before `next build`.
RUN npm run build

FROM node:${NODE_VERSION}-bookworm-slim AS runner
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
# The base image's unprivileged `node` user (uid 1000) runs the server. It owns
# .next because Next writes its data and ISR cache there at runtime; public/
# and server code are root-owned and read-only to it.
COPY --from=builder --chown=root:root /app/public ./public
COPY --from=builder --chown=node:node /app/.next/standalone ./
COPY --from=builder --chown=node:node /app/.next/static ./.next/static
USER node
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/offline').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"]
CMD ["node", "server.js"]
