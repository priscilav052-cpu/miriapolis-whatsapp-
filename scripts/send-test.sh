#!/usr/bin/env bash
# send-test.sh — send ONE test message through the deployed Evolution
# server. Use it ONLY to a number Pri approves (for example her own
# number) to prove sending works. Never send bulk or broadcast messages:
# that is what gets a WhatsApp number limited or banned.
#
# Required environment: EVOLUTION_URL, EVOLUTION_API_KEY (see create-instance.sh).
# Usage:  ./scripts/send-test.sh 5515992369261 "Oi, teste do Estúdio Miriápolis"
set -euo pipefail

: "${EVOLUTION_URL:?EVOLUTION_URL is not set}"
: "${EVOLUTION_API_KEY:?EVOLUTION_API_KEY is not set}"
NUMBER="${1:?usage: send-test.sh <number-digits-only-with-country-code> <text>}"
TEXT="${2:?usage: send-test.sh <number> <text>}"

python3 - "$EVOLUTION_URL" "$EVOLUTION_API_KEY" "$NUMBER" "$TEXT" <<'PY'
import json, sys, urllib.request
url, key, number, text = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], sys.argv[4]
body = json.dumps({"number": number, "text": text}).encode("utf-8")
req = urllib.request.Request(url + "/message/sendText/miriapolis",
                             data=body, method="POST")
req.add_header("apikey", key)
req.add_header("Content-Type", "application/json")
with urllib.request.urlopen(req, timeout=30) as resp:
    print(resp.read().decode("utf-8"))
PY
