"""pywebview көпірі: JS → Python (Api әдістері), Python → JS (Aidos.emit оқиғалары)."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import webview

from aidos.core.ai_factory import LLM_PROVIDERS
from aidos.core import autostart, secrets_store
from aidos.core.settings import settings
from aidos.core.tts import EDGE_VOICES, TTS_EFFECTS, TTS_PROVIDERS
from aidos.core.voice import STT_LANGUAGES, STT_PROVIDERS
from aidos.ui.session import ChatSession

logger = logging.getLogger("aidos.webui")

_WEB_DIR = Path(__file__).parent / "web"
_USER = "Сіз"
_AI = "Aidos"
_PREVIEW_TEXT = "Сәлем! Мен Aidos. Барлық жүйелер дайын."


class Api:
    def __init__(self, router, tts, ai_client) -> None:
        self._router = router
        self._tts = tts
        self._ai = ai_client
        self._window: webview.Window | None = None
        self._voice = None
        self._busy = False
        self._tts_enabled = True
        self._cancel = threading.Event()
        self._speech = None
        self._session = self._fresh_session()

    # ── Python → JS ───────────────────────────────────────────────────────────

    def _emit(self, event: str, payload=None) -> None:
        if self._window is None:
            return
        data = json.dumps(payload, ensure_ascii=False)
        try:
            self._window.evaluate_js(f"window.Aidos && Aidos.emit({json.dumps(event)}, {data})")
        except Exception as exc:
            logger.debug("evaluate_js қатесі: %s", exc)

    # ── Деректер ──────────────────────────────────────────────────────────────

    @staticmethod
    def _fresh_session() -> ChatSession:
        return ChatSession(session_id=datetime.now().strftime("%Y%m%d_%H%M%S"))

    @staticmethod
    def _sessions() -> list[dict]:
        return [
            {"id": s.session_id, "title": s.title}
            for s in ChatSession.all_sessions() if s.messages
        ]

    def _options(self) -> dict:
        from dotenv import load_dotenv
        load_dotenv(override=True)  # .env-ке қосылған кілттер қайта іске қоспай көрінсін
        return {
            "llm": [
                {"id": p.id, "title": p.title, "models": p.models, "default": p.default_model, "hasKey": p.has_key()}
                for p in LLM_PROVIDERS.values()
            ],
            "stt": STT_PROVIDERS,
            "sttLang": STT_LANGUAGES,
            "tts": TTS_PROVIDERS,
            "voices": EDGE_VOICES,
            "effects": TTS_EFFECTS,
            "secrets": [{"key": k, "title": t} for k, t in secrets_store.SECRETS.items()],
            "secretValues": secrets_store.masked(),
            "autostart": autostart.is_enabled(),
            "hermesOnline": _hermes_online(),
        }

    # ── JS шақыратын әдістер ──────────────────────────────────────────────────

    def init(self) -> dict:
        from dataclasses import asdict

        return {
            "settings": asdict(settings.current),
            "options": self._options(),
            "sessions": self._sessions(),
            "model": self._ai.model,
            "provider": self._ai.provider_id,
            "tts": self._tts_enabled,
        }

    def metrics(self) -> dict:
        from aidos.core.pc_status import get_pc_metrics

        return get_pc_metrics()

    def weather(self) -> dict | None:
        from aidos.agents.weather_agent import current_weather

        return current_weather()

    def new_chat(self) -> dict:
        self._session = self._fresh_session()
        return {"sessions": self._sessions()}

    def open_session(self, session_id: str) -> dict:
        for s in ChatSession.all_sessions():
            if s.session_id == session_id:
                self._session = s
                return {
                    "title": s.title,
                    "messages": [{"user": m["sender"] == _USER, "text": m["text"]} for m in s.messages],
                }
        return {"title": "", "messages": []}

    def set_ui_lang(self, lang: str) -> str:
        lang = "ru" if lang == "ru" else "kk"
        settings.update(ui_lang=lang)
        return lang

    def toggle_tts(self) -> bool:
        self._tts_enabled = not self._tts_enabled
        return self._tts_enabled

    def send(self, text: str) -> None:
        text = (text or "").strip()
        if not text or self._busy:
            return
        self._busy = True
        self._session.add(_USER, text)
        self._emit("sessions", {"list": self._sessions(), "active": self._session.session_id,
                                "title": self._session.title})
        threading.Thread(target=self._process, args=(text,), daemon=True).start()

    def stop(self) -> None:
        self._cancel.set()
        if self._speech is not None:
            self._speech.cancel()
        from aidos.core.tts import stop_playback
        stop_playback()

    def mic(self) -> None:
        from aidos.core.tts import is_speaking

        if is_speaking():
            self.stop()  # микрофонды басса — Aidos үндемей, тыңдауға көшеді
        elif self._busy:
            return
        threading.Thread(target=self._listen, daemon=True).start()

    def pick_voice_file(self) -> str:
        """Референс жазбаны таңдау диалогы."""
        res = self._window.create_file_dialog(
            webview.OPEN_DIALOG, file_types=("Аудио (*.wav;*.mp3;*.flac;*.ogg)", "Барлық файлдар (*.*)"),
        )
        return res[0] if res else ""

    def save_settings(self, values: dict) -> dict:
        secrets = values.pop("secrets", {}) or {}
        allowed = (values.get("telegram_allowed") or "").strip()
        if re.fullmatch(r"\d+:[\w-]{30,}", allowed):
            # бот токенін «Рұқсат ID» өрісіне қойып жіберсе — токен орнына көшіреміз
            secrets["TELEGRAM_BOT_TOKEN"] = allowed
            values["telegram_allowed"] = ""
        changed_keys = secrets_store.update(secrets)
        if "autostart" in values:
            try:
                autostart.set_enabled(bool(values["autostart"]))
            except Exception as exc:
                return {"ok": False, "error": f"Автоіске қосу: {exc}"}
        provider_id = values.get("llm_provider", self._ai.provider_id)
        model = (values.get("llm_model") or "").strip()
        provider = LLM_PROVIDERS.get(provider_id)
        if provider is None:
            return {"ok": False, "error": "Белгісіз провайдер"}
        from dotenv import load_dotenv
        load_dotenv(override=True)
        if not provider.has_key():
            return {"ok": False, "error": f".env файлына {provider.key_env} кілтін қосыңыз"}
        try:
            if (provider_id, model or provider.default_model) != (self._ai.provider_id, self._ai.model):
                self._ai.switch(provider_id, model)
        except Exception as exc:
            return {"ok": False, "error": f"Қосылмады: {exc}"}
        values["max_tokens"] = int(values.get("max_tokens", settings.current.max_tokens))
        values["fast_mode"] = bool(values.get("fast_mode", True))
        if "omni_steps" in values:
            values["omni_steps"] = int(values["omni_steps"] or 16)
        if any(k.endswith("_API_KEY") for k in changed_keys) and provider_id == self._ai.provider_id:
            try:
                self._ai.switch(provider_id, model)  # жаңа кілтпен клиентті қайта жасау
            except Exception as exc:
                return {"ok": False, "error": f"Қосылмады: {exc}"}
        known = set(settings.current.__dataclass_fields__)
        settings.update(**{k: v for k, v in values.items() if k in known})
        return {"ok": True, "model": self._ai.model, "provider": self._ai.provider_id}

    def preview_voice(self, values: dict) -> None:
        if self._tts is None:
            return
        settings.update(**{k: v for k, v in values.items() if k.startswith(("tts_", "omni_"))})
        threading.Thread(target=self._tts.speak, args=(_PREVIEW_TEXT,), daemon=True).start()

    # ── Фондық жұмыс ──────────────────────────────────────────────────────────

    def _listen(self) -> None:
        self._emit("state", "listening")
        try:
            if self._voice is None:
                from aidos.core.voice import VoiceInput
                self._voice = VoiceInput()
            text = self._voice.listen()
        except Exception as exc:
            self._emit("state", "idle")
            self._emit("status", f"Микрофон қатесі: {exc}")
            return
        self._emit("state", "idle")
        if text:
            self._emit("heard", text)
        else:
            self._emit("status", "Дауыс анықталмады — қайталап көріңіз")

    def _process(self, text: str) -> None:
        self._emit("state", "thinking")
        self._cancel.clear()
        speech = None
        streamed = False
        shown = ""

        def on_delta(delta: str) -> None:
            nonlocal speech, streamed, shown
            if self._cancel.is_set():
                # Генерацияны үзу: исключение HTTP стримін жабады
                raise _Stopped
            if not streamed:
                streamed = True
                if self._tts and self._tts_enabled:
                    speech = self._speech = self._tts.stream()
                    self._emit("state", "speaking")
                else:
                    self._emit("state", "idle")
            shown += delta
            self._emit("delta", delta)
            if speech:
                speech.feed(delta)

        try:
            response = self._router.route(text, on_delta=on_delta)
        except _Stopped:
            response = shown
        except Exception as exc:
            response = f"Қате: {exc}"
        if self._cancel.is_set():
            response = shown.strip() or "Тоқтатылды."

        self._emit("done", response)
        self._session.add(_AI, response)
        self._busy = False
        self._emit("sessions", {"list": self._sessions(), "active": self._session.session_id,
                                "title": self._session.title})

        try:
            if self._cancel.is_set():
                pass
            elif speech:
                speech.close()
                speech.wait()
            elif self._tts and self._tts_enabled:
                self._emit("state", "speaking")
                self._tts.speak(response)
        finally:
            self._speech = None
            self._emit("state", "idle")


class _Stopped(Exception):
    pass


def run_webui(router, tts=None, ai_client=None, hidden: bool = False) -> None:
    api = Api(router, tts, ai_client)
    _start_telegram(router)
    _set_app_id()
    window = webview.create_window(
        "Aidos",
        url=str(_WEB_DIR / "index.html"),
        js_api=api,
        width=1180,
        height=780,
        min_size=(820, 560),
        background_color="#04050A",
        hidden=hidden,
    )
    api._window = window
    window.events.shown += lambda: _apply_window_icon("Aidos")
    _setup_tray(window)
    webview.start()


_ICON = Path(__file__).resolve().parents[3] / "assets" / "icon.png"
_ICO = _ICON.with_suffix(".ico")


def _set_app_id() -> None:
    """Тапсырмалар тақтасында Python емес, Aidos ретінде топталсын (өз иконкасымен)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Zhandos.Aidos")
    except Exception as exc:
        logger.debug("AppUserModelID: %s", exc)


