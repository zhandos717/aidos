"""Windows автоіске қосу — Startup қалтасындағы .vbs (консольсіз, трейге іске қосылады)."""

import os
import sys
from pathlib import Path

_STARTUP = Path(os.getenv("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
_LINK = _STARTUP / "Aidos.vbs"
_ROOT = Path(__file__).resolve().parents[3]


def is_enabled() -> bool:
    return _LINK.exists()


def set_enabled(enabled: bool) -> None:
    if sys.platform != "win32":
        return
    if not enabled:
        _LINK.unlink(missing_ok=True)
        return
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    _STARTUP.mkdir(parents=True, exist_ok=True)
    _LINK.write_text(
        'Set sh = CreateObject("WScript.Shell")\r\n'
        f'sh.CurrentDirectory = "{_ROOT}"\r\n'
        f'sh.Run """{exe}"" -m aidos.main --ui --tray", 0, False\r\n',
        encoding="utf-8",
    )
