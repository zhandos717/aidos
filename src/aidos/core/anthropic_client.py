"""Claude (Anthropic) клиенті — ресми anthropic SDK арқылы."""

import logging
import os

import anthropic

from aidos.core.ollama_client import SYSTEM_PROMPT
from aidos.core.settings import settings

logger = logging.getLogger("aidos.anthropic")

_BETAS = ["server-side-fallback-2026-07-01"]


def _split(messages: list[dict], system: str | None) -> tuple[str | None, list[dict]]:
    """OpenAI стиліндегі 'system' хабарламаларын system параметріне жинау."""
    sys_parts = [system] if system else []
    out: list[dict] = []
    for m in messages:
        if m.get("role") == "system":
            sys_parts.append(str(m.get("content", "")))
        else:
            out.append({"role": m["role"], "content": m.get("content") or ""})
    return ("\n\n".join(sys_parts) or None), out


class AnthropicClient:
    def __init__(self, model: str, api_key: str = "") -> None:
        self._model = model
        # Системадағы ANTHROPIC_BASE_URL (мысалы, жергілікті прокси) Айдосқа әсер етпесін
        base_url = os.getenv("AIDOS_ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        self._client = anthropic.Anthropic(api_key=api_key or None, base_url=base_url, timeout=60.0)
        logger.info("Claude клиенті жасалды, модель=%s", model)

    @property
    def model(self) -> str:
        return self._model

    def is_available(self) -> bool:
        try:
            self._client.models.retrieve(self._model)
            return True
        except anthropic.APIConnectionError as exc:
            # іске қосылғандағы уақытша желі ақауы — нақты сұраныстарда SDK қайталайды
            logger.warning("Claude тексеруі сәтсіз (желі), жалғастырамыз: %s", exc)
            return True
        except anthropic.APIError as exc:
            logger.error("Claude қол жетімсіз: %s", exc)
            return False

    def _params(self, messages: list[dict], system: str | None) -> dict:
        sys_text, msgs = _split(messages, system)
        params = dict(
            model=self._model,
            max_tokens=max(settings.current.max_tokens, 4096),
            messages=msgs,
        )
        if "haiku" not in self._model:  # Haiku-да серверлік fallback жоқ
            params |= {"betas": _BETAS, "fallbacks": "default"}
        else:
            params["output_config"] = {"effort": "low"}  # дауыс көмекшісіне жылдам жауап
        if sys_text:
            params["system"] = sys_text
        return params

    def chat(self, messages: list[dict], system: str | None = None) -> str:
        logger.info("Claude сұраныс: model=%s, messages=%d", self._model, len(messages))
        resp = self._client.beta.messages.create(**self._params(messages, system))
        if resp.stop_reason == "refusal":
            return "Кешіріңіз, бұл сұраққа жауап бере алмаймын."
        return "".join(b.text for b in resp.content if b.type == "text")

    def chat_stream(self, messages: list[dict], system: str | None = None):
        logger.info("Claude stream: model=%s, messages=%d", self._model, len(messages))
        with self._client.beta.messages.stream(**self._params(messages, system)) as stream:
            yield from stream.text_stream

    def chat_with_default_system(self, messages: list[dict]) -> str:
        return self.chat(messages, system=SYSTEM_PROMPT)
