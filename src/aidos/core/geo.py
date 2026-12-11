"""IP бойынша қаланы анықтау (HTTPS, тегін, кілтсіз).

Негізгі — ipwho.is, резерв — ipapi.co. Екеуі де HTTPS арқылы.
"""

import logging
import threading

import requests

logger = logging.getLogger("aidos.geo")

_lock = threading.Lock()
_cached: str | None = None
_tried = False


def _ipwho() -> str | None:
    data = requests.get("https://ipwho.is/", params={"fields": "success,city", "lang": "ru"}, timeout=5).json()
    return data.get("city") if data.get("success") else None


def _ipapi() -> str | None:
    data = requests.get("https://ipapi.co/json/", timeout=5, headers={"User-Agent": "aidos"}).json()
    return None if data.get("error") else data.get("city")


def detect_city() -> str | None:
    """Қаланы IP бойынша анықтайды. Нәтиже процесс бойы кэштеледі; сәтсіз болса — None."""
    global _cached, _tried
    with _lock:
        if _tried:
            return _cached
        _tried = True
        for source in (_ipwho, _ipapi):
            try:
                city = source()
            except Exception as exc:
                logger.warning("Геолокация (%s) қатесі: %s", source.__name__, exc)
                continue
            if city:
                _cached = city
                logger.info("IP бойынша қала (%s): %s", source.__name__, city)
                break
        return _cached
