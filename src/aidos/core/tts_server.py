"""OpenAI-үйлесімді TTS сервері (POST /v1/audio/speech) — Hermes Aidos дауысымен сөйлесін.

Hermes config:
  tts.provider: openai
  tts.openai.base_url: http://127.0.0.1:8765/v1
  tts.openai.voice: dk        # ~/.aidos/voice/dk_ref.wav (немесе dk.wav); "aidos" — негізгі дауыс
Модель Aidos ішінде бір рет жүктеледі (OmniVoice ортақ), сондықтан Aidos іске қосулы болуы керек.
"""

import io
import json
import logging
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import soundfile as sf

logger = logging.getLogger("aidos.tts_server")

_VOICE_DIR = Path("~/.aidos/voice").expanduser()
_SENT = re.compile(r"(?<=[.!?…])\s+|\n+")
_FORMATS = {  # response_format → (soundfile format, subtype, mime, sample rate)
    "opus": ("OGG", "OPUS", "audio/ogg", 48000),
    "mp3": ("MP3", "MPEG_LAYER_III", "audio/mpeg", 24000),
    "wav": ("WAV", "PCM_16", "audio/wav", 24000),
    "flac": ("FLAC", "PCM_16", "audio/flac", 24000),
}


_stt = None  # GigaAM, бірінші STT сұранысында жүктеледі
_BOT_FILE = _VOICE_DIR / "bot_voice.txt"  # Telegram ботының ағымдағы дауысы


def list_voices() -> list[str]:
    return sorted(f.name[:-8] for f in _VOICE_DIR.glob("*_ref.wav") if f.name != "piper_ref.wav")


