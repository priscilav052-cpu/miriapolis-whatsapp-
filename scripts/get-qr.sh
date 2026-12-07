#!/usr/bin/env bash
# get-qr.sh — fetch the pairing QR code for instance 'miriapolis' and
# save it as qr.png in the current folder. Show that image to Pri; she
# scans it in WhatsApp Business: Settings > Linked devices > Link a device.
# A QR code expires and refreshes — run this again for a fresh one if the
# scan fails. Never send the QR image to anyone except Pri.
#
# Required environment: EVOLUTION_URL, EVOLUTION_API_KEY (see create-instance.sh).
set -euo pipefail

: "${EVOLUTION_URL:?EVOLUTION_URL is not set}"
: "${EVOLUTION_API_KEY:?EVOLUTION_API_KEY is not set}"

python3 - "$EVOLUTION_URL" "$EVOLUTION_API_KEY" <<'PY'
import base64, json, sys, urllib.request

url, key = sys.argv[1].rstrip("/"), sys.argv[2]
req = urllib.request.Request(url + "/instance/connect/miriapolis")
req.add_header("apikey", key)
with urllib.request.urlopen(req, timeout=30) as resp:
    result = json.loads(resp.read().decode("utf-8"))
b64 = result.get("base64", "")
if b64:
    with open("qr.png", "wb") as f:
        f.write(base64.b64decode(b64))
    print("QR code saved to ./qr.png — show it to Pri to scan.")
else:
    print("No QR code in response (the instance may already be connected).")
print(json.dumps({k: v for k, v in result.items() if k != "base64"},
                 ensure_ascii=False, indent=2))
PY
