#!/usr/bin/env bash
# Point the DuckDNS hostname at this EC2 instance's current public IP.
# Run from cron at boot and every 5 minutes (see README).
# Reads the subdomain and token from ~/duckdns/config (chmod 600):
#   DUCKDNS_SUBDOMAIN=logshift
#   DUCKDNS_TOKEN=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
set -euo pipefail

CONFIG_FILE="${DUCKDNS_CONFIG:-$HOME/duckdns/config}"
LOG_FILE="$HOME/duckdns/update.log"

# shellcheck source=/dev/null
source "$CONFIG_FILE"

: "${DUCKDNS_SUBDOMAIN:?DUCKDNS_SUBDOMAIN missing in $CONFIG_FILE}"
: "${DUCKDNS_TOKEN:?DUCKDNS_TOKEN missing in $CONFIG_FILE}"

# An empty ip= tells DuckDNS to use the address the request comes from,
# which is the instance's current public IP.
RESULT=$(curl -fsS --max-time 15 \
    "https://www.duckdns.org/update?domains=${DUCKDNS_SUBDOMAIN}&token=${DUCKDNS_TOKEN}&ip=" \
    || echo "CURL_FAILED")

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ${RESULT}" >> "$LOG_FILE"

[[ "$RESULT" == "OK" ]]
