"""Hermes Agent (NousResearch) — күрделі тапсырмаларға арналған «ми».

Hermes шлюзі OpenAI-үйлесімді API береді (әдепкі http://127.0.0.1:8642/v1).
Іске қосу: `hermes config set API_SERVER_ENABLED true`, кілт — API_SERVER_KEY,
сосын `hermes gateway start`. Aidos-та кілт HERMES_API_KEY (.env / Баптаулар).
"""

import logging
import os

import requests

logger = logging.getLogger("aidos.hermes")

_CONVERSATION = "aidos-voice"  # Hermes жағында бір тұрақты әңгіме — жады сақталады


def _base() -> str:
    from aidos.core.settings import settings
    return (settings.current.hermes_url or "http://127.0.0.1:8642").rstrip("/")


def _headers() -> dict:
    key = os.getenv("HERMES_API_KEY", "")
    return {"Authorization": f"Bearer {key}"} if key else {}


def is_available() -> bool:
    try:
        return requests.get(f"{_base()}/health", headers=_headers(), timeout=3).ok
    except requests.RequestException:
        return False


def ask(task: str, level: str = "fast", timeout: int = 600) -> str:
    """Тапсырманы Hermes-ке беріп, соңғы мәтіндік жауабын қайтару."""
    instructions = (
        "Сұрау Aidos дауыс көмекшісі арқылы келді, жауап дауыспен оқылады. "
        "Тапсырманы орында, соңында 1–3 қысқа сөйлеммен нәтижені пайдаланушы тілінде айт, "
        "Markdown, тізім, код блоктарынсыз."
    )
    r = requests.post(
        f"{_base()}/v1/responses",
        headers=_headers(),
        # model_routes (Hermes config): fast → Haiku, smart → Sonnet
        json={"input": task, "instructions": instructions, "conversation": _CONVERSATION, "store": True,
              "model": "smart" if level == "smart" else "fast"},
        timeout=timeout,
    )
    if r.status_code == 401:
        return "Hermes кілті сәйкес келмеді — Баптаулардағы HERMES_API_KEY-ді тексеріңіз."
    r.raise_for_status()
    data = r.json()
    logger.info("Hermes жауабы (%s): model=%s", level, data.get("model"))
    if data.get("output_text"):
        return data["output_text"]
    parts = [
        c.get("text", "")
        for item in data.get("output", []) if item.get("type") == "message"
        for c in item.get("content", []) if c.get("type") in ("output_text", "text")
    ]
    return "\n".join(p for p in parts if p).strip() or "Hermes жауап бермеді."
