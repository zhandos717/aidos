"""Аудио/видеодан дауыс үлгісін жасау: ffmpeg → шуды тазалау → 5–10 с таза үзінді → <id>_ref.wav.

Telegram (Hermes) арқылы жіберілген файлдарды да табады: path берілмесе,
Hermes кештеріндегі соңғы 15 минуттағы ең жаңа аудио/видео алынады.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf

logger = logging.getLogger("aidos.voice_clone")

VOICE_DIR = Path("~/.aidos/voice").expanduser()
SR = 24000
_MEDIA_EXT = {".ogg", ".oga", ".opus", ".mp3", ".wav", ".m4a", ".aac", ".flac", ".webm",
              ".mp4", ".mov", ".mkv", ".avi"}
_TRANSLIT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюяәғқңөұүһі",
                     ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p",
                      "r", "s", "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya",
                      "a", "g", "q", "n", "o", "u", "u", "h", "i"]))


def _ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    tools = Path(os.getenv("LOCALAPPDATA", "")) / "hermes" / "tools"
    hits = sorted(tools.glob("ffmpeg-*/bin/ffmpeg.exe"))
    return str(hits[-1]) if hits else None


def voice_id(title: str) -> str:
    s = "".join(_TRANSLIT.get(ch, ch) for ch in title.strip().lower())
    return re.sub(r"[^a-z0-9]+", "", s) or f"voice{int(time.time())}"


def find_recent_media(max_age_s: int = 900) -> Path | None:
    """Hermes кештерінен (Telegram файлдары) ең жаңа аудио/видео."""
    roots = [Path(os.getenv("LOCALAPPDATA", "")) / "hermes", Path(tempfile.gettempdir())]
    now, best = time.time(), None
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            try:
                if (p.suffix.lower() not in _MEDIA_EXT or "tts_reply" in p.name
                        or any(part in ("tools", "hermes-agent", "pnpm", "uv") for part in p.parts)
                        or now - p.stat().st_mtime > max_age_s or not p.is_file()):
                    continue
            except OSError:
                continue
            if best is None or p.stat().st_mtime > best.stat().st_mtime:
                best = p
    return best


def _load(path: Path) -> np.ndarray:
    ff = _ffmpeg()
    if ff:
        raw = subprocess.run([ff, "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                             capture_output=True, check=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    import librosa
    a, sr = sf.read(str(path))
    a = a.mean(1) if a.ndim > 1 else a
    return librosa.resample(a.astype(np.float32), orig_sr=sr, target_sr=SR)


def _best_clip(a: np.ndarray) -> tuple[np.ndarray, float, float]:
    import noisereduce as nr

    hop = int(0.05 * SR)
    frames = lambda x: np.array([np.sqrt(np.mean(x[i:i + hop] ** 2)) for i in range(0, len(x) - hop, hop)])
    rms = frames(a)
    quiet_idx = np.where(rms <= np.percentile(rms, 15))[0]
    quiet = np.concatenate([a[i * hop:(i + 1) * hop] for i in quiet_idx]) if len(quiet_idx) else a[:hop]
    clean = nr.reduce_noise(y=a, sr=SR, y_noise=quiet, prop_decrease=0.8, stationary=True)
    r2 = frames(clean)
    silent = r2 < np.percentile(r2, 25) * 2.5
    pauses = [0] + [i for i in range(3, len(silent)) if silent[i - 3:i + 1].all()] + [len(silent)]
    best = None
    for s in pauses:
        for e in pauses:
            if 5 <= (e - s) * 0.05 <= 10:
                score = (~silent[s:e]).mean()
                if best is None or score > best[0]:
                    best = (score, s, e)
    _, s, e = best or (0, 0, min(len(silent), int(10 / 0.05)))
    clip = clean[s * hop:e * hop].copy()
    fade = int(0.03 * SR)
    clip[:fade] *= np.linspace(0, 1, fade)
    clip[-fade:] *= np.linspace(1, 0, fade)
    return clip / max(float(np.abs(clip).max()), 1e-6) * 0.9, s * 0.05, e * 0.05


def clone(title: str, path: str | None = None) -> dict:
    """Дауысты қосу. Қайтарады: {id, title, seconds, source} немесе ValueError."""
    src = Path(path) if path else find_recent_media()
    if src is None or not src.exists():
        raise ValueError("Соңғы 15 минутта аудио/видео файл табылмады")
    audio = _load(src)
    if len(audio) < SR * 2:
        raise ValueError("Жазба тым қысқа (2 секундтан аз)")
    clip, start, end = _best_clip(audio)
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    from aidos.core.tts_server import resolve_voice, voice_names

    existing = resolve_voice(title)  # «Асета», «Чину» → бар дауысты ауыстырамыз
    if existing and existing != "aidos":
        vid, title = existing, voice_names().get(existing, title)
    else:
        vid = voice_id(title)
    target = VOICE_DIR / f"{vid}_ref.wav"
    if target.exists():  # бар дауысты ауыстыру — алдыңғысын .bak ретінде сақтаймыз
        shutil.copy2(target, target.with_suffix(".wav.bak"))
    sf.write(target, clip, SR)
    (VOICE_DIR / f"{vid}_ref.pt").unlink(missing_ok=True)
    names_file = VOICE_DIR / "names.json"
    try:
        names = json.loads(names_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        names = {}
    names[vid] = title.strip()
    names_file.write_text(json.dumps(names, ensure_ascii=False, indent=1), encoding="utf-8")
    logger.info("Дауыс қосылды: %s (%s) ← %s [%.1f–%.1f с]", title, vid, src, start, end)
    return {"id": vid, "title": title.strip(), "seconds": round(len(clip) / SR, 1),
            "source": str(src), "source_seconds": round(len(audio) / SR, 1)}
