#!/usr/bin/env bash
# generate-secrets.sh — print two fresh secrets to the terminal ONLY.
# Nothing is written to disk. Copy each value into the Railway dashboard
# (Project > Variables) or into .env on the VPS. Never send them in chat.
set -euo pipefail

echo "EVOLUTION_API_KEY (paste as a shared variable in Railway):"
openssl rand -hex 32
echo
echo "WEBHOOK_SECRET (paste as a shared variable in Railway, different value):"
openssl rand -hex 32
echo
echo "POSTGRES_PASSWORD (VPS docker-compose only):"
openssl rand -hex 24
echo
echo "These values were NOT saved anywhere. If you lose them, run this again"
echo "and update Railway / .env — then re-pair the instance if needed."
