#!/usr/bin/env python3
"""Bridge between a self-hosted Evolution API server and Muse.

Receives Evolution webhook events (messages, connection state, QR updates),
logs incoming client messages, and sends replies through the Evolution REST
API. Used for the studio WhatsApp number, which stays in the WhatsApp
Business app on the user phone; Evolution acts as a linked device.

Automatic replies: on a first-ever 1:1 message from a client the bridge
sends the greeting from replies.json (plus the answer when the message
matches an intent: prices, hours, address, booking). Price answers are
split by procedure (depilação, unhas, esmaltação, unha em gel,
alongamento, spa dos pés) and by item inside each procedure: asking
about one area/item (e.g. nádegas, perna, manicure) gets only that
value, asking about a procedure generally gets its whole table, and
asking generally gets the full list. A new client whose
first booking/prices message arrives (including right after a plain
greeting) also gets the prices, the booking info (30% reservation fee
etc.) and, once only, a WhatsApp poll asking how she found the studio
(Google / Indicação / Instagram); when she votes, the bridge thanks her
once. Later messages get only the matched intent answer, or a short
fallback. Asking where the studio is / how to get there answers with the
address plus the Google link; asking for the Pix key answers with only
the key and a short thank-you (the key appears in no other reply). In
the days around a special-hours date (SPECIAL_HOURS below), hours and
booking answers carry a warm notice about it; notices expire by
themselves after the date. Replies are limited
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

HTTP endpoints (when serving):
  GET  /health    Liveness check, no auth.
  POST /webhook   Evolution webhook receiver. Bearer WEBHOOK_SECRET
                  when set.
  POST /story     Post a WhatsApp Status (story) via Evolution
                  POST /message/sendStatus/{instance}. Bearer
                  WEBHOOK_SECRET when set. JSON body:
                    {"type": "text", "content": "Bom dia! 💅",
                     "backgroundColor": "#25D366", "font": 1}
                    {"type": "image",
                     "content": "https://.../foto.jpg" | "<base64>" |
                                "data:image/jpeg;base64,...",
                     "caption": "Novidade no estúdio!"}
                  Optional audience: "allContacts": true (default) or
                  "statusJidList": ["5515998881111", ...]. Image base64
                  is sent to Evolution as a data: URI, which is what
                  Baileys accepts (raw base64 would be treated as a
                  file path). Every attempt is logged to data/stories.jsonl.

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
import threading
import unicodedata
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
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
    "prices": "Nossos valores 💛 💅 Unhas: Manicure R$35 • Pedicure R$40 • Combo (manicure + pedicure) R$70 • Nail Art (decoração) R$10 por unha ✨ Esmaltação em gel e fortalecimento: Esmaltação em Gel (Mãos) R$60 • Esmaltação em Gel (Pés) R$65 • Blindagem de Unhas R$75 • Banho de Gel R$90 ✨ Alongamento: Alongamento em Gel (Molde F1) R$150 • Manutenção de Alongamento R$100 ✨ Spa dos pés: Spa dos Pés Premium R$80 • Plástica dos Pés R$70 ✨ Depilação com cera: Virilha completa R$70 • 1/2 virilha R$55 • Perna inteira R$50 • 1/2 perna R$30 • Axila R$25 • Buço R$15 • Nariz R$15 • Orelha R$15 • Nádegas R$35 • Costas inteira R$50",
    "prices_unhas": "Nossos valores 💛 💅 Unhas: Manicure R$35 • Pedicure R$40 • Combo (manicure + pedicure) R$70 • Nail Art (decoração) R$10 por unha",
    "prices_esmaltacao": "Nossos valores 💛 ✨ Esmaltação em gel: Mãos R$60 • Pés R$65",
    "prices_gel": "Nossos valores 💛 ✨ Unha em gel e fortalecimento: Esmaltação em Gel (Mãos) R$60 • Esmaltação em Gel (Pés) R$65 • Blindagem de Unhas R$75 • Banho de Gel R$90",
    "prices_alongamento": "Nossos valores 💛 ✨ Alongamento: Alongamento em Gel (Molde F1) R$150 • Manutenção de Alongamento R$100",
    "prices_spa": "Nossos valores 💛 ✨ Spa dos pés: Spa dos Pés Premium R$80 • Plástica dos Pés R$70",
    "prices_depilacao": "Nossos valores 💛 ✨ Depilação com cera: Virilha completa R$70 • 1/2 virilha R$55 • Perna inteira R$50 • 1/2 perna R$30 • Axila R$25 • Buço R$15 • Nariz R$15 • Orelha R$15 • Nádegas R$35 • Costas inteira R$50",
    "hours": "Atendemos terça a sexta, das 9h30 às 18h, e sábado, das 9h às 18h. Domingo e segunda-feira fechado. Me diz quando você quer vir! ✨",
    "address": "Estamos em Sorocaba 📍 Alameda Família Betti, 873 - casa 4 — CEP 18073-403\n🗺️ Ver no Google: https://share.google/KOgxy8YaWyMIL8qHD",
    "booking": "Para agendar, me diz o dia e o horário que você prefere e qual serviço: manicure, pedicure ou depilação? 💅 A Pri confirma seu horário já já! ✨",
    "thanks": "Obrigada você! 💛 Foi um prazer te atender. Espero te ver de novo em breve, viu? Qualquer coisa é só chamar! ✨",
    "fallback": "Obrigada pela mensagem! 💛 A Pri já já te responde por aqui. Se preferir, me diz o que você precisa: preços, horários ou agendamento. ✨",
    "booking_info": "Pra confirmar seu horário, pedimos 30% de reserva 💛 Em caso de cancelamento, esse valor não é reembolsável, mas vale 1 remarcação. Pagamento no Pix ou dinheiro; no cartão tem a taxa da maquininha. Tolerância de atraso: 10 minutinhos, tá bom? ✨",
    "pix": "Claro, com carinho 💛 Nossa chave Pix é: miriapolis052@gmail.com\nMuito obrigada! ✨",
    "poll_thanks": "Obrigada por responder nossa pesquisa! 💛 Sua opinião ajuda muito o Estúdio Miriápolis.",
}
POLL_QUESTION = "Como você conheceu o estúdio?"
POLL_OPTIONS = ["Google", "Indicação", "Instagram"]
# Webhook events the bridge needs; ensured on the instance at startup.
REQUIRED_WEBHOOK_EVENTS = ("MESSAGES_UPSERT", "MESSAGES_UPDATE", "CONNECTION_UPDATE", "QRCODE_UPDATED")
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
    # abre/abrem, fechar/fechado, agendar/agendamento). Pix is checked
    # first so asking for the key gets only the key; booking is checked
    # before hours so "quero agendar um horário" books instead of listing hours.
    ("pix", (r"\bpix\b",)),
    ("prices", (r"\bprecos?\b", r"\bvalor(es)?\b", r"\bquant[oa]s?\b", r"\bcust\w*\b", r"\btabela\b")),
    ("booking", (r"\bagend\w*\b", r"\bmarcar\b")),
    ("hours", (r"\bhorarios?\b", r"\bhoras?\b", r"\babr(e|em|ir|indo)\b", r"\bfech\w*\b", r"\bfuncion\w*\b", r"\batendimento\b")),
    ("address", (r"\benderecos?\b", r"\bonde\b", r"\blocaliz\w*\b",
                 r"\bcheg\w*\b", r"\bmapa\b", r"\bmaps\b",
                 r"\blocal\b", r"\bbairro\b")),
    ("thanks", (r"\bobrigad[oa]s?\b", r"\bbrigad\w*\b", r"\bvaleu\b", r"\bagrade[cç]o\b")),
)


# Special-hours dates (Pri, 2026-12-15): Saturday 19/12 closed (wedding),
# Friday 25/12 open 08:00-14:00 only. The notice joins hours/booking
# answers from 3 days before through the date itself, then expires.
# Add future holidays here as ("YYYY-MM-DD", "fragmento do aviso").
SPECIAL_HOURS = (
    ("2026-12-19", "sábado (19/12) estaremos fechados"),
    ("2026-12-25", "sexta (25/12) atenderemos das 8h às 14h"),
)
SPECIAL_NOTICE_DAYS_BEFORE = 3


def _today_sao_paulo():
    """Today in America/Sao_Paulo (UTC-3; no DST in Brazil since 2019)."""
    return (datetime.now(timezone.utc) - timedelta(hours=3)).date()


def _special_hours_notice(today=None):
    """Warm notice about upcoming special hours, or '' when none apply."""
    from datetime import date as _date
    today = today or _today_sao_paulo()
    fragments = []
    for iso, fragment in SPECIAL_HOURS:
        special = _date.fromisoformat(iso)
        if 0 <= (special - today).days <= SPECIAL_NOTICE_DAYS_BEFORE:
            fragments.append(fragment)
    if not fragments:
        return ""
    joined = " e ".join(fragments)
    return ("\n\n💛 Só um aviso com carinho: %s. Qualquer dúvida me "
            "chama aqui ✨" % joined)


def _match_intent(text):
    """Return the reply key for a message, or None when nothing matches."""
    normalized = _normalize(text)
    for key, patterns in _INTENT_KEYWORDS:
        if any(re.search(pattern, normalized) for pattern in patterns):
            return key
    return None


# Procedure/item words that narrow a price answer. Asking about one
# area/item (nádegas, perna, manicure...) gets only that value; asking
# about a procedure generally gets its whole table. Names and values
# come from Pri's price tables (unhas/gel/alongamento/spa table sent
# 2026-12-17 and the depilação table); "perna"/"virilha" alone mean the
# inteira/completa item, "meia"/"1/2" the half item.
def _price_reply_text(text):
    """Price answer for this message: item(s), table(s), or full list."""
    n = _normalize(text)

    def has(*patterns):
        return any(re.search(p, n) for p in patterns)

    # Items per procedure, in table order: (segment label, [items]).
    unhas_items = []
    if has(r"\bmanicure\b"):
        unhas_items.append("Manicure R$35")
    if has(r"\bpedicure\b"):
        unhas_items.append("Pedicure R$40")
    if has(r"\bcombo\b", r"\bpe e mao\b"):
        unhas_items.append("Combo (manicure + pedicure) R$70")
    if has(r"\bnail art\b", r"\bdecoracao\b"):
        unhas_items.append("Nail Art (decoração) R$10 por unha")

    esmaltacao_items = []
    esmaltacao_table = False
    if has(r"\besmalta\w*\b"):
        if has(r"\bmaos?\b") and not has(r"\bpe e mao\b"):
            esmaltacao_items.append("Esmaltação em Gel (Mãos) R$60")
        if has(r"\bpes\b"):
            esmaltacao_items.append("Esmaltação em Gel (Pés) R$65")
        esmaltacao_table = not esmaltacao_items

    gel_items = []
    if has(r"\bblindagem\b"):
        gel_items.append("Blindagem de Unhas R$75")
    if has(r"\bbanho de gel\b"):
        gel_items.append("Banho de Gel R$90")

    alongamento_items = []
    if has(r"\bmanutencao\b"):
        alongamento_items.append("Manutenção de Alongamento R$100")
    elif has(r"\balongamento\b", r"\bmolde\b"):
        alongamento_items.append("Alongamento em Gel (Molde F1) R$150")

    spa_items = []
    if has(r"\bspa\b"):
        spa_items.append("Spa dos Pés Premium R$80")
    if has(r"\bplastica\b"):
        spa_items.append("Plástica dos Pés R$70")

    depilacao_items = []
    if has(r"\b(meia|1/2) virilha\b"):
        depilacao_items.append("1/2 virilha R$55")
    elif has(r"\bvirilha\b"):
        depilacao_items.append("Virilha completa R$70")
    if has(r"\b(meia|1/2) perna\b"):
        depilacao_items.append("1/2 perna R$30")
    elif has(r"\bpernas?\b"):
        depilacao_items.append("Perna inteira R$50")
    if has(r"\baxilas?\b"):
        depilacao_items.append("Axila R$25")
    if has(r"\bbuco\b"):
        depilacao_items.append("Buço R$15")
    if has(r"\bnariz\b"):
        depilacao_items.append("Nariz R$15")
    if has(r"\borelhas?\b"):
        depilacao_items.append("Orelha R$15")
    if has(r"\bnadegas\b"):
        depilacao_items.append("Nádegas R$35")
    if has(r"\bcostas\b"):
        depilacao_items.append("Costas inteira R$50")

    # Whole-table asks, only when no item of that procedure was named.
    # "unha em gel" is gel, not unhas; "blindagem de unhas" is gel;
    # "esmaltação/alongamento em gel" are their own procedures.
    for_unhas = re.sub(r"\bunhas? em gel\b", "", n)
    for_unhas = re.sub(r"\bblindagem( de unhas)?\b", "", for_unhas)
    for_gel = re.sub(r"\b(esmalta\w*|alongamento) em gel\b", "", n)
    segments = []  # (is_table_key, text) in table order
    if unhas_items:
        segments.append((False, "💅 Unhas: " + " • ".join(unhas_items)))
    elif re.search(r"\bunhas?\b", for_unhas):
        segments.append((True, "prices_unhas"))
    if esmaltacao_items:
        segments.append((False, "✨ Esmaltação em gel: "
                         + " • ".join(esmaltacao_items)))
    elif esmaltacao_table:
        segments.append((True, "prices_esmaltacao"))
    if gel_items:
        segments.append((False, "✨ Unha em gel e fortalecimento: "
                         + " • ".join(gel_items)))
    elif has(r"\bunhas? em gel\b", r"\bfortalecimento\b") \
            or re.search(r"\bgel\b", for_gel):
        segments.append((True, "prices_gel"))
    if alongamento_items:
        segments.append((False, "✨ Alongamento: "
                         + " • ".join(alongamento_items)))
    if spa_items:
        segments.append((False, "✨ Spa dos pés: " + " • ".join(spa_items)))
    if depilacao_items:
        segments.append((False, "✨ Depilação com cera: "
                         + " • ".join(depilacao_items)))
    elif has(r"\bdepila\w*\b", r"\bcera\b"):
        segments.append((True, "prices_depilacao"))

    if not segments:
        return REPLIES["prices"]
    parts = []
    for is_table, value in segments:
        part = REPLIES[value] if is_table else value
        if parts:
            part = part.replace("Nossos valores 💛 ", "", 1)
        parts.append(part)
    if not segments[0][0]:
        parts[0] = "Nossos valores 💛 " + parts[0]
    return "\n\n".join(parts)


def _number_for(remote):
    if remote.endswith("@lid"):
        return remote
    return remote.replace("@s.whatsapp.net", "").replace("@lid", "")


def _send_reply(remote, text):
    """Send one text through Evolution. Never raises: failures are logged."""
    number = _number_for(remote)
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


def _send_poll(remote):
    """Send the how-did-you-find-us poll once per client. Never raises."""
    poll_sent = set(_load_json_file("poll_sent.json", []))
    if remote in poll_sent:
        return False
    number = _number_for(remote)
    try:
        result = _evolution_request(
            "POST", "/message/sendPoll/%s" % INSTANCE,
            {"number": number, "name": POLL_QUESTION,
             "selectableCount": 1, "values": POLL_OPTIONS},
        )
        ok = True
    except BaseException as exc:
        result = {"error": str(exc)}
        ok = False
    _append_jsonl("polls.jsonl", {
        "to": remote, "number": number, "question": POLL_QUESTION,
        "options": POLL_OPTIONS, "ok": ok, "result": result, "at": _now_iso(),
    })
    if ok:
        poll_sent.add(remote)
        _save_json_file("poll_sent.json", sorted(poll_sent))
    return ok


def _thank_for_poll_vote(remote, selected):
    """Thank a client once for voting in the poll. Never raises."""
    if not remote or remote == PRI_JID:
        return False
    if remote == "status@broadcast" or remote.endswith("@g.us"):
        return False
    thanked = set(_load_json_file("poll_thanked.json", []))
    if remote in thanked:
        return False
    _append_jsonl("poll_votes.jsonl", {
        "from": remote, "selected": selected, "at": _now_iso(),
    })
    if _send_reply(remote, REPLIES["poll_thanks"]):
        thanked.add(remote)
        _save_json_file("poll_thanked.json", sorted(thanked))
        return True
    return False


def _poll_vote_from_upsert(msg):
    """Return (remote, selected_options) when an upsert is a poll vote.

    Evolution decrypts the vote: message.pollUpdateMessage.vote
    .selectedOptions holds option names and msg.pollUpdates holds
    [{name, voters}]. A vote with no selected option (deselect) is
    not a vote to thank for.
    """
    message = msg.get("message") or {}
    if not isinstance(message, dict):
        return None
    update = message.get("pollUpdateMessage")
    if not isinstance(update, dict):
        return None
    selected = []
    vote = update.get("vote") or {}
    if isinstance(vote.get("selectedOptions"), list):
        selected = [str(o) for o in vote["selectedOptions"] if o]
    if not selected and isinstance(msg.get("pollUpdates"), list):
        selected = [u.get("name") for u in msg["pollUpdates"]
                    if isinstance(u, dict) and u.get("voters") and u.get("name")]
    if not selected:
        return None
    key = msg.get("key") or {}
    if key.get("fromMe"):
        return None
    remote = key.get("participant") or key.get("remoteJid") or ""
    # In a 1:1 chat remoteJid is the client; participant only differs
    # in groups, which we never thank.
    remote = key.get("remoteJid") or remote
    return remote, selected


def _handle_poll_update(data):
    """Handle a messages.update webhook carrying poll votes.

    Evolution sends {keyId, remoteJid, fromMe, participant, status,
    pollUpdates: [{name, voters: [jid]}]} (aggregated votes). The
    fromMe flag describes the poll message itself (sent by the
    studio), not the voter, so it is not a reason to skip.
    """
    items = data if isinstance(data, list) else [data]
    thanked = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        poll_updates = item.get("pollUpdates")
        if not isinstance(poll_updates, list):
            continue
        selected = [u.get("name") for u in poll_updates
                    if isinstance(u, dict) and u.get("voters") and u.get("name")]
        if not selected:
            continue
        remote = item.get("remoteJid") or (item.get("key") or {}).get("remoteJid") or ""
        if _thank_for_poll_vote(remote, selected):
            thanked += 1
    return thanked


def _maybe_autoreply(remote, text, msg_type):
    """Decide and send an automatic reply for one logged 1:1 message."""
    if remote == PRI_JID:
        return
    greeted = set(_load_json_file("greeted.json", []))
    # Clients first greeted by this bridge version who have not yet
    # asked about booking/prices stay eligible for the one-time poll;
    # clients greeted before the poll existed are not in this file.
    poll_eligible = set(_load_json_file("poll_eligible.json", []))
    last_reply = _load_json_file("last_reply.json", {})
    now = datetime.now(timezone.utc)
    intent = _match_intent(text) if msg_type == "text" else None
    # A prices intent answers with the list for the procedure asked.
    price_text = _price_reply_text(text) if msg_type == "text" else REPLIES["prices"]
    is_new = remote not in greeted
    wants_booking = intent in ("booking", "prices")
    poll_due = wants_booking and (is_new or remote in poll_eligible)
    last_at = last_reply.get(remote)
    if last_at and not poll_due:
        try:
            last_dt = datetime.fromisoformat(last_at)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            if (now - last_dt).total_seconds() < REPLY_COOLDOWN_SECONDS:
                return
        except ValueError:
            pass
    if is_new:
        if intent == "thanks":
            # A first message that is only a thank-you gets just the
            # thank-you reply, not the welcome greeting on top of it.
            reply = REPLIES["thanks"]
        else:
            reply = REPLIES["greeting"]
            if intent:
                reply = reply + "\n\n" + (price_text if intent == "prices" else REPLIES[intent])
        greeted.add(remote)
        _save_json_file("greeted.json", sorted(greeted))
        if not wants_booking and intent != "thanks":
            poll_eligible.add(remote)
            _save_json_file("poll_eligible.json", sorted(poll_eligible))
    elif intent:
        reply = price_text if intent == "prices" else REPLIES[intent]
    else:
        reply = REPLIES["fallback"]
    if intent in ("hours", "booking"):
        reply = reply + _special_hours_notice()
    if poll_due:
        # New client booking: price + booking info, then the poll.
        if intent == "booking":
            reply = reply + "\n\n" + price_text
        reply = reply + "\n\n" + REPLIES["booking_info"]
    if _send_reply(remote, reply):
        last_reply[remote] = now.isoformat()
        _save_json_file("last_reply.json", last_reply)
        if poll_due:
            if _send_poll(remote) and remote in poll_eligible:
                poll_eligible.discard(remote)
                _save_json_file("poll_eligible.json", sorted(poll_eligible))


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
    if isinstance((msg.get("message") or {}).get("pollUpdateMessage"), dict) \
            and not _poll_vote_from_upsert(msg):
        # Poll deselect / undecryptable vote: never auto-reply to it.
        _append_jsonl("skipped.jsonl", {"reason": "poll-vote-empty", "id": msg_id, "at": _now_iso()})
        return False
    poll_vote = _poll_vote_from_upsert(msg)
    if poll_vote:
        remote_voter, selected = poll_vote
        _append_jsonl("messages.jsonl", {
            "id": msg_id,
            "from": remote_voter.replace("@s.whatsapp.net", "").replace("@lid", ""),
            "pushName": msg.get("pushName", ""),
            "type": "poll_vote",
            "text": ", ".join(selected),
            "timestamp": msg.get("messageTimestamp"),
            "received_at": _now_iso(),
        })
        _thank_for_poll_vote(remote_voter, selected)
        return True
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
    elif name == "messages.update":
        thanked = _handle_poll_update(data)
        summary = "messages.update: %d poll thank-you(s)" % thanked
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


def _is_http_url(value):
    return isinstance(value, str) and (
        value.startswith("http://") or value.startswith("https://")
    )


def _image_data_uri(content):
    """Turn raw base64 image bytes into a data: URI Baileys can open.

    Evolution passes status image content straight to Baileys as
    ``image: { url: content }``; Baileys decodes ``data:`` URIs and
    fetches http(s) URLs, but a raw base64 string would be treated as
    a local file path and fail. Returns (data_uri, kind) where kind is
    "url" or "base64", or raises ValueError for invalid content.
    """
    if _is_http_url(content):
        return content, "url"
    if isinstance(content, str) and content.startswith("data:image/"):
        if "," not in content:
            raise ValueError("content must be a URL, data URI or base64 image")
        try:
            base64.b64decode(content.split(",", 1)[1], validate=True)
        except (ValueError, IndexError):
            raise ValueError("content is not a valid base64 image")
        return content, "base64"
    if not isinstance(content, str) or not content.strip():
        raise ValueError("content is required")
    try:
        raw = base64.b64decode(content, validate=True)
    except ValueError:
        raise ValueError("content must be a URL, data URI or base64 image")
    if not raw:
        raise ValueError("content is required")
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    else:
        mime = "image/jpeg"
    return "data:%s;base64,%s" % (mime, content), "base64"


# Defaults for text statuses. Evolution requires both for text: a missing
# backgroundColor or font makes the server reject the status.
STORY_DEFAULT_BACKGROUND = "#25D366"
STORY_DEFAULT_FONT = 1


def post_story(body):
    """Validate a /story request and post the status via Evolution.

    Returns (http_status, response_dict). Never raises for bad input or
    for an Evolution failure: both are reported in the returned body
    and logged to stories.jsonl (image bytes are never logged, only
    their kind and length). The Evolution API key is never included in
    a log or a response.
    """
    record = {"at": _now_iso()}

    def fail(status, error):
        record.update({"ok": False, "error": error})
        _append_jsonl("stories.jsonl", record)
        return status, {"ok": False, "error": error}

    if not isinstance(body, dict):
        return fail(400, "body must be a JSON object")
    story_type = body.get("type")
    if story_type not in ("text", "image"):
        return fail(400, "type must be 'text' or 'image'")
    record["type"] = story_type
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        return fail(400, "content is required")

    payload = {"type": story_type}
    if story_type == "text":
        background = body.get("backgroundColor") or STORY_DEFAULT_BACKGROUND
        if not isinstance(background, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", background):
            return fail(400, "backgroundColor must be a hex color like #25D366")
        font = body.get("font", STORY_DEFAULT_FONT)
        if isinstance(font, bool) or not isinstance(font, int) or not 1 <= font <= 5:
            return fail(400, "font must be an integer from 1 to 5")
        payload.update({
            "content": content,
            "backgroundColor": background,
            "font": font,
        })
        record["content"] = content
    else:
        try:
            content, kind = _image_data_uri(content)
        except ValueError as exc:
            return fail(400, str(exc))
        payload["content"] = content
        caption = body.get("caption")
        if isinstance(caption, str) and caption:
            payload["caption"] = caption
        record["content"] = {"kind": kind, "length": len(content)}

    jid_list = body.get("statusJidList")
    if jid_list is not None:
        if (
            not isinstance(jid_list, list) or not jid_list
            or any(not isinstance(j, str) or not j.isdigit() for j in jid_list)
        ):
            return fail(400, "statusJidList must be a non-empty list of numeric strings")
        payload["statusJidList"] = list(jid_list)
        payload["allContacts"] = bool(body.get("allContacts", False))
    else:
        if body.get("allContacts", True) is False:
            return fail(400, "provide statusJidList or set allContacts to true")
        payload["allContacts"] = True

    try:
        result = _evolution_request(
            "POST", "/message/sendStatus/%s" % INSTANCE, payload,
        )
    except BaseException as exc:  # _evolution_request raises SystemExit on failure
        record.update({"ok": False, "error": str(exc)})
        _append_jsonl("stories.jsonl", record)
        return 502, {"ok": False, "error": str(exc)}
    record.update({"ok": True, "result": result})
    _append_jsonl("stories.jsonl", record)
    return 200, {"ok": True, "result": result}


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

    def _check_auth(self):
        """Bearer WEBHOOK_SECRET when one is set. Sends 401 and returns
        False when the secret is missing or wrong."""
        if WEBHOOK_SECRET:
            auth = self.headers.get("Authorization", "")
            if auth != "Bearer " + WEBHOOK_SECRET:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return False
        return True

    def _read_json_body(self):
        """Read and parse the request body. Returns (obj, error_response).
        error_response is a (status, dict) pair when parsing failed."""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8")), None
        except ValueError:
            return None, (400, {"ok": False, "error": "invalid json"})

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"ok": True, "instance": INSTANCE, "at": _now_iso()})
        else:
            self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path == "/webhook":
            if not self._check_auth():
                return
            event, error = self._read_json_body()
            if error is not None:
                self._send_json(*error)
                return
            try:
                summary = handle_event(event)
            except Exception as exc:  # keep the webhook answering
                self._send_json(500, {"ok": False, "error": str(exc)})
                return
            print("[bridge] %s" % summary, flush=True)
            self._send_json(200, {"ok": True, "summary": summary})
        elif self.path == "/story":
            if not self._check_auth():
                return
            body, error = self._read_json_body()
            if error is not None:
                self._send_json(*error)
                return
            status, response = post_story(body)
            self._send_json(status, response)
        else:
            self._send_json(404, {"ok": False, "error": "not found"})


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


def ensure_webhook_events():
    """Make sure the instance webhook subscribes to the events we need.

    Reads the current webhook config and, only when an event is
    missing, writes it back with the same URL/headers plus the
    missing events. Headers (which may carry the webhook secret) are
    never logged. Failures are logged and never block serving: poll
    votes also arrive via messages.upsert, which is already subscribed.
    """
    if not EVOLUTION_API_KEY or os.environ.get("ENSURE_WEBHOOK_EVENTS") == "0":
        return
    try:
        current = _evolution_request("GET", "/webhook/find/%s" % INSTANCE)
    except BaseException as exc:
        _append_jsonl("webhook_ensure.jsonl", {"ok": False, "error": str(exc), "at": _now_iso()})
        return
    if not isinstance(current, dict) or not current.get("url"):
        _append_jsonl("webhook_ensure.jsonl", {"ok": False, "error": "no webhook url configured", "at": _now_iso()})
        return
    events = list(current.get("events") or [])
    missing = [e for e in REQUIRED_WEBHOOK_EVENTS if e not in events]
    if not missing:
        _append_jsonl("webhook_ensure.jsonl", {"ok": True, "events": events, "changed": False, "at": _now_iso()})
        return
    payload = {"webhook": {
        "enabled": True,
        "url": current["url"],
        "headers": current.get("headers") or {},
        "byEvents": bool(current.get("webhookByEvents", current.get("byEvents", False))),
        "base64": bool(current.get("webhookBase64", current.get("base64", False))),
        "events": events + missing,
    }}
    try:
        _evolution_request("POST", "/webhook/set/%s" % INSTANCE, payload)
        _append_jsonl("webhook_ensure.jsonl", {
            "ok": True, "events": events + missing, "changed": True, "at": _now_iso(),
        })
    except BaseException as exc:
        _append_jsonl("webhook_ensure.jsonl", {"ok": False, "error": str(exc), "at": _now_iso()})


def cmd_serve():
    os.makedirs(DATA_DIR, exist_ok=True)
    threading.Thread(target=ensure_webhook_events, daemon=True).start()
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
