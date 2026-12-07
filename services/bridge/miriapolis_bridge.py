#!/usr/bin/env python3
"""Bridge between a self-hosted Evolution API server and Muse.

Receives Evolution webhook events (messages, connection state, QR updates),
logs incoming client messages, and sends replies through the Evolution REST
API. Used for the studio WhatsApp number, which stays in the WhatsApp
Business app on the user phone; Evolution acts as a linked device.

No secrets live in this file. The Evolution API key comes from the
EVOLUTION_API_KEY environment variable at runtime, and the optional webhook
shared secret from WEBHOOK_SECRET. Never pass a real key on the command line
or write one to a file.

Usage:
  serve   Start the webhook receiver (default port 8090).
  send <number> <text>   Send a text message. Number with country code,
                         digits only, e.g. 5515992369261.
  status  Show the instance connection state.
  qr      Fetch the current QR code and save it as data/qr.png.

Environment:
  EVOLUTION_URL       Base URL of the Evolution server (default http://localhost:8080)
  EVOLUTION_API_KEY   Global API key, sent as the `apikey` header
  EVOLUTION_INSTANCE  Instance name (default miriapolis)
  BRIDGE_PORT         Port for the webhook receiver (default 8090).
                      Falls back to $PORT when BRIDGE_PORT is unset (Railway).
  BIND_HOST           Host to bind the webhook receiver to.
                      Default 127.0.0.1 (local / VPS, same host as Evolution).
                      Set to 0.0.0.0 on Railway, where the bridge is its own
                      service and Evolution must reach it over its public URL.
  DATA_DIR            Where messages and QR codes are stored
                      (default <connector>/data; /app/data in the Docker image)
  WEBHOOK_SECRET      Optional bearer token the webhook must carry
"""

import base64
import json
import os
import sys
import urllib.request
import urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
EVOLUTION_URL = os.environ.get("EVOLUTION_URL", "http://localhost:8080").rstrip("/")
EVOLUTION_API_KEY = os.environ.get("EVOLUTION_API_KEY", "")
INSTANCE = os.environ.get("EVOLUTION_INSTANCE", "miriapolis")
BRIDGE_PORT = int(os.environ.get("BRIDGE_PORT") or os.environ.get("PORT", "8090"))
BIND_HOST = os.environ.get("BIND_HOST", "127.0.0.1")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _load_seen():
    path = os.path.join(DATA_DIR, "seen.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return set(json.load(f))
    except (FileNotFoundError, ValueError):
        return set()


def _save_seen(seen):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = os.path.join(DATA_DIR, "seen.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f)
    os.replace(tmp, os.path.join(DATA_DIR, "seen.json"))


def _append_jsonl(filename, record):
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, filename)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _extract_text(message):
    """Pull readable text out of a Baileys/Evolution message object."""
    if not isinstance(message, dict):
        return ""
    if "ephemeralMessage" in message and isinstance(message["ephemeralMessage"], dict):
        message = message["ephemeralMessage"].get("message", {}) or {}
    if message.get("conversation"):
        return message["conversation"]
    ext = message.get("extendedTextMessage") or {}
    if ext.get("text"):
        return ext["text"]
    for key in ("imageMessage", "videoMessage", "documentMessage"):
        media = message.get(key) or {}
        if media.get("caption"):
            return media["caption"]
    if message.get("stickerMessage"):
        return "[figurinha]"
    if message.get("audioMessage"):
        return "[áudio]"
    return ""


def _message_type(message):
    if not isinstance(message, dict):
        return "unknown"
    if "ephemeralMessage" in message:
        message = message["ephemeralMessage"].get("message", {}) or {}
    for key in ("conversation", "extendedTextMessage"):
        if message.get(key):
            return "text"
    for key, label in (
        ("imageMessage", "image"),
        ("videoMessage", "video"),
        ("audioMessage", "audio"),
        ("documentMessage", "document"),
        ("stickerMessage", "sticker"),
        ("locationMessage", "location"),
        ("contactMessage", "contact"),
    ):
        if message.get(key):
            return label
    return "unknown"


def handle_message(msg, seen):
    """Process one incoming message object. Returns True if logged."""
    key = msg.get("key") or {}
    msg_id = key.get("id", "")
    remote = key.get("remoteJid", "")
    if not msg_id:
        _append_jsonl("skipped.jsonl", {"reason": "no-id", "at": _now_iso(), "raw": msg})
        return False
    if msg_id in seen:
        _append_jsonl("skipped.jsonl", {"reason": "duplicate", "id": msg_id, "at": _now_iso()})
        return False
    seen.add(msg_id)
    if key.get("fromMe"):
        _append_jsonl("skipped.jsonl", {"reason": "own-message", "id": msg_id, "at": _now_iso()})
        return False
    if remote == "status@broadcast" or remote.endswith("@g.us"):
        _append_jsonl("skipped.jsonl", {
            "reason": "status-or-group", "id": msg_id, "from": remote, "at": _now_iso(),
        })
        return False
    text = _extract_text(msg.get("message") or {})
    record = {
        "id": msg_id,
        "from": remote.replace("@s.whatsapp.net", "").replace("@lid", ""),
        "pushName": msg.get("pushName", ""),
        "type": _message_type(msg.get("message") or {}),
        "text": text,
        "timestamp": msg.get("messageTimestamp"),
        "received_at": _now_iso(),
    }
    _append_jsonl("messages.jsonl", record)
    return True


def handle_event(event):
    """Route one Evolution webhook envelope. Returns a short summary."""
    name = (event.get("event") or "").lower()
    data = event.get("data")
    seen = _load_seen()
    changed = False
    if name == "messages.upsert":
        messages = []
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            messages = data["messages"]
        elif isinstance(data, dict) and "key" in data:
            messages = [data]
        elif isinstance(data, list):
            messages = data
        logged = sum(1 for m in messages if handle_message(m, seen))
        changed = True
        summary = "messages.upsert: %d received, %d logged" % (len(messages), logged)
    elif name == "connection.update":
        state = ""
        if isinstance(data, dict):
            state = data.get("state", "")
        _append_jsonl("connection.jsonl", {"state": state, "at": _now_iso(), "raw": data})
        summary = "connection.update: state=%s" % state
    elif name == "qrcode.updated":
        b64 = ""
        if isinstance(data, dict):
            b64 = data.get("qrcode", {}).get("base64", "") if isinstance(data.get("qrcode"), dict) else data.get("base64", "")
        if b64:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(os.path.join(DATA_DIR, "qr.png"), "wb") as f:
                f.write(base64.b64decode(b64))
            summary = "qrcode.updated: saved data/qr.png"
        else:
            summary = "qrcode.updated: no base64 in payload"
    else:
        _append_jsonl("events.jsonl", {"event": name, "at": _now_iso(), "raw": data})
        summary = "other event: %s" % name
    if changed:
        _save_seen(seen)
    return summary


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"ok": True, "instance": INSTANCE, "at": _now_iso()})
        else:
            self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path != "/webhook":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        if WEBHOOK_SECRET:
            auth = self.headers.get("Authorization", "")
            if auth != "Bearer " + WEBHOOK_SECRET:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            event = json.loads(raw.decode("utf-8"))
        except ValueError:
            self._send_json(400, {"ok": False, "error": "invalid json"})
            return
        try:
            summary = handle_event(event)
        except Exception as exc:  # keep the webhook answering
            self._send_json(500, {"ok": False, "error": str(exc)})
            return
        print("[bridge] %s" % summary, flush=True)
        self._send_json(200, {"ok": True, "summary": summary})


