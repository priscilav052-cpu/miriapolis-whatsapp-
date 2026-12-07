#!/usr/bin/env bash
# status.sh — show the connection state of instance 'miriapolis'.
# State "open" means the studio number is linked. "close" means it
# dropped and needs a fresh QR scan (see get-qr.sh).
#
# Required environment: EVOLUTION_URL, EVOLUTION_API_KEY (see create-instance.sh).
set -euo pipefail

: "${EVOLUTION_URL:?EVOLUTION_URL is not set}"
: "${EVOLUTION_API_KEY:?EVOLUTION_API_KEY is not set}"

curl -sS "$EVOLUTION_URL/instance/connectionState/miriapolis" \
  -H "apikey: $EVOLUTION_API_KEY"
echo
