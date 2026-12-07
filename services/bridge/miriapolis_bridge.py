#!/usr/bin/env python3
"""Bridge between a self-hosted Evolution API server and Muse.

Receives Evolution webhook events (messages, connection state, QR updates),
logs incoming client messages, and sends replies through the Evolution REST
API. Used for the studio WhatsApp number, which stays in the WhatsApp
Business app on the user phone; Evolution acts as a linked device.

Automatic replies: on a first-ever 1:1 message from a client the bridge
sends the greeting from replies.json (plus the answer when the message
matches an intent: prices, hours, address, booking). Later messages get
only the matched intent answer, or a short fallback. Replies are limited
to one per sender every 10 minutes, never go to the owner herself, and
never go to groups, statuses or the bridge's own messages. Every reply
attempt (and failure) is logged to data/replies.jsonl; a failed send never
breaks the webhook. Reply texts live in replies.json next to this script
(with built-in defaults below if the file is missing).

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
import re
import sys
import unicodedata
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

# Automatic replies (texts live in replies.json next to this script).
REPLIES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "replies.json")
DEFAULT_REPLIES = {
    "greeting": "Olá! 💅 Bem-vinda ao Estúdio Miriápolis! ✨ Aqui cuidamos das suas unhas e da sua pele com muito carinho. Me conta o que você precisa: manicure, pedicure ou depilação com cera? Já já te respondo! 💛",
    "prices": "Nossos valores 💛 💅 Unhas: Manicure R$35 • Pedicure R$40 • Combo (manicure + pedicure) R$70 ✨ Depilação com cera: Virilha completa R$70 • 1/2 virilha R$55 • Perna inteira R$50 • 1/2 perna R$30 • Axila R$25 • Buço R$15 • Nariz R$15 • Orelha R$15 • Nádegas R$35 • Costas inteira R$50",
    "hours": "Atendemos terça a sexta, das 9h30 às 18h, e sábado, das 9h às 18h. Domingo e segunda-feira fechado. Me diz quando você quer vir! ✨",
    "address": "Estamos em Sorocaba 📍 Alameda Família Betti, 873 - casa 4 — CEP 18073-403\n🗺️ Ver no Google: https://share.google/KOgxy8YaWyMIL8qHD",
    "booking": "Para agendar, me diz o dia e o horário que você prefere e qual serviço: manicure, pedicure ou depilação? 💅 A Pri confirma seu horário já já! ✨",
    "thanks": "Obrigada você! 💛 Foi um prazer te atender. Espero te ver de novo em breve, viu? Qualquer coisa é só chamar! ✨",
    "fallback": "Obrigada pela mensagem! 💛 A Pri já já te responde por aqui. Se preferir, me diz o que você precisa: preços, horários ou agendamento. ✨",
}
# Pri's own number: the bridge never auto-replies to her.
PRI_JID = "215010726936827@lid"
# At most one auto-reply per sender in this window.
REPLY_COOLDOWN_SECONDS = 600


def _load_replies():
    replies = dict(DEFAULT_REPLIES)
    try:
        with open(REPLIES_PATH, "r", encoding="utf-8") as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            for key in replies:
                if isinstance(stored.get(key), str) and stored[key]:
                    replies[key] = stored[key]
    except (FileNotFoundError, ValueError):
        pass
    return replies


REPLIES = _load_replies()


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


def _load_json_file(filename, default):
    path = os.path.join(DATA_DIR, filename)
    try:
        with open(path, "r", encoding="utf-8") as f:
            value = json.load(f)
        return value if isinstance(value, type(default)) else default
    except (FileNotFoundError, ValueError):
        return default


def _save_json_file(filename, value):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = os.path.join(DATA_DIR, filename + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f)
    os.replace(tmp, os.path.join(DATA_DIR, filename))


def _normalize(text):
    """Lowercase, accents stripped: 'preço' -> 'preco', 'endereço' -> 'endereco'."""
    folded = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in folded if not unicodedata.combining(c)).lower()


_INTENT_KEYWORDS = (
    # Word-initial patterns tolerate Portuguese inflections (hora/horas,
    # abre/abrem, fechar/fechado, agendar/agendamento). Booking is checked
    # before hours so "quero agendar um horário" books instead of listing hours.
    ("prices", (r"\bprecos?\b", r"\bvalor(es)?\b", r"\bquant[oa]s?\b", r"\bcust\w*\b", r"\btabela\b")),
    ("booking", (r"\bagend\w*\b", r"\bmarcar\b")),
    ("hours", (r"\bhorarios?\b", r"\bhoras?\b", r"\babr(e|em|ir|indo)\b", r"\bfech\w*\b", r"\bfuncion\w*\b", r"\batendimento\b")),
    ("address", (r"\benderecos?\b", r"\bonde\b", r"\blocaliz\w*\b", r"\bcheg\w*\b")),
    ("thanks", (r"\bobrigad[oa]s?\b", r"\bbrigad\w*\b", r"\bvaleu\b", r"\bagrade[cç]o\b")),
)


def _match_intent(text):
    """Return the reply key for a message, or None when nothing matches."""
    normalized = _normalize(text)
    for key, patterns in _INTENT_KEYWORDS:
        if any(re.search(pattern, normalized) for pattern in patterns):
            return key
    return None


def _send_reply(remote, text):
    """Send one text through Evolution. Never raises: failures are logged."""
    if remote.endswith("@lid"):
        number = remote
    else:
        number = remote.replace("@s.whatsapp.net", "").replace("@lid", "")
    try:
        result = _evolution_request(
            "POST", "/message/sendText/%s" % INSTANCE,
            {"number": number, "text": text},
        )
        ok = True
    except BaseException as exc:  # _evolution_request raises SystemExit on failure
        result = {"error": str(exc)}
        ok = False
    _append_jsonl("replies.jsonl", {
        "to": remote, "number": number, "text": text,
        "ok": ok, "result": result, "at": _now_iso(),
    })
    return ok


def _maybe_autoreply(remote, text, msg_type):
    """Decide and send an automatic reply for one logged 1:1 message."""
    if remote == PRI_JID:
        return
    greeted = set(_load_json_file("greeted.json", []))
    last_reply = _load_json_file("last_reply.json", {})
    now = datetime.now(timezone.utc)
    last_at = last_reply.get(remote)
    if last_at:
        try:
            last_dt = datetime.fromisoformat(last_at)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            if (now - last_dt).total_seconds() < REPLY_COOLDOWN_SECONDS:
                return
        except ValueError:
            pass
    intent = _match_intent(text) if msg_type == "text" else None
    if remote not in greeted:
        if intent == "thanks":
            # A first message that is only a thank-you gets just the
            # thank-you reply, not the welcome greeting on top of it.
            reply = REPLIES["thanks"]
        else:
            reply = REPLIES["greeting"]
            if intent:
                reply = reply + "\n\n" + REPLIES[intent]
        greeted.add(remote)
        _save_json_file("greeted.json", sorted(greeted))
    elif intent:
        reply = REPLIES[intent]
    else:
        reply = REPLIES["fallback"]
    if _send_reply(remote, reply):
        last_reply[remote] = now.isoformat()
        _save_json_file("last_reply.json", last_reply)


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
    _maybe_autoreply(remote, text, record["type"])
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
