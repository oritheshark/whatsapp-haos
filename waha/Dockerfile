# Base image is set here: Home Assistant no longer reads build.yaml.
# WAHA uses different tags per CPU, so pick the stage that matches BUILD_ARCH
# (Home Assistant passes amd64 or aarch64). Only the matching image is pulled.
ARG BUILD_ARCH=amd64
FROM devlikeapro/waha:gows-2026.11.1 AS base-amd64
FROM devlikeapro/waha:gows-arm-2026.11.1 AS base-aarch64
FROM base-${BUILD_ARCH}
# jq reads the Home Assistant options file.
# redis-server: WAHA's Apps (MCP) need Redis for background jobs; it runs only
# inside this app, on 127.0.0.1.
RUN apt-get update \
 && apt-get install -y --no-install-recommends jq redis-server openssl \
 && rm -rf /var/lib/apt/lists/*
COPY mask-env.js /tmp/mask-env.js
RUN node /tmp/mask-env.js && rm /tmp/mask-env.js
COPY run.sh /run-ha.sh
RUN chmod +x /run-ha.sh
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/run-ha.sh"]
