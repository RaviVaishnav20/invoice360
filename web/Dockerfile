# Stages (S-36.8): `dev` is the development server `make up` runs (source mounted, live reload);
# `runner` is the production server `make up-tunnel` runs, built by `next build`.
FROM node:24-slim AS deps

ENV PNPM_HOME=/pnpm \
    PATH="/pnpm:$PATH" \
    NEXT_TELEMETRY_DISABLED=1 \
    CI=true
RUN corepack enable

WORKDIR /app

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile


FROM deps AS dev
COPY . .
EXPOSE 3000
CMD ["pnpm", "dev", "--hostname", "0.0.0.0", "--port", "3000"]


FROM deps AS build
# next.config.ts is read here and fixed into the build: the API address its rewrites send /api/*
# to, and the public address (HSTS when it is https).
ARG API_INTERNAL_URL=http://api:8000
ARG APP_BASE_URL=
ENV API_INTERNAL_URL=$API_INTERNAL_URL \
    APP_BASE_URL=$APP_BASE_URL

COPY . .
RUN pnpm build


FROM node:24-slim AS runner
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
WORKDIR /app
# Only what the standalone server needs, owned by root and read by the normal `node` user.
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public
# The server writes its page cache here.
RUN mkdir -p .next/cache && chown node:node .next/cache
USER node
EXPOSE 3000
CMD ["node", "server.js"]
