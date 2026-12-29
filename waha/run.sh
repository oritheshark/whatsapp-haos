#!/bin/sh
# Starts WAHA with settings from the Home Assistant options file.
# Session data lives in /data so it survives restarts and updates.
set -eu
OPTS=/data/options.json

API_KEY=$(jq -r '.api_key // ""' "$OPTS")
DASH_USER=$(jq -r '.dashboard_username // "ori"' "$OPTS")
DASH_PASS=$(jq -r '.dashboard_password // ""' "$OPTS")
ENGINE=$(jq -r '.engine // "GOWS"' "$OPTS")
SWAGGER=$(jq -r '.swagger_enabled // false' "$OPTS")
LOG_LEVEL=$(jq -r '.log_level // "info"' "$OPTS")
HTTPS=$(jq -r 'if .https == false then "false" else "true" end' "$OPTS")
CERTFILE=$(jq -r '.certfile // ""' "$OPTS")
KEYFILE=$(jq -r '.keyfile // ""' "$OPTS")

fail() { echo "[waha-ha] ERROR: $1" >&2; sleep 30; exit 1; }

# Refuse weak or default secrets: the API key is the master key for the whole WhatsApp account.
[ ${#API_KEY} -ge 32 ] || fail "api_key must be at least 32 characters (use a password generator)."
[ ${#DASH_PASS} -ge 16 ] || fail "dashboard_password must be at least 16 characters."
case "$API_KEY" in *waha*|*changeme*|*password*) fail "api_key looks like a default value.";; esac

mkdir -p /data/sessions /data/files

# WAHA checks callers against the hash. With Apps (MCP) on, WAHA also needs the
# plain key for its own internal calls (WAHA_API_KEY_PLAIN); it stays inside this app.
KEY_HASH=$(printf '%s' "$API_KEY" | sha512sum | cut -d' ' -f1)
export WAHA_API_KEY="sha512:${KEY_HASH}"
export WAHA_API_KEY_PLAIN="$API_KEY"
unset API_KEY

export WAHA_DASHBOARD_ENABLED=true
export WAHA_DASHBOARD_USERNAME="$DASH_USER"
export WAHA_DASHBOARD_PASSWORD="$DASH_PASS"
export WHATSAPP_SWAGGER_ENABLED="$SWAGGER"
# If no Swagger login is set, WAHA makes one up and prints it to the log.
# Set a random one here (never printed) so nothing secret reaches the log.
export WHATSAPP_SWAGGER_USERNAME="swagger"
WHATSAPP_SWAGGER_PASSWORD=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 40)
export WHATSAPP_SWAGGER_PASSWORD
export WHATSAPP_DEFAULT_ENGINE="$ENGINE"
export WHATSAPP_API_PORT=3000
export WAHA_APPS_ENABLED=True
export WAHA_LOCAL_STORE_BASE_DIR=/data/sessions
export WHATSAPP_FILES_FOLDER=/data/files
export WAHA_LOG_LEVEL="$LOG_LEVEL"
export WAHA_LOG_FORMAT=JSON
# Health endpoint without a key, so Home Assistant's watchdog and the gateway can check it.
export WHATSAPP_API_KEY_EXCLUDE_PATH="ping,health"

# HTTPS on port 3000 (on by default). With certfile/keyfile set, use those files
# from Home Assistant's /ssl folder (e.g. fullchain.pem / privkey.pem).
# Otherwise use a self-signed certificate made once and kept in /data/tls.
if [ "$HTTPS" = "true" ]; then
  if [ -n "$CERTFILE" ] && [ -n "$KEYFILE" ]; then
    CERT="/ssl/$CERTFILE"; KEY="/ssl/$KEYFILE"
    [ -r "$CERT" ] && [ -r "$KEY" ] || fail "certfile/keyfile not found in /ssl."
    TLS_SOURCE="/ssl"
  else
    mkdir -p /data/tls
    CERT=/data/tls/cert.pem; KEY=/data/tls/privkey.pem
    if [ ! -s "$CERT" ] || [ ! -s "$KEY" ]; then
      openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
        -keyout "$KEY" -out "$CERT" -days 3650 -subj "/CN=waha-home-assistant" \
        -addext "subjectAltName=DNS:localhost,DNS:$(hostname),IP:127.0.0.1" >/dev/null 2>&1 \
        || fail "could not create a self-signed certificate."
      chmod 600 "$KEY"
    fi
    TLS_SOURCE="self-signed"
  fi
  export WAHA_HTTPS_ENABLED=true
  export WAHA_HTTPS_PATH_KEY="$KEY"
  export WAHA_HTTPS_PATH_CERT="$CERT"
  export WAHA_HTTPS_PATH_CA="$CERT"
  export WHATSAPP_API_SCHEMA=https
  FINGERPRINT=$(openssl x509 -in "$CERT" -noout -fingerprint -sha256 2>/dev/null | cut -d= -f2)
  echo "[waha-ha] HTTPS on (certificate: ${TLS_SOURCE}, SHA-256 fingerprint ${FINGERPRINT})"
else
  echo "[waha-ha] WARNING: HTTPS is off; the dashboard and API key travel unencrypted on your network."
fi

# Local Redis for WAHA Apps (background jobs). Loopback only, no persistence needed.
mkdir -p /data/redis
redis-server --bind 127.0.0.1 --port 6379 --protected-mode yes --dir /data/redis \
  --save "" --appendonly no --maxmemory 64mb --maxmemory-policy noeviction \
  --daemonize yes --logfile /data/redis/redis.log
i=0
until redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; do
  i=$((i+1)); [ $i -le 50 ] || fail "local Redis did not start (see /data/redis/redis.log)."
  sleep 0.2
done
export REDIS_URL="redis://127.0.0.1:6379"

echo "[waha-ha] starting WAHA engine=${ENGINE} version_tag=2026.11.1 app=2026.11.1-7 sessions=/data/sessions"
exec /entrypoint.sh
