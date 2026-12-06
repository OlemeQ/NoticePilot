FROM node:22-bookworm-slim AS frontend-build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

COPY index.html vite.config.js LICENSE ./
COPY licenses ./licenses
COPY shared ./shared
COPY src ./src

ARG VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA=false
ENV VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA=$VITE_NOTICEPILOT_PUBLIC_ACADEMIC_BETA

RUN npm run build


FROM node:22-bookworm-slim AS production-dependencies

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts


FROM caddy:2.11.3-alpine AS caddy-binary


FROM node:22-bookworm-slim AS runtime

WORKDIR /srv/noticepilot

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
      ca-certificates \
      python3 \
      python3-venv \
      tini \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY --from=python:3.12.12-slim-bookworm /usr/local /usr/local

COPY packages/noticepilot-knu-crawler/requirements.txt ./packages/noticepilot-knu-crawler/requirements.txt

RUN /usr/local/bin/python3 -m venv /opt/noticepilot-venv \
    && /opt/noticepilot-venv/bin/pip install --no-cache-dir -r packages/noticepilot-knu-crawler/requirements.txt

COPY packages/noticepilot-knu-crawler ./packages/noticepilot-knu-crawler

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PATH="/opt/noticepilot-venv/bin:$PATH"
ENV XDG_CONFIG_HOME=/var/lib/noticepilot/caddy/config
ENV XDG_DATA_HOME=/var/lib/noticepilot/caddy/data

COPY --from=caddy-binary /usr/bin/caddy /tmp/caddy-with-capability
RUN install --owner=root --group=root --mode=0755 \
      /tmp/caddy-with-capability /usr/bin/caddy \
    && rm -f /tmp/caddy-with-capability
COPY --from=frontend-build /app/dist ./dist
COPY --from=production-dependencies /app/node_modules ./node_modules
COPY package.json ./package.json
COPY server ./server
COPY deploy/public ./deploy/public
COPY shared/calendarDiagnostics.js ./shared/calendarDiagnostics.js
COPY shared/publicAcademicBetaPolicy.js ./shared/publicAcademicBetaPolicy.js

RUN groupadd --gid 10001 noticepilot \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin noticepilot \
    && mkdir -p "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" \
    && chown -R noticepilot:noticepilot /var/lib/noticepilot/ \
    && chmod 0755 deploy/public/entrypoint.sh

USER noticepilot

ENTRYPOINT ["/usr/bin/tini", "--", "/srv/noticepilot/deploy/public/entrypoint.sh"]

FROM runtime AS demo
COPY deploy/demo ./deploy/demo
EXPOSE 8080
ENTRYPOINT ["/usr/bin/tini", "--", "/srv/noticepilot/deploy/demo/entrypoint.sh"]