def _evolution_request(method, path, payload=None):
    if not EVOLUTION_API_KEY:
        raise SystemExit("EVOLUTION_API_KEY is not set in the environment.")
    url = EVOLUTION_URL + path
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("apikey", EVOLUTION_API_KEY)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise SystemExit("Evolution API %s %s failed: HTTP %d %s" % (method, path, exc.code, detail))


def cmd_send(number, text):
    digits = "".join(c for c in number if c.isdigit())
    if len(digits) < 12 or not digits.startswith("55"):
        raise SystemExit("Number must include the country code, digits only, e.g. 5515992369261.")
    result = _evolution_request(
        "POST", "/message/sendText/%s" % INSTANCE,
        {"number": digits, "text": text},
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_status():
    result = _evolution_request("GET", "/instance/connectionState/%s" % INSTANCE)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_qr():
    result = _evolution_request("GET", "/instance/connect/%s" % INSTANCE)
    b64 = result.get("base64", "")
    os.makedirs(DATA_DIR, exist_ok=True)
    if b64:
        with open(os.path.join(DATA_DIR, "qr.png"), "wb") as f:
            f.write(base64.b64decode(b64))
        print("QR code saved to %s" % os.path.join(DATA_DIR, "qr.png"))
    else:
        print("No QR code in response (instance may already be connected).")
    print(json.dumps({k: v for k, v in result.items() if k != "base64"}, ensure_ascii=False, indent=2))


def cmd_serve():
    os.makedirs(DATA_DIR, exist_ok=True)
    server = ThreadingHTTPServer((BIND_HOST, BRIDGE_PORT), Handler)
    print("Bridge listening on http://%s:%d/webhook (instance %s)" % (BIND_HOST, BRIDGE_PORT, INSTANCE), flush=True)
    print("Health check: http://%s:%d/health" % (BIND_HOST, BRIDGE_PORT), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "serve":
        cmd_serve()
    elif cmd == "send":
        if len(argv) < 4:
            print("usage: miriapolis_bridge.py send <number> <text>")
            return 2
        cmd_send(argv[2], " ".join(argv[3:]))
    elif cmd == "status":
        cmd_status()
    elif cmd == "qr":
        cmd_qr()
    else:
        print("unknown command: %s" % cmd)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
