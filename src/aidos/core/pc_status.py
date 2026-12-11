"""ДК күйі туралы есеп (CPU, RAM, дискілер, GPU, батарея, uptime)."""

import datetime as dt
import platform
import shutil
import subprocess

import psutil


def _gb(n: float) -> str:
    return f"{n / 1024**3:.1f} ГБ"


def _gpu() -> list[str]:
    if not shutil.which("nvidia-smi"):
        return []
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        return []
    lines = []
    for row in out.splitlines():
        name, util, used, total, temp = [x.strip() for x in row.split(",")]
        lines.append(f"🎮 {name}: {util}% · {used}/{total} МБ · {temp}°C")
    return lines


_last_net: tuple[float, int, int] | None = None


def get_pc_metrics() -> dict:
    """UI үшін жылдам метрикалар (блоктамайды)."""
    import os
    import time

    global _last_net
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(os.path.abspath(os.sep))
    net = psutil.net_io_counters()
    now = time.monotonic()
    down = up = 0.0
    if _last_net:
        dt_s = max(now - _last_net[0], 1e-3)
        down = (net.bytes_recv - _last_net[1]) / dt_s
        up = (net.bytes_sent - _last_net[2]) / dt_s
    _last_net = (now, net.bytes_recv, net.bytes_sent)
    gpu = _gpu_metrics(now)
    bat = psutil.sensors_battery()
    return {
        "cpu": psutil.cpu_percent(interval=None),
        "ram": vm.percent,
        "ramUsed": round(vm.used / 1024**3, 1),
        "ramTotal": round(vm.total / 1024**3, 1),
        "disk": disk.percent,
        "down": down,
        "up": up,
        "gpu": gpu,
        "battery": round(bat.percent) if bat else None,
        "boot": psutil.boot_time(),
    }


_GPU_TTL = 8.0  # nvidia-smi әр шақыруы ~100 мс және жаңа процесс — жиі сұрамаймыз
_gpu_cache: tuple[float, dict | None] | None = None
_has_smi = shutil.which("nvidia-smi") is not None
psutil.cpu_percent(interval=None)  # бірінші өлшеу әрқашан 0 қайтарады — алдын ала "ысытамыз"


def _gpu_metrics(now: float) -> dict | None:
    global _gpu_cache
    if not _has_smi:
        return None
    if _gpu_cache and now - _gpu_cache[0] < _GPU_TTL:
        return _gpu_cache[1]
    gpu = None
    try:
        row = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip().splitlines()[0]
        util, temp = (float(x) for x in row.split(","))
        gpu = {"util": util, "temp": temp}
    except Exception:
        gpu = None
    _gpu_cache = (now, gpu)
    return gpu


def get_pc_status() -> str:
    boot = dt.datetime.fromtimestamp(psutil.boot_time())
    up = dt.datetime.now() - boot
    vm = psutil.virtual_memory()
    lines = [
        f"🖥 {platform.node()} · {platform.system()} {platform.release()}",
        f"⏱ Uptime: {up.days}д {up.seconds // 3600}ч {up.seconds % 3600 // 60}м",
        f"⚙️ CPU: {psutil.cpu_percent(interval=1)}% ({psutil.cpu_count()} ядер)",
        f"🧠 RAM: {vm.percent}% · {_gb(vm.used)} / {_gb(vm.total)}",
    ]
    for p in psutil.disk_partitions():
        try:
            u = psutil.disk_usage(p.mountpoint)
        except (PermissionError, OSError):
            continue
        lines.append(f"💾 {p.device} {u.percent}% · бос {_gb(u.free)} / {_gb(u.total)}")
    lines += _gpu()
    bat = psutil.sensors_battery()
    if bat:
        lines.append(f"🔋 {bat.percent:.0f}%{' (зарядталуда)' if bat.power_plugged else ''}")
    top = sorted(psutil.process_iter(["name", "memory_info"]),
                 key=lambda p: p.info["memory_info"].rss if p.info["memory_info"] else 0,
                 reverse=True)[:5]
    lines.append("📊 Топ RAM: " + ", ".join(
        f"{p.info['name']} {_gb(p.info['memory_info'].rss)}" for p in top if p.info["memory_info"]))
    return "\n".join(lines)