def voice_names() -> dict[str, str]:
    """id → көрсетілетін атау (~/.aidos/voice/names.json)."""
    try:
        names = json.loads((_VOICE_DIR / "names.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        names = {}
    return {v: names.get(v, v) for v in list_voices() + ["aidos"]}


def bot_voice() -> str:
    try:
        return _BOT_FILE.read_text(encoding="utf-8").strip() or "aidos"
    except OSError:
        return "aidos"


_ENDINGS = ("ами", "ями", "ому", "ему", "ой", "ей", "ом", "ем", "ам", "ям", "ах", "ях",
            "ке", "қа", "ға", "ге", "ты", "ті", "ды", "ді", "а", "я", "у", "ю", "е", "ы", "и")


def resolve_voice(text: str) -> str | None:
    """Аты септелген болса да (Асета, Чину, Даником, Асетке) — дауыс id-ін табу."""
    t = re.sub(r"[^\w]", "", (text or "").strip().lower())
    if not t:
        return None
    names = voice_names()
    for vid, title in names.items():
        if t in (vid, title.lower()):
            return vid
    for vid, title in names.items():
        base = title.lower()
        stem = base[:-1] if len(base) > 3 and base[-1] in "аяоь" else base  # Чина → Чин, Кука → Кук
        for end in _ENDINGS:
            if t == base + end or t == stem + end:
                return vid
    return None


def set_bot_voice(name: str) -> bool:
    name = resolve_voice(name) or name
    name = re.sub(r"[^\w-]", "", (name or "").lower())
    if name not in list_voices() and name != "aidos":
        return False
    _BOT_FILE.write_text(name, encoding="utf-8")
    return True


def _voice_path(voice: str) -> str | None:
    """'aidos'/'default' → баптаудағы дауыс; 'bot' → ботқа таңдалған дауыс;
    әйтпесе ~/.aidos/voice/<voice>_ref.wav немесе <voice>.wav."""
    v = re.sub(r"[^\w-]", "", (voice or "").lower())
    if v == "bot":
        v = bot_voice()
    if v in ("", "aidos", "default", "alloy"):
        return None
    for name in (f"{v}_ref.wav", f"{v}.wav"):
        if (_VOICE_DIR / name).exists():
            return str(_VOICE_DIR / name)
    return None


def _trim_edges(pcm: np.ndarray, sr: int, keep: float = 0.03) -> np.ndarray:
    """Бөліктің басы мен соңындағы тыныштықты (−45 дБ) кесу."""
    a = np.abs(pcm.astype(np.float32)) / 32768
    hop = int(sr * 0.01)
    if len(a) < hop * 5:
        return pcm
    rms = np.sqrt((a[: len(a) // hop * hop].reshape(-1, hop) ** 2).mean(1))
    voiced = np.where(rms > 0.006)[0]
    if not len(voiced):
        return pcm
    s = max(0, voiced[0] * hop - int(sr * keep))
    e = min(len(pcm), (voiced[-1] + 1) * hop + int(sr * keep * 2))
    return pcm[s:e]


def _encode(pcm: np.ndarray, sr: int, fmt: str) -> tuple[bytes, str, int]:
    sf_fmt, sub, mime, out_sr = _FORMATS.get(fmt, _FORMATS["mp3"])
    audio = pcm.astype(np.float32) / 32768.0
    if out_sr != sr:
        import librosa
        audio = librosa.resample(audio, orig_sr=sr, target_sr=out_sr)
    if fmt == "pcm":
        return pcm.astype("<i2").tobytes(), "audio/pcm", sr
    buf = io.BytesIO()
    sf.write(buf, audio, out_sr, format=sf_fmt, subtype=sub)
    return buf.getvalue(), mime, out_sr


def _make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # http.server шуын logging-ке бағыттау
            logger.debug(fmt, *args)

        def _json(self, code: int, obj: dict) -> None:
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _transcribe(self):
            """OpenAI-үйлесімді STT: multipart 'file' → GigaAM (ru + kk) → {"text": ...}."""
            from email.parser import BytesParser
            from email.policy import default as email_policy

            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            msg = BytesParser(policy=email_policy).parsebytes(
                b"Content-Type: " + self.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + body)
            data = None
            for part in msg.iter_parts():
                if part.get_param("name", header="content-disposition") == "file":
                    data = part.get_payload(decode=True)
            if not data:
                return self._json(400, {"error": "file required"})
            try:
                import tempfile
                from aidos.core.voice_clone import _load
                global _stt
                if _stt is None:
                    from aidos.core.voice import GigaAMTranscriber
                    _stt = GigaAMTranscriber()
                with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
                    tmp.write(data)
                audio24 = _load(Path(tmp.name))
                Path(tmp.name).unlink(missing_ok=True)
                import librosa
                audio16 = librosa.resample(audio24, orig_sr=24000, target_sr=16000)
                # GigaAM CTC 25 с-тан ұзын аудионы бөліп таниды
                step = 16000 * 20
                text = " ".join(_stt.transcribe(audio16[i:i + step], "auto").strip()
                                for i in range(0, len(audio16), step)).strip()
            except Exception as exc:
                logger.error("STT қатесі: %s", exc)
                return self._json(500, {"error": str(exc)})
            logger.info("STT: %d байт → %r", len(data), text[:80])
            return self._json(200, {"text": text})

        def do_GET(self):
            if self.path.rstrip("/") == "/v1/voices":
                names = voice_names()
                return self._json(200, {"voices": list(names.values()), "ids": names,
                                        "bot": names.get(bot_voice(), bot_voice())})
            if self.path.rstrip("/") == "/v1/gpu":
                from aidos.core.omnivoice_tts import gpu_stats
                omni = engine._omni
                return self._json(200, {**gpu_stats(), "omni_loaded": bool(omni and omni._model),
                                        "omni_on_cpu": bool(omni and omni._on_cpu)})
            if self.path.rstrip("/") in ("/health", "/v1/models"):
                return self._json(200, {"ok": True, "data": [{"id": "omnivoice", "object": "model"}]})
            self._json(404, {"error": "not found"})

        def do_POST(self):
            if self.path.rstrip("/") == "/v1/gpu/release":  # ComfyUI алдында VRAM босату
                from aidos.core.omnivoice_tts import gpu_stats
                moved = bool(engine._omni and engine._omni.offload())
                return self._json(200, {"offloaded": moved, **gpu_stats()})
            if self.path.rstrip("/") == "/v1/audio/transcriptions":
                return self._transcribe()
            if self.path.rstrip("/") == "/v1/voices/clone":
                try:
                    req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                except ValueError:
                    return self._json(400, {"error": "bad json"})
                title = (req.get("title") or req.get("name") or "").strip()
                if not title:
                    return self._json(400, {"error": "title required — ask the user how to name the voice"})
                try:
                    from aidos.core.voice_clone import clone
                    info = clone(title, req.get("path") or None)
                except ValueError as exc:
                    return self._json(404, {"error": str(exc)})
                except Exception as exc:
                    logger.error("Дауыс клондау қатесі: %s", exc)
                    return self._json(500, {"error": str(exc)})
                return self._json(200, {"ok": True, **info, "voices": list(voice_names().values())})
            if self.path.rstrip("/") == "/v1/voices/bot":
                try:
                    name = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}").get("voice", "")
                except ValueError:
                    return self._json(400, {"error": "bad json"})
                if not set_bot_voice(name):
                    return self._json(404, {"error": f"no voice '{name}'", "voices": list(voice_names().values())})
                logger.info("Бот дауысы ауыстырылды: %s", name)
                return self._json(200, {"ok": True, "bot": voice_names().get(bot_voice(), bot_voice())})
            if self.path.rstrip("/") != "/v1/audio/speech":
                return self._json(404, {"error": "not found"})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            except ValueError:
                return self._json(400, {"error": "bad json"})
            text = (req.get("input") or "").strip()
            fmt = (req.get("response_format") or "mp3").lower()
            if not text:
                return self._json(400, {"error": "empty input"})
            if fmt not in _FORMATS and fmt != "pcm":
                return self._json(422, {"error": f"unsupported format {fmt}"})
            try:
                from aidos.core.tts import numbers_to_words

                if engine._omni is None:
                    engine.warmup_omni()
                ref = _voice_path(req.get("voice", ""))
                # Бүкіл мәтін бір өтуде — сөйлемдер арасы табиғи, «желім» паузалары жоқ.
                # Тек өте ұзын мәтінді (~400+ таңба) абзац/сөйлем топтарына бөлеміз.
                clean = numbers_to_words(text)
                parts, cur = [], ""
                for s in (p for p in _SENT.split(clean) if p.strip()):
                    if cur and len(cur) + len(s) > 400:
                        parts.append(cur)
                        cur = ""
                    cur = f"{cur} {s}".strip()
                parts = parts + [cur] if cur else parts or [clean]
                from aidos.core.omnivoice_tts import _voiced_seconds

                def speak(pieces, gap):
                    out, rate = [], 24000
                    for i, piece in enumerate(pieces):
                        pcm, rate = engine._omni.synth(piece, ref_audio=ref)
                        out.append(pcm)
                        if i < len(pieces) - 1:
                            out.append(np.zeros(int(rate * gap), dtype=np.int16))
                    return np.concatenate(out), rate

                # Сөйлем-сөйлеммен (OmniVoice қысқа бөлікте сапалы), әр бөліктің шетіндегі
                # тыныштықты кесіп, қысқа табиғи паузамен жалғаймыз — «желім» бос орындары жоқ.
                sents = [p for p in _SENT.split(clean) if p.strip()] or [clean]
                chunks, sr = [], 24000
                for i, s in enumerate(sents):
                    pcm, sr = engine._omni.synth(s, ref_audio=ref)
                    chunks.append(_trim_edges(pcm, sr))
                    if i < len(sents) - 1:
                        chunks.append(np.zeros(int(sr * 0.18), dtype=np.int16))
                del parts, speak, _voiced_seconds
                data, mime, out_sr = _encode(np.concatenate(chunks), sr, fmt)
            except Exception as exc:
                logger.error("TTS сервер қатесі: %s", exc)
                return self._json(500, {"error": str(exc)})
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("X-Audio-Sample-Rate", str(out_sr))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            logger.info("TTS сервер: %d таңба → %s (%s), дауыс=%s", len(text), fmt, mime, req.get("voice"))

    return Handler


def start(engine, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Фонда іске қосу; порт бос болмаса — тек ескерту."""
    try:
        server = ThreadingHTTPServer((host, port), _make_handler(engine))
    except OSError as exc:
        logger.warning("TTS сервер %s:%d іске қосылмады: %s", host, port, exc)
        return
    threading.Thread(target=server.serve_forever, daemon=True, name="tts-server").start()
    logger.info("OpenAI-үйлесімді TTS сервер: http://%s:%d/v1/audio/speech", host, port)
