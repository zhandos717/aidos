"""Кілттер .env файлында сақталады — UI тек маскаланған түрін көреді."""

import os
from pathlib import Path

from dotenv import set_key

ENV_FILE = Path(__file__).resolve().parents[3] / ".env"

# UI-дан өзгертуге болатын кілттер: env атауы → көрсетілетін атау
SECRETS: dict[str, str] = {
    "ANTHROPIC_API_KEY": "Anthropic (Claude)",
    "OPENROUTER_API_KEY": "OpenRouter",
    "OPENAI_API_KEY": "OpenAI",
    "GEMINI_API_KEY": "Google Gemini",
    "DEEPSEEK_API_KEY": "DeepSeek",
    "AGENTROUTER_API_KEY": "AgentRouter",
    "TELEGRAM_BOT_TOKEN": "Telegram бот токені",
    "WEATHER_API_KEY": "Ауа райы (OpenWeatherMap)",
    "HERMES_API_KEY": "Hermes API_SERVER_KEY",
}


def mask(value: str) -> str:
    if not value:
        return ""
    return value[:6] + "…" + value[-4:] if len(value) > 14 else "••••"


def masked() -> dict[str, str]:
    return {k: mask(os.getenv(k, "")) for k in SECRETS}


def update(values: dict[str, str]) -> list[str]:
    """Бос емес мәндерді .env-ке жазып, ағымдағы процеске де қолдану. '-' — кілтті өшіру."""
    changed = []
    ENV_FILE.touch(exist_ok=True)
    for key, value in values.items():
        if key not in SECRETS:
            continue
        value = (value or "").strip()
        if not value or "…" in value or value == "••••":
            continue  # өзгертілмеген маска
        if value == "-":
            value = ""
        set_key(str(ENV_FILE), key, value, quote_mode="never")
        os.environ[key] = value
        changed.append(key)
    return changed
