import json

import httpx

from forex_agent.notify.telegram import TelegramBot


def make_bot(pin=None):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, json.loads(request.content or b"{}")))
        return httpx.Response(200, json={"ok": True, "result": []})
    bot = TelegramBot("TOKEN", [42], pin, transport=httpx.MockTransport(handler))
    bot.handlers = {"/status": lambda a: "ok-status", "/pause": lambda a: "paused"}
    bot.callback_handler = lambda action, sid: f"{action}:{sid}"
    alerts = []
    bot.on_security = alerts.append
    return bot, calls, alerts


def test_unauthorized_chat_rejected():
    bot, _, alerts = make_bot()
    assert "non autorisé" in bot.handle_text(999, "/status")
    assert alerts and "999" in alerts[0]


def test_pin_required_for_sensitive():
    bot, _, alerts = make_bot(pin="1234")
    assert bot.handle_text(42, "/status") == "ok-status"
    assert "PIN" in bot.handle_text(42, "/pause")
    assert bot.handle_text(42, "/pause 1234") == "paused"
    assert alerts


def test_callback_auth():
    bot, _, _ = make_bot()
    assert bot.handle_callback(42, "approve:abc") == "approve:abc"
    assert "non autorisé" in bot.handle_callback(7, "approve:abc")


def test_send_with_buttons():
    bot, calls, _ = make_bot()
    bot._send_now("<b>hello</b>", [[("✅", "approve:1")]])
    path, payload = calls[0]
    assert path.endswith("/sendMessage") and payload["chat_id"] == 42 and payload["parse_mode"] == "HTML"
    assert payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "approve:1"


def test_access_request_owner_approves_full_access_member():
    bot, calls, _ = make_bot()
    saved = {}
    bot.on_members_change = saved.update
    who = {"first_name": "Karim", "username": "cousin_k"}
    assert "transmise au propriétaire" in bot.handle_text(777, "/status", who)
    req = [c for c in calls if c[0].endswith("/sendMessage") and c[1]["chat_id"] == 42]
    assert req and "Karim" in req[-1][1]["text"] and "member_add:777" in json.dumps(req[-1][1]["reply_markup"])
    bot.handle_text(777, "/status", who)  # pas de nouvelle demande dans l'heure (anti-spam)
    assert len([c for c in calls if c[0].endswith("/sendMessage") and c[1]["chat_id"] == 42]) == 1
    assert "Accès complet accordé" in bot.handle_callback(42, "member_add:777")  # 42 = propriétaire
    welcome = [c for c in calls if c[0].endswith("/sendMessage") and c[1]["chat_id"] == 777]
    assert welcome and "Accès accordé" in welcome[-1][1]["text"]
    assert 777 in bot.chat_ids and bot.handle_text(777, "/status") == "ok-status"  # accès complet
    assert "777" in saved and saved["777"]["name"] == "Karim"
    assert bot.handle_text(777, "/pause") == "paused"  # commandes sensibles comprises
    assert "Réservé au propriétaire" in bot.handle_text(777, "/utilisateurs")  # gestion : propriétaire seulement
    assert "Karim" in bot.handle_text(42, "/utilisateurs")
    assert "retiré" in bot.handle_text(42, "/retirer 777") and 777 not in bot.chat_ids
    assert "non autorisé" in bot.handle_text(777, "/status")


def test_only_owner_can_approve_and_members_survive_restart():
    bot, _, _ = make_bot()
    bot.load_members({"555": {"name": "Membre"}})
    assert 555 in bot.chat_ids and bot.handle_text(555, "/status") == "ok-status"
    assert "Réservé au propriétaire" in bot.handle_callback(555, "member_add:888")
    assert 888 not in bot.chat_ids
    assert "refusée" in bot.handle_callback(42, "member_deny:888") and 888 not in bot.chat_ids
