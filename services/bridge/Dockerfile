# Bridge (Muse <-> Evolution API webhook receiver)
# Python standard library only — no third-party dependencies.
FROM python:3.12-slim

WORKDIR /app

# Copy only the bridge and its reply texts. No secrets, no .env, no data files.
COPY miriapolis_bridge.py ./miriapolis_bridge.py
COPY replies.json ./replies.json

RUN mkdir -p /app/data && useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

# Railway sets $PORT; the bridge falls back to it when BRIDGE_PORT is unset.
# BIND_HOST=0.0.0.0 is set in the Railway service variables (see README).
ENV BRIDGE_PORT=8090 \
    DATA_DIR=/app/data \
    EVOLUTION_INSTANCE=miriapolis

EXPOSE 8090

CMD ["python3", "miriapolis_bridge.py", "serve"]
