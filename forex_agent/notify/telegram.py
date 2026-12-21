"""Bot Telegram : notifications instantanées + commandes authentifiées.

Sécurité :
  * Propriétaires : les chat_id de FXA_TELEGRAM_CHAT_IDS. Membres : comptes que le propriétaire a autorisés depuis
    Telegram (bouton ✅ sur la demande d'accès), accès complet, conservés en base. Tout autre compte est refusé,
    signalé comme alerte de sécurité, et sa demande est transmise au propriétaire.
  * Commandes sensibles (/pause, /resume, /reset, /auto, /go, /stop, /close) : chat autorisé +
    code PIN si FXA_TELEGRAM_PIN est défini (ex. « /resume 1234 »).
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable

import httpx

from ..logging_setup import redact

log = logging.getLogger("telegram")

SENSITIVE = {"/pause", "/resume", "/reset", "/auto", "/go", "/stop", "/close", "/soir", "/reprise"}
HELP = ("Commandes : /status · /positions · /performance · /pause · /resume · "
        "/reset (réinitialise la sécurité, compte vérifié) · "
        "/auto [on|off] · /go (ordre de test) · /stop (arrêt d'urgence) · /close &lt;ticket&gt; · "
        "/soir [on|off] (petits gains jusqu'à 21 h 30) · "
        "/reprise [on|off] (position fermée à la main en gain rouverte aussitôt) · "
        "/utilisateurs · /retirer &lt;chat_id&gt; (propriétaire) · /help")


class TelegramBot:
    def __init__(self, token: str | None, chat_ids: list[int], pin: str | None = None,
                 api_base: str = "https://api.telegram.org", transport: httpx.BaseTransport | None = None):
        self.token = token
        self.owners = [int(c) for c in chat_ids]
        self.members: dict[int, dict] = {}          # autorisés par le propriétaire, accès complet
        self.chat_ids = list(self.owners)           # destinataires des notifications et comptes autorisés
        self.on_members_change: Callable[[dict], None] | None = None
        self._asked: dict[int, float] = {}          # demandes d'accès déjà transmises (anti-spam)
        self.pin = pin or None
        self.enabled = bool(token and self.chat_ids)
        self.base = f"{api_base}/bot{token}" if token else ""
        self.client = httpx.Client(timeout=35, transport=transport) if self.enabled else None
        self.q: queue.Queue = queue.Queue()
        self.handlers: dict[str, Callable[[list[str]], str]] = {}
        self.callback_handler: Callable[[str, str], str] | None = None
        self.on_security: Callable[[str], None] | None = None
        self._offset = 0
        self._stop = threading.Event()
        self.last_ok: float | None = None
        self.last_error = ""
        self.sent = 0

    # ---------- envoi ----------
    def send(self, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> None:
        if not self.enabled:
            log.info("[telegram désactivé] %s", text.replace("\n", " | ")[:200])
            return
        self.q.put((text, buttons))

    def _post(self, method: str, payload: dict) -> dict | None:
        for attempt in range(3):
            try:
                r = self.client.post(f"{self.base}/{method}", json=payload)
                data = r.json()
                if data.get("ok"):
                    self.last_ok = time.time()
                    return data
                self.last_error = redact(str(data.get("description")))
                if r.status_code == 429:
                    time.sleep(float(data.get("parameters", {}).get("retry_after", 2)))
                    continue
                return None
            except Exception as e:  # noqa: BLE001 - réseau
                self.last_error = redact(str(e))
                time.sleep(1.5 * (attempt + 1))
        return None

    def _send_now(self, text: str, buttons: list[list[tuple[str, str]]] | None) -> None:
        for chat in self.chat_ids:
            payload: dict[str, Any] = {"chat_id": chat, "text": text[:4000], "parse_mode": "HTML",
                                       "disable_web_page_preview": True}
            if buttons:
                payload["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                                               for row in buttons]}
            if self._post("sendMessage", payload):
                self.sent += 1

    def _sender(self) -> None:
        while not self._stop.is_set():
            try:
                text, buttons = self.q.get(timeout=1)
            except queue.Empty:
                continue
            self._send_now(text, buttons)

    # ---------- utilisateurs ----------
    def load_members(self, members: dict | None) -> None:
        self.members = {int(k): v for k, v in (members or {}).items()}
        self.chat_ids = list(self.owners) + [c for c in self.members if c not in self.owners]

    def _members_changed(self) -> None:
        self.chat_ids = list(self.owners) + [c for c in self.members if c not in self.owners]
        if self.on_members_change:
            self.on_members_change({str(k): v for k, v in self.members.items()})

    def add_member(self, chat_id: int, info: dict | None = None, by: int | None = None) -> str:
        chat_id = int(chat_id)
        if chat_id in self.owners or chat_id in self.members:
            return "Ce compte a déjà accès."
        self.members[chat_id] = {**(info or {}), "added_by": by, "at": time.strftime("%Y-%m-%d %H:%M")}
        self._members_changed()
        return f"✅ Accès complet accordé à {self._label(chat_id)}."

    def remove_member(self, chat_id: int) -> str:
        chat_id = int(chat_id)
        if chat_id in self.owners:
            return "Un propriétaire (FXA_TELEGRAM_CHAT_IDS dans .env) ne peut pas être retiré depuis Telegram."
        if self.members.pop(chat_id, None) is None:
            return "Compte inconnu."
        self._members_changed()
        return f"Accès retiré au compte {chat_id}."

    def _label(self, chat_id: int) -> str:
        i = self.members.get(int(chat_id)) or {}
        name = " ".join(x for x in (i.get("name"), f"@{i['username']}" if i.get("username") else None) if x)
        return f"{name} (chat_id {chat_id})" if name else f"chat_id {chat_id}"

    def users_text(self) -> str:
        lines = ["👥 <b>Utilisateurs du bot</b> (accès complet)"]
        lines += [f"• propriétaire : chat_id {c}" for c in self.owners]
        lines += [f"• membre : {self._label(c)} — ajouté le {v.get('at', '?')}" for c, v in self.members.items()]
        lines.append("Retirer un membre : /retirer &lt;chat_id&gt;")
        return "\n".join(lines)

    def _request_access(self, chat_id: int, who: dict | None, text: str) -> None:
        now = time.time()
        if now - self._asked.get(chat_id, 0) < 3600:
            return
        self._asked[chat_id] = now
        who = who or {}
        name = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x) or "inconnu"
        user = f" @{who['username']}" if who.get("username") else ""
        msg = (f"👤 <b>Demande d'accès au bot</b>\n{name}{user} (chat_id <code>{chat_id}</code>) a écrit : "
               f"« {text[:60].replace('<', '&lt;')} »\nAutoriser lui donne un accès complet : toutes les commandes et "
               "toutes les notifications.")
        markup = {"inline_keyboard": [[{"text": "✅ Autoriser (accès complet)", "callback_data": f"member_add:{chat_id}"},
                                       {"text": "❌ Refuser", "callback_data": f"member_deny:{chat_id}"}]]}
        self._pending_info = getattr(self, "_pending_info", {})
        self._pending_info[chat_id] = {"name": name, "username": who.get("username")}
        for owner in self.owners:
            self._post("sendMessage", {"chat_id": owner, "text": msg, "parse_mode": "HTML", "reply_markup": markup})

    # ---------- réception ----------
    def authorized(self, chat_id: int) -> bool:
        return int(chat_id) in self.chat_ids

    def handle_text(self, chat_id: int, text: str, who: dict | None = None) -> str:
        if not self.authorized(chat_id):
            if self.on_security:
                self.on_security(f"Commande Telegram refusée depuis chat_id {chat_id} : {text[:40]}")
            if self.enabled:
                self._request_access(int(chat_id), who, text)
            return "⛔ Accès non autorisé. Ta demande a été transmise au propriétaire du bot."
        parts = text.strip().split()
        if not parts:
            return HELP
        cmd = parts[0].split("@")[0].lower()
        args = parts[1:]
        if cmd in ("/utilisateurs", "/retirer"):
            if int(chat_id) not in self.owners:
                return "Réservé au propriétaire du bot."
            if cmd == "/utilisateurs":
                return self.users_text()
            return self.remove_member(int(args[0])) if args and args[0].lstrip("-").isdigit() else "Usage : /retirer <chat_id>"
        if cmd in SENSITIVE and self.pin:
            if not args or args[-1] != self.pin:
                if self.on_security:
                    self.on_security(f"PIN invalide pour {cmd} (chat {chat_id})")
                return "🔐 Code PIN requis : ajoutez votre PIN à la fin de la commande."
            args = args[:-1]
        h = self.handlers.get(cmd)
        if h is None:
            return HELP
        try:
            return h(args)
        except Exception as e:  # noqa: BLE001
            return f"Erreur : {e}"

    def handle_callback(self, chat_id: int, data: str) -> str:
        if not self.authorized(chat_id):
            if self.on_security:
                self.on_security(f"Validation Telegram refusée depuis chat_id {chat_id}")
            return "⛔ Accès non autorisé."
        action, _, sid = data.partition(":")
        if action in ("member_add", "member_deny"):
            if int(chat_id) not in self.owners:
                return "Réservé au propriétaire du bot."
            target = int(sid)
            if action == "member_deny":
                return f"Demande de chat_id {target} refusée."
            info = getattr(self, "_pending_info", {}).get(target, {})
            reply = self.add_member(target, info, by=int(chat_id))
            if reply.startswith("✅"):
                self._post("sendMessage", {"chat_id": target, "parse_mode": "HTML",
                                           "text": "✅ Accès accordé à l'agent IA Forex : tu recevras toutes les notifications.\n" + HELP})
            return reply
        if self.callback_handler is None:
            return "Indisponible"
        return self.callback_handler(action, sid)

    def _poller(self) -> None:
        while not self._stop.is_set():
            data = self._post("getUpdates", {"offset": self._offset, "timeout": 25,
                                             "allowed_updates": ["message", "callback_query"]})
            if not data:
                time.sleep(3)
                continue
            for upd in data.get("result", []):
                self._offset = upd["update_id"] + 1
                if "message" in upd and "text" in upd["message"]:
                    m = upd["message"]
                    reply = self.handle_text(m["chat"]["id"], m["text"], m.get("from"))
                    self._post("sendMessage", {"chat_id": m["chat"]["id"], "text": reply, "parse_mode": "HTML"})
                elif "callback_query" in upd:
                    cq = upd["callback_query"]
                    chat = cq["message"]["chat"]["id"]
                    reply = self.handle_callback(chat, cq.get("data", ""))
                    self._post("answerCallbackQuery", {"callback_query_id": cq["id"], "text": reply[:190]})
                    self._post("sendMessage", {"chat_id": chat, "text": reply, "parse_mode": "HTML"})

    def start(self) -> None:
        if not self.enabled:
            return
        threading.Thread(target=self._sender, name="tg-sender", daemon=True).start()
        threading.Thread(target=self._poller, name="tg-poller", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def connected(self) -> bool:
        return self.enabled and self.last_ok is not None and time.time() - self.last_ok < 120

    def test(self) -> bool:
        if not self.enabled:
            return False
        return self._post("getMe", {}) is not None
