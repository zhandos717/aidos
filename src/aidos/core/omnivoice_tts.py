"""OmniVoice — клондалған дауыспен жергілікті TTS (GPU).

Референс жазба мен мәтін «Баптаулар → Дауыс» бөлімінен алынады (settings.omni_*).
Дауыс промпты жазбаның қасына <аты>.pt болып сақталады және жазба өзгерсе қайта жасалады.
"""

import logging
import threading
import time
from pathlib import Path

import numpy as np

from aidos.core.settings import settings

logger = logging.getLogger("aidos.omnivoice")

SAMPLE_RATE = 24000
IDLE_OFFLOAD_S = 600  # 10 мин үнсіз — модель RAM-ға


def _free_cache() -> None:
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _voiced_seconds(audio, sr: int = SAMPLE_RATE) -> float:
    a = np.asarray(audio, dtype=np.float32).ravel()
    hop = int(sr * 0.02)
    if len(a) < hop:
        return 0.0
    rms = np.sqrt((a[: len(a) // hop * hop].reshape(-1, hop) ** 2).mean(1))
    return float((rms > 0.01).sum() * 0.02)


def gpu_stats() -> dict:
    import torch
    if not torch.cuda.is_available():
        return {}
    mb = lambda x: round(x / 2**20)
    return {"allocated_mb": mb(torch.cuda.memory_allocated()), "reserved_mb": mb(torch.cuda.memory_reserved())}


class OmniVoiceTTS:
    def __init__(self) -> None:
        self._model = None
        self._prompt = None
        self._prompt_key: tuple | None = None
        self._extra_prompts: dict[tuple, object] = {}  # басқа дауыстар (мыс. Hermes үшін)
        self._lock = threading.Lock()
        self._last_use = 0.0
        self._on_cpu = False
        self._timer: threading.Timer | None = None

    # --- видеожадты үнемдеу: бос тұрса модель RAM-ға көшеді ---
    def _to_gpu(self) -> None:
        if self._on_cpu:
            import torch
            if torch.cuda.is_available():
                t = time.time()
                self._model.to("cuda:0")
                self._on_cpu = False
                logger.info("OmniVoice GPU-ға қайтарылды (%.1f с)", time.time() - t)

    def offload(self) -> bool:
        """Модельді RAM-ға көшіру (ComfyUI т.б. үшін VRAM босату)."""
        with self._lock:
            if self._model is None or self._on_cpu:
                return False
            self._model.to("cpu")
            self._on_cpu = True
            _free_cache()
            logger.info("OmniVoice RAM-ға көшірілді (VRAM босатылды)")
            return True

    def _schedule_offload(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._timer = threading.Timer(IDLE_OFFLOAD_S, self._idle_check)
        self._timer.daemon = True
        self._timer.start()

    def _idle_check(self) -> None:
        if time.time() - self._last_use >= IDLE_OFFLOAD_S - 1:
            self.offload()

    def _load_model(self) -> None:
        import torch
        from omnivoice import OmniVoice

        device = "cuda:0" if torch.cuda.is_available() else "cpu"
        logger.info("OmniVoice жүктелуде (%s)...", device)
        self._model = OmniVoice.from_pretrained(
            "k2-fsa/OmniVoice", device_map=device,
            dtype=torch.float16 if device != "cpu" else torch.float32,
        )

    def _ensure_prompt(self) -> None:
        from omnivoice import VoiceClonePrompt

        cfg = settings.current
        ref = Path(cfg.omni_ref_audio).expanduser() if cfg.omni_ref_audio else None
        key = (str(ref), ref.stat().st_mtime if ref and ref.exists() else 0, cfg.omni_ref_text)
        if key == self._prompt_key:
            return
        self._prompt_key, self._prompt = key, None
        if not ref or not ref.exists():
            logger.warning("Референс жазба жоқ (%s) — авто дауыс", ref)
            return
        cache = ref.with_suffix(".pt")
        if cache.exists() and cache.stat().st_mtime >= ref.stat().st_mtime and not cfg.omni_ref_text:
            self._prompt = VoiceClonePrompt.load(str(cache))
        else:
            self._prompt = self._model.create_voice_clone_prompt(
                ref_audio=str(ref), ref_text=cfg.omni_ref_text.strip() or None,
            )
            self._prompt.save(str(cache))
            logger.info("Дауыс промпты жасалды: %s", cache)

    def _prompt_for(self, ref: Path):
        from omnivoice import VoiceClonePrompt

        key = (str(ref), ref.stat().st_mtime)
        if key not in self._extra_prompts:
            cache = ref.with_suffix(".pt")
            if cache.exists() and cache.stat().st_mtime >= ref.stat().st_mtime:
                self._extra_prompts[key] = VoiceClonePrompt.load(str(cache))
            else:
                prompt = self._model.create_voice_clone_prompt(ref_audio=str(ref), ref_text=None)
                prompt.save(str(cache))
                self._extra_prompts[key] = prompt
        return self._extra_prompts[key]

    def synth(self, text: str, ref_audio: str | None = None) -> tuple[np.ndarray, int]:
        """ref_audio берілсе — сол дауыспен, әйтпесе баптаудағы негізгі дауыспен."""
        with self._lock:
            if self._model is None:
                self._load_model()
            if ref_audio:
                prompt = self._prompt_for(Path(ref_audio).expanduser())
            else:
                self._ensure_prompt()
                prompt = self._prompt
            kwargs = {"voice_clone_prompt": prompt} if prompt is not None else {}
            steps = max(4, int(settings.current.omni_steps or 16))
            self._to_gpu()
            audio = self._model.generate(text=text, num_step=steps, **kwargs)[0]
            self._last_use = time.time()
            _free_cache()
        self._schedule_offload()
        audio = _trim_lead(np.asarray(audio, dtype=np.float32))
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
        return pcm, SAMPLE_RATE


def _trim_lead(audio: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Сөйлеу алдындағы шу/шертуді кесу: алғашқы ≥0.25 с үздіксіз сөйлеуден бастаймыз.

    Шулы референстен клондалған дауыс кейде басында қысқа «тықыл» мен фон шуын қайталайды.
    """
    hop = int(sr * 0.02)
    if len(audio) < hop * 20:
        return audio
    rms = np.sqrt(np.convolve(audio ** 2, np.ones(hop) / hop, mode="valid")[::hop])
    # Тек нақты тыныштықты кесеміз (≈ −50 дБ): тыныш дыбыстар (с, в, дем) ешқашан кесілмейді.
    first = next((i for i, x in enumerate(rms) if x > 3e-3), None)
    if first is None:
        return audio
    start = max(0, first * hop - int(sr * 0.08))
    if start == 0:
        return audio
    out = audio[start:].copy()
    fade = int(sr * 0.01)
    out[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
    return out
