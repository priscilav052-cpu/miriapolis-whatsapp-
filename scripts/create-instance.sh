#!/usr/bin/env bash
# create-instance.sh — create the 'miriapolis' instance ONCE on the
# deployed Evolution server, with the webhook pointing at the bridge.
#
# Required environment (export them in your terminal; never put them in a file):
#   EVOLUTION_URL       Public URL of the Evolution service
#                       (Railway) or http://localhost:8080 (VPS)
#   EVOLUTION_API_KEY   The shared Evolution API key
#   BRIDGE_PUBLIC_URL   Public URL of the bridge service (Railway only).
#                       On a VPS, leave unset: the webhook is localhost.
#
# Usage:  ./scripts/create-instance.sh
set -euo pipefail

: "${EVOLUTION_URL:?EVOLUTION_URL is not set}"
: "${EVOLUTION_API_KEY:?EVOLUTION_API_KEY is not set}"

if [ -n "${BRIDGE_PUBLIC_URL:-}" ]; then
  WEBHOOK_URL="${BRIDGE_PUBLIC_URL%/}/webhook"
else
  WEBHOOK_URL="http://localhost:8090/webhook"
fi

echo "Creating instance 'miriapolis' on $EVOLUTION_URL"
echo "Webhook: $WEBHOOK_URL"
curl -sS -X POST "$EVOLUTION_URL/instance/create" \
  -H "apikey: $EVOLUTION_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"instanceName\": \"miriapolis\", \"integration\": \"WHATSAPP-BAILEYS\", \"webhook\": {\"url\": \"$WEBHOOK_URL\", \"byEvents\": false, \"base64\": false, \"events\": [\"MESSAGES_UPSERT\", \"MESSAGES_UPDATE\", \"CONNECTION_UPDATE\", \"QRCODE_UPDATED\"]}}"
echo
echo "Next: run ./scripts/get-qr.sh and scan the QR in WhatsApp Business"
echo "on Pri's phone: Settings > Linked devices > Link a device."
