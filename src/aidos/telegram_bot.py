"""Telegram бот режимі — Aidos-пен Telegram арқылы сөйлесу.

.env:
  TELEGRAM_BOT_TOKEN=123456:ABC...      (@BotFather-дан)
  TELEGRAM_ALLOWED_USERS=123456789      (үтір арқылы user id; бос болса — бәріне рұқсат)
"""

import logging
import os
import time

import requests

_log = logging.getLogger("aidos.telegram")
_API = "https://api.telegram.org/bot{token}/{method}"


class TelegramBot:
    def __init__(self, router, normalize) -> None:
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not self.token:
            raise ValueError("TELEGRAM_BOT_TOKEN .env файлында жоқ")
        self.router = router
        self.normalize = normalize
        self.offset = 0

    @property
    def allowed(self) -> set[int]:
        from aidos.core.settings import settings
        raw = settings.current.telegram_allowed or os.getenv("TELEGRAM_ALLOWED_USERS", "")
        return {int(x) for x in raw.replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()}

    def _call(self, method: str, **params):
        r = requests.post(_API.format(token=self.token, method=method), json=params, timeout=60)
        r.raise_for_status()
        return r.json().get("result")

    def send(self, chat_id: int, text: str) -> None:
        for i in range(0, max(len(text), 1), 4000):
            self._call("sendMessage", chat_id=chat_id, text=text[i:i + 4000] or "…")

    def _handle(self, msg: dict) -> None:
        chat_id = msg["chat"]["id"]
        user_id = msg.get("from", {}).get("id")
        text = msg.get("text")
        if self.allowed and user_id not in self.allowed:
            self.send(chat_id, f"Рұқсат жоқ. Сіздің ID: {user_id}")
            _log.warning("Рұқсатсыз пайдаланушы: %s", user_id)
            return
        if not text:
            self.send(chat_id, "Әзірге тек мәтін қабылдаймын.")
            return
        if text.startswith("/start"):
            self.send(chat_id, "Сәлем! Мен Aidos — қазақ AI көмекшімін. Сұрағыңызды жазыңыз.")
            return
        if text.startswith("/status"):
            from aidos.core.pc_status import get_pc_status
            self.send(chat_id, get_pc_status())
            return
        query = self.normalize(text)
        _log.info("Кіріс: '%s' (telegram, user=%s)", query, user_id)
        self._call("sendChatAction", chat_id=chat_id, action="typing")
        try:
            response = self.router.route(query)
        except Exception as exc:
            _log.error("Жауап беру қатесі: %s", exc)
            response = "Қате: жауап беру мүмкін болмады."
        self.send(chat_id, str(response))

    def run(self) -> None:
        me = self._call("getMe")
        _log.info("Telegram бот іске қосылды: @%s", me.get("username"))
        print(f"✓ Telegram бот: @{me.get('username')} — Ctrl+C тоқтату үшін")
        while True:
            try:
                updates = self._call("getUpdates", offset=self.offset, timeout=50)
            except requests.RequestException as exc:
                _log.warning("getUpdates қатесі: %s", exc)
                time.sleep(3)
                continue
            for upd in updates or []:
                self.offset = upd["update_id"] + 1
                msg = upd.get("message")
                if msg:
                    try:
                        self._handle(msg)
                    except Exception as exc:
                        _log.error("Хабарлама өңдеу қатесі: %s", exc)


def run_telegram_mode(router, normalize) -> None:
    TelegramBot(router, normalize).run()