def _apply_window_icon(title: str) -> None:
    """Терезе мен тапсырмалар тақтасының иконкасы (WM_SETICON) — pythonw иконкасының орнына."""
    if sys.platform != "win32" or not _ICO.exists():
        return
    try:
        import ctypes
        u32 = ctypes.windll.user32
        u32.FindWindowW.restype = ctypes.c_void_p
        u32.LoadImageW.restype = ctypes.c_void_p
        u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = None
        for _ in range(20):
            hwnd = u32.FindWindowW(None, title)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return
        LR_LOADFROMFILE, IMAGE_ICON, WM_SETICON = 0x10, 1, 0x80
        big = u32.LoadImageW(None, str(_ICO), IMAGE_ICON, 256, 256, LR_LOADFROMFILE)
        small = u32.LoadImageW(None, str(_ICO), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        u32.SendMessageW(hwnd, WM_SETICON, 1, big)
        u32.SendMessageW(hwnd, WM_SETICON, 0, small)
    except Exception as exc:
        logger.debug("Терезе иконкасы: %s", exc)


def _setup_tray(window) -> None:
    """Жабу/кішірейту — терезе трейге кетеді; трейден ашу немесе толық шығу."""
    try:
        import pystray
        from PIL import Image
    except ImportError:
        logger.warning("pystray жоқ — трей өшірулі")
        return

    state = {"quitting": False}

    def show(icon=None, item=None) -> None:
        window.show()
        window.restore()

    def quit_app(icon, item) -> None:
        state["quitting"] = True
        icon.stop()
        window.destroy()
        os._exit(0)  # torch/TTS фондық ағындарын да тоқтату

    def on_closing() -> bool:
        if state["quitting"] or not settings.current.close_to_tray:
            state["quitting"] = True
            icon.stop()
            os._exit(0)
        window.hide()
        return False  # жабуды болдырмау → трейде қалады

    window.events.closing += on_closing
    window.events.minimized += lambda: settings.current.close_to_tray and window.hide()

    image = Image.open(_ICON) if _ICON.exists() else Image.new("RGB", (64, 64), "#04050A")
    icon = pystray.Icon(
        "aidos", image, "Aidos",
        menu=pystray.Menu(
            pystray.MenuItem("Ашу", show, default=True),
            pystray.MenuItem("Шығу", quit_app),
        ),
    )
    icon.run_detached()


_telegram_thread: threading.Thread | None = None


def _start_telegram(router) -> None:
    """Баптауда қосулы болса, Telegram ботын UI-мен қатар фонда іске қосу."""
    global _telegram_thread

    def maybe_start(cfg) -> None:
        global _telegram_thread
        if not cfg.telegram_enabled or not os.getenv("TELEGRAM_BOT_TOKEN"):
            return
        if _telegram_thread and _telegram_thread.is_alive():
            return
        from aidos.main import _normalize_query
        from aidos.telegram_bot import run_telegram_mode

        def run() -> None:
            try:
                run_telegram_mode(router, _normalize_query)
            except Exception as exc:
                logger.error("Telegram бот қатесі: %s", exc)

        _telegram_thread = threading.Thread(target=run, daemon=True, name="telegram")
        _telegram_thread.start()
        logger.info("Telegram бот фонда іске қосылды")

    maybe_start(settings.current)
    settings.subscribe(maybe_start)


def _hermes_online() -> bool:
    try:
        from aidos.core import hermes_client
        return hermes_client.is_available()
    except Exception:
        return False
