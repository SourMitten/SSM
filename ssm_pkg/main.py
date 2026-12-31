#!/usr/bin/env python3
# SSM 1.3.7 candidate (UniAsteria)
# Run:  pip install textual psutil rich py-cpuinfo
#       python ssm-1.3.7-candidate.py
# Optional: nvidia-ml-py for GPU/VRAM readings on Nvidia cards.
# Keys: click a process row (or Up/Down) to select it, k = kill the
#       selected process, Esc = clear selection, n = native speedtest
#       (Cloudflare, stdlib only, no speedtest-cli), f = freeze,
#       q / Ctrl+C = quit. Mouse needs a mouse-capable terminal
#       (Windows Terminal and most Linux terminals qualify).
# Self-test (gauge + small speedtest, no UI):
#       python ssm-1.3.7-candidate.py --selftest
import psutil
import time
import shutil
import math
import socket
import threading
import platform
import subprocess
import urllib.request
import urllib.error
import urllib.parse
import http.client
import ssl
import os
import json
from datetime import timedelta
from rich.console import Console
from rich.table import Table
from rich.progress import Progress, BarColumn, TextColumn, SpinnerColumn
from rich.live import Live
from rich.panel import Panel
from rich.layout import Layout
from rich.text import Text
from rich.style import Style
from rich import box
from rich.console import Group
from collections import deque
import sys

# nvidia-ml-py provides the pynvml module. The old standalone pynvml
# package prints a deprecation warning on import, so silence warnings
# here rather than letting one splash across the monitor on startup.
import warnings
try:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        import pynvml
    NVML_AVAILABLE = True
except ImportError:
    NVML_AVAILABLE = False

# Added py-cpuinfo
from cpuinfo import get_cpu_info

console = Console()
kill_requested = False
freeze = False

# Initialize NVML if available
if NVML_AVAILABLE:
    try:
        pynvml.nvmlInit()
    except pynvml.NVMLError:
        NVML_AVAILABLE = False

# ---------------- Key Listener ----------------
# Key reading straight from the terminal, no keyboard library.
# That library needs root on Linux (it hooks /dev/input); reading
# stdin works the same on Windows and Linux with no permissions.
_keys_paused = False
_termios_old = None

def _set_terminal_raw(raw):
    global _termios_old
    if platform.system() == "Windows" or not sys.stdin.isatty():
        return
    import termios, tty
    fd = sys.stdin.fileno()
    if raw:
        _termios_old = termios.tcgetattr(fd)
        tty.setcbreak(fd)
    elif _termios_old is not None:
        termios.tcsetattr(fd, termios.TCSADRAIN, _termios_old)
        _termios_old = None

def _read_key():
    if platform.system() == "Windows":
        import msvcrt
        while not msvcrt.kbhit():
            if _keys_paused:
                return None
            time.sleep(0.01)
        return msvcrt.getwch().lower()
    import select
    while True:
        if _keys_paused:
            return None
        ready, _, _ = select.select([sys.stdin], [], [], 0.1)
        if ready:
            return sys.stdin.read(1).lower()

def listen_for_keys():
    global kill_requested, freeze
    _set_terminal_raw(True)
    while True:
        try:
            key = _read_key()
        except Exception:
            time.sleep(0.2)
            continue
        if key is None:
            time.sleep(0.1)
            continue
        if key == "k":
            kill_requested = True
        elif key == "f":
            freeze = not freeze

# ---------------- Helper Functions ----------------
def get_color(value: float) -> str:
    if value < 50:
        return "green"
    elif value < 80:
        return "yellow"
    else:
        return "red"

def format_speed(bps: float) -> str:
    if bps >= 1_000_000:
        return f"{bps / 1_000_000:.1f} Mbps"
    if bps >= 1_000:
        return f"{bps / 1_000:.0f} Kbps"
    return f"{bps:.0f} bps"

def format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n:.0f} B"
        n /= 1024

def get_gpu_info():
    """Detects GPU name and usage across NVIDIA, AMD, Intel, and macOS."""
    gpu_name = "No GPU"
    gpu_usage = 0.0
    
    # 1. Try NVIDIA via pynvml first
    if NVML_AVAILABLE:
        try:
            device_count = pynvml.nvmlDeviceGetCount()
            if device_count > 0:
                handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                name = pynvml.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):
                    name = name.decode('utf-8')
                gpu_name = name
                util = pynvml.nvmlDeviceGetUtilizationRates(handle)
                gpu_usage = util.gpu
                return gpu_name, gpu_usage
        except Exception:
            pass # Fall back to other methods if pynvml fails

    # 2. Fallback for AMD / Intel / Other GPUs (Name detection)
    system_os = platform.system()
    try:
        if system_os == "Windows":
            # Try modern PowerShell first (wmic is deprecated in newer Windows 11)
            try:
                result = subprocess.run(
                    ["powershell", "-Command", "Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name"],
                    capture_output=True, text=True, check=True, timeout=3
                )
                lines = [line.strip() for line in result.stdout.split('\n') if line.strip()]
                if lines:
                    gpu_name = ", ".join(lines)
            except Exception:
                # Fallback to wmic
                result = subprocess.run(
                    ["wmic", "path", "win32_VideoController", "get", "name"],
                    capture_output=True, text=True, check=True, timeout=3
                )
                lines = [line.strip() for line in result.stdout.split('\n') if line.strip() and line.strip().lower() != "name"]
                if lines:
                    gpu_name = ", ".join(lines)
                    
        elif system_os == "Linux":
            result = subprocess.run(
                ["lspci", "-nn"], capture_output=True, text=True, check=True, timeout=3
            )
            gpu_lines = [line for line in result.stdout.split('\n') if 'VGA compatible controller' in line or '3D controller' in line or 'Display controller' in line]
            if gpu_lines:
                names = []
                for line in gpu_lines:
                    parts = line.split(': ', 1)
                    if len(parts) > 1:
                        names.append(parts[1].strip())
                    else:
                        names.append(line.strip())
                gpu_name = ", ".join(names)
            
            # Bonus: Try to get AMD GPU usage on Linux via sysfs
            if "AMD" in gpu_name.upper() or "ADVANCED MICRO DEVICES" in gpu_name.upper():
                try:
                    with open("/sys/class/drm/card0/device/gpu_busy_percent", "r") as f:
                        gpu_usage = float(f.read().strip())
                except Exception:
                    pass # Silently fail if permissions or file doesn't exist
                    
        elif system_os == "Darwin": # macOS
            result = subprocess.run(
                ["system_profiler", "SPDisplaysDataType"], capture_output=True, text=True, check=True, timeout=3
            )
            for line in result.stdout.split('\n'):
                if "Chipset Model:" in line:
                    gpu_name = line.split(":", 1)[1].strip()
                    break
    except Exception:
        pass # Keep default "No GPU" if all OS-specific checks fail

    return gpu_name, gpu_usage

# Static facts about the machine never change while SSM runs, but some
# of them are expensive to ask for. get_cpu_info() in particular probes
# the CPU from scratch and can take a second or more, and the GPU name
# fallback shells out to PowerShell/lspci. Asking for those on every
# frame is what made SSM feel like it updated every few seconds, so
# they are fetched once at startup and cached.
_static_info = None

def _cpu_name():
    # py-cpuinfo probes the CPU by launching a copy of the current
    # program. Inside a PyInstaller exe that means SSM launches
    # itself, which launches itself, forever, pinning the CPU on a
    # blank screen. So in the packaged build, read the name from
    # the OS instead: registry on Windows, /proc/cpuinfo on Linux.
    if getattr(sys, "frozen", False):
        try:
            if platform.system() == "Windows":
                import winreg
                key = winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
                return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except Exception:
            pass
        return platform.processor() or "Unknown CPU"
    try:
        return get_cpu_info().get('brand_raw', 'Unknown CPU')
    except Exception:
        return 'Unknown CPU'

def get_static_info():
    global _static_info
    if _static_info is None:
        cpu_name = _cpu_name()
        gpu_name, _ = get_gpu_info()
        _static_info = {
            "hostname": socket.gethostname(),
            "cpu_name": cpu_name,
            "gpu_name": gpu_name,
            "mem_total": psutil.virtual_memory().total,
            "boot_time": psutil.boot_time(),
            "physical_cores": psutil.cpu_count(logical=False) or psutil.cpu_count(logical=True) or 1,
        }
    return _static_info

_gpu_cache = {"value": (0.0, 0.0, 0, 0), "at": 0.0}

def get_gpu_usage():
    """(usage %, VRAM %, VRAM used bytes, VRAM total bytes), cached 0.5s."""
    now = time.monotonic()
    if now - _gpu_cache["at"] < 0.5:
        return _gpu_cache["value"]
    value = _get_gpu_usage_uncached()
    _gpu_cache["value"] = value
    _gpu_cache["at"] = now
    return value

def _get_gpu_usage_uncached():
    if NVML_AVAILABLE:
        try:
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            usage = pynvml.nvmlDeviceGetUtilizationRates(handle).gpu
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            vram_pct = mem.used / mem.total * 100 if mem.total else 0.0
            return usage, vram_pct, mem.used, mem.total
        except Exception:
            pass
    if platform.system() == "Linux":
        try:
            with open("/sys/class/drm/card0/device/gpu_busy_percent", "r") as f:
                return float(f.read().strip()), 0.0, 0, 0
        except Exception:
            pass
    return 0.0, 0.0, 0, 0

# Live network throughput, native on Windows and Linux through
# psutil's interface counters. Rates are measured over half-second
# windows and lightly smoothed so the numbers read steady instead
# of flickering every frame.
_net_state = {"at": 0.0, "recv": None, "sent": None,
              "down_bps": 0.0, "up_bps": 0.0,
              "start_recv": None, "start_sent": None}

def get_network_rates():
    now = time.monotonic()
    try:
        counters = psutil.net_io_counters()
    except Exception:
        counters = None
    if counters is None:
        return 0.0, 0.0, 0, 0
    if _net_state["recv"] is None:
        _net_state.update(at=now, recv=counters.bytes_recv,
                          sent=counters.bytes_sent,
                          start_recv=counters.bytes_recv,
                          start_sent=counters.bytes_sent)
    elif now - _net_state["at"] >= 0.5:
        elapsed = now - _net_state["at"]
        down = max(0, counters.bytes_recv - _net_state["recv"]) * 8 / elapsed
        up = max(0, counters.bytes_sent - _net_state["sent"]) * 8 / elapsed
        # Smooth: mostly the new reading, a little of the old.
        _net_state["down_bps"] = down * 0.65 + _net_state["down_bps"] * 0.35
        _net_state["up_bps"] = up * 0.65 + _net_state["up_bps"] * 0.35
        _net_state.update(at=now, recv=counters.bytes_recv,
                          sent=counters.bytes_sent)
    session_down = max(0, counters.bytes_recv - _net_state["start_recv"])
    session_up = max(0, counters.bytes_sent - _net_state["start_sent"])
    return _net_state["down_bps"], _net_state["up_bps"], session_down, session_up

def get_system_stats():
    # Everything in here is a cheap counter read, safe to call many
    # times a second for a real-time feel.
    static = get_static_info()
    uptime_seconds = int(time.time() - static["boot_time"])
    # Per-thread load, averaged into physical cores for the Core
    # Districts panel: an 8-core/16-thread chip shows 8 districts,
    # a 4-core shows 4. Scales to whatever machine SSM runs on.
    threads = psutil.cpu_percent(interval=None, percpu=True)
    cores = static["physical_cores"]
    per_core = []
    if threads and cores and len(threads) >= cores:
        per = len(threads) / cores
        for c in range(cores):
            chunk = threads[int(c * per):int((c + 1) * per)] or [0.0]
            per_core.append(sum(chunk) / len(chunk))
    else:
        per_core = threads or [0.0]
    gpu_usage, vram_pct, vram_used, vram_total = get_gpu_usage()
    net_down, net_up, session_down, session_up = get_network_rates()
    return {
        "cpu": sum(threads) / len(threads) if threads else 0.0,
        "per_core": per_core,
        "mem_used": psutil.virtual_memory().percent,
        "mem_total": static["mem_total"],
        "disk_used": psutil.disk_usage('/').percent,
        "uptime": str(timedelta(seconds=uptime_seconds)).split('.')[0],
        "hostname": static["hostname"],
        "cpu_name": static["cpu_name"],
        "gpu_name": static["gpu_name"],
        "gpu_usage": gpu_usage,
        "vram_pct": vram_pct,
        "vram_used": vram_used,
        "vram_total": vram_total,
        "net_down_bps": net_down,
        "net_up_bps": net_up,
        "session_down": session_down,
        "session_up": session_up,
    }

# Task Manager shows an application's friendly name ("Python 3.14"),
# not the executable name ("python.exe"). On Windows that friendly
# name is the FileDescription in the exe's version resource. On Linux
# there is no version resource; the closest equivalents are the
# executable name and, for interpreters, the script being run. Either
# way the answer never changes for a given exe, so it is cached by
# path and only ever looked up for the ten rows on screen.
_friendly_name_cache = {}

def _windows_file_description(exe_path):
    """Read FileDescription/ProductName from an exe's version resource
    through the Windows version API. No extra dependency needed."""
    import ctypes
    from ctypes import wintypes
    version = ctypes.windll.version
    size = version.GetFileVersionInfoSizeW(exe_path, None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(exe_path, 0, size, buffer):
        return None
    # The translation block says which language/codepage the strings
    # are stored under; without it the string lookup usually fails.
    translations = ctypes.c_void_p()
    length = wintypes.UINT()
    if not version.VerQueryValueW(buffer, "\\VarFileInfo\\Translation",
                                   ctypes.byref(translations), ctypes.byref(length)):
        return None
    lang, codepage = ctypes.cast(translations, ctypes.POINTER(wintypes.WORD * 2)).contents
    for field in ("FileDescription", "ProductName"):
        sub_block = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\{field}"
        value = ctypes.c_wchar_p()
        if version.VerQueryValueW(buffer, sub_block,
                                   ctypes.byref(value), ctypes.byref(length)) and value.value:
            return value.value.strip()
    return None

def get_friendly_name(proc, fallback_name):
    try:
        exe_path = proc.exe()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return fallback_name
    if not exe_path:
        return fallback_name
    if exe_path in _friendly_name_cache:
        return _friendly_name_cache[exe_path]
    friendly = None
    if platform.system() == "Windows":
        try:
            friendly = _windows_file_description(exe_path)
        except Exception:
            friendly = None
    else:
        # Linux: an interpreter's friendly name is the script it is
        # running; anything else is just its executable name.
        import os
        base = os.path.basename(exe_path)
        if base.startswith(("python", "node", "ruby", "perl", "java")):
            try:
                cmdline = proc.cmdline()
                script = next((a for a in cmdline[1:] if not a.startswith("-")), None)
                if script:
                    friendly = f"{base} ({os.path.basename(script)})"
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        friendly = friendly or base
    friendly = friendly or fallback_name
    _friendly_name_cache[exe_path] = friendly
    return friendly

# psutil measures a process's CPU % against the last time that same
# Process object was asked, and the value is per-core: a process using
# every core on a 12-thread CPU can report 1200%. Task Manager instead
# shows a share of the whole CPU, so SSM keeps the Process objects
# around between frames and divides by the logical core count.
_process_cache = {}

def get_top_processes(limit=10, include_pid=None):
    # On Windows, asking every process for its name and create_time on
    # every scan is the expensive part, and it is what made updates
    # stutter. Names never change, so they are cached with the Process
    # object; a scan only asks each process for its CPU time.
    cpu_count = psutil.cpu_count(logical=True) or 1
    procs = []
    seen = set()
    for p in psutil.process_iter(['pid']):
        try:
            pid = p.info['pid']
            if pid == 0:
                continue
            entry = _process_cache.get(pid)
            if entry is None:
                name = p.name()
                # The Windows System Idle Process is not a real
                # process; it accounts for unused CPU time, so it
                # always looks busiest. Task Manager hides it.
                if name and name.lower() == 'system idle process':
                    continue
                entry = {"proc": p, "name": name, "friendly": None,
                         "create_time": p.create_time()}
                _process_cache[pid] = entry
                p.cpu_percent(interval=None)  # prime the measurement
                cpu_percent = 0.0
            else:
                proc = entry["proc"]
                if proc.create_time() != entry["create_time"]:
                    # PID was recycled by a different process.
                    del _process_cache[pid]
                    continue
                cpu_percent = proc.cpu_percent(interval=None) / cpu_count
            seen.add(pid)
            procs.append({
                'pid': pid,
                'name': entry["name"],
                'cpu_percent': min(cpu_percent, 100.0),
                '_entry': entry,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    for pid in list(_process_cache):
        if pid not in seen:
            del _process_cache[pid]
    procs = sorted(procs, key=lambda p: p['cpu_percent'], reverse=True)
    for rank, proc in enumerate(procs, 1):
        proc['rank'] = rank
    top = procs[:limit]
    if include_pid is not None and all(p['pid'] != include_pid for p in top):
        # The selected process dropped out of the top 10. Keep its
        # row attached so the highlight can follow it and it stays
        # visible (and killable) until the user picks another row.
        for proc in procs[limit:]:
            if proc['pid'] == include_pid:
                top.append(proc)
                break
    procs = top
    # memory_percent() and the friendly-name lookup are syscalls.
    # Only the ten rows on screen need them, and the friendly name is
    # cached per process after the first sighting.
    for p in procs:
        entry = p['_entry']
        try:
            p['memory_percent'] = entry["proc"].memory_percent()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            p['memory_percent'] = 0.0
        if entry["friendly"] is None:
            entry["friendly"] = get_friendly_name(entry["proc"], p['name'])
        p['name'] = entry["friendly"]
        del p['_entry']
    return procs

# ---------------- Layout ----------------
def create_layout():
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=4),
        Layout(name="bottom"),
        Layout(name="bars", size=10)
    )
    layout["bottom"].split_row(
        Layout(name="left", ratio=55),
        Layout(name="right", ratio=45)
    )
    # Asymmetric left column: Disk Preview up top, Processes below.
    # 38/62 instead of 35/65 so Disk Preview keeps its fifth row
    # after ratio rounding (35% of 28 rows rounds down to 9).
    layout["left"].split_column(
        Layout(name="disk_preview", ratio=42),
        Layout(name="processes", ratio=58)
    )
    layout["right"].split_column(
        Layout(name="reserved", ratio=64),
        Layout(name="network", ratio=36)
    )
    return layout

# ---------------- UniNyx theme ----------------
# Deep blue and purple night palette, one hue per metric, rounded
# panels, and a sparkline history trailing each bar so the screen
# feels alive between frames instead of flat.
THEME = {
    "border": "#6366f1",
    "header": "#e0e7ff",
    "sub": "#a5b4fc",
    "dim": "#94a3b8",
    "cpu": "#7dd3fc",
    "mem": "#c084fc",
    "disk": "#f0abfc",
    "gpu": "#818cf8",
}

_history = {key: deque(maxlen=240) for key in ("cpu", "mem", "gpu", "vram", "net_down", "net_up")}
_history_last_sample = 0.0

def _sample_history(stats):
    # Sample every frame (10x a second) so the history reacts to
    # change immediately; 90 points is about 9 seconds of history.
    global _history_last_sample
    now = time.monotonic()
    if now - _history_last_sample < 0.09:
        return
    _history_last_sample = now
    _history["cpu"].append(stats["cpu"])
    _history["mem"].append(stats["mem_used"])
    _history["gpu"].append(stats["gpu_usage"])
    _history["vram"].append(stats["vram_pct"])
    _history["net_down"].append(stats["net_down_bps"])
    _history["net_up"].append(stats["net_up_bps"])

def _sparkline(values):
    chars = "▁▂▃▄▅▆▇█"
    return "".join(chars[max(0, min(7, int(v / 100 * 8)))] for v in values)

def _bar_text(pct, width=34):
    # Eighth-block partials give sub-character resolution: at width
    # 34 a whole block is ~2.9%, an eighth is ~0.37%, so even small
    # changes visibly move the bar edge.
    eighths = int(round(max(0, min(100, pct)) / 100 * width * 8))
    full, rem = divmod(eighths, 8)
    partial = " ▏▎▍▌▋▊▉"[rem] if rem else ""
    used = full + (1 if rem else 0)
    return "█" * full + partial + "░" * (width - used)

def build_bars(stats):
    _sample_history(stats)
    mem_total_gb = stats["mem_total"] / (1024 ** 3)
    if stats["vram_total"]:
        vram_sub = (f"{stats['vram_used'] / (1024 ** 3):.1f} / "
                    f"{stats['vram_total'] / (1024 ** 3):.1f} GB VRAM")
    else:
        vram_sub = "VRAM not reported by this GPU"
    rows = [
        ("CPU", stats["cpu"], THEME["cpu"], stats["cpu_name"], _history["cpu"]),
        ("Memory", stats["mem_used"], THEME["mem"], f"{mem_total_gb:.1f} GB Total RAM", _history["mem"]),
        ("GPU", stats["gpu_usage"], THEME["gpu"], stats["gpu_name"], _history["gpu"]),
        ("VRAM", stats["vram_pct"], THEME["gpu"], vram_sub, _history["vram"]),
    ]
    cols = shutil.get_terminal_size().columns
    bar_width = max(34, min(56, cols // 3))
    lines = []
    for label, pct, color, sub, history in rows:
        line = Text()
        line.append(f"{label:<7}", style=f"bold {color}")
        line.append(_bar_text(pct, width=bar_width), style=color)
        line.append(f" {pct:>5.1f}%  ", style=f"bold {color}")
        spark_width = max(10, cols - bar_width - 28)
        line.append(_sparkline(list(history)[-spark_width:]), style=f"dim {color}")
        lines.append(line)
        lines.append(Text(f"       {sub}", style=f"dim {THEME['dim']}"))
    return Panel(Group(*lines), border_style=THEME["border"], box=box.ROUNDED)

def _gauge_lines(bps, color, width=25, height=5):
    """An Ookla-style semicircular meter, drawn in terminal cells.

    The dial and needle are plotted on a quadrant-block dot grid (2x2 dots
    per character cell) instead of whole characters, so the needle
    stays a continuous line at shallow angles instead of breaking
    into separated diagonal strokes with holes between them.

    The scale is logarithmic with extra room at the low end:
    10 Kbps already moves the needle ~6% of the dial, 0.1 Mbps
    sits near 21%, 1 Mbps at 40%, 10 at 60%, 100 at 80%, and
    1000 Mbps pins the right edge, so idle Kbps chatter visibly
    twitches while a gigabit download still lands near the end.
    Returns `height` Rich Text lines, `width` cells each.
    """
    mbps = bps / 1_000_000
    frac = max(0.0, min(1.0, math.log10(mbps * 100 + 1) / 5))
    # Dot-space geometry: quadrant blocks give 2x2 dots per cell.
    # Cells are about twice as tall as wide, so each dot is a tall
    # rectangle and the vertical radius is compressed to match.
    dw, dh = width * 2, height * 2
    cx, cy = dw // 2, dh - 1
    rx, ry = cx - 1, dh - 2
    # dots[y][x] = priority: 1 dim arc, 2 lit arc, 3 needle/hub.
    dots = [[0] * dw for _ in range(dh)]

    def plot(x, y, priority):
        if 0 <= x < dw and 0 <= y < dh and priority > dots[y][x]:
            dots[y][x] = priority

    def draw_line(x0, y0, x1, y1, priority, thick=False):
        steps = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(steps + 1):
            x = round(x0 + (x1 - x0) * i / steps)
            y = round(y0 + (y1 - y0) * i / steps)
            plot(x, y, priority)
            if thick:
                plot(x - 1, y, priority)

    # Dial arc, lit up to the needle like Ookla's sweep. Plotted
    # two dots thick so it reads as a track, not a dotted line.
    prev = None
    for step in range(241):
        f = step / 240
        angle = math.pi * (1 - f)
        x = round(cx + rx * math.cos(angle))
        y = round(cy - ry * math.sin(angle))
        priority = 2 if f <= frac else 1
        if prev is not None:
            draw_line(prev[0], prev[1], x, y, priority)
        prev = (x, y)
    # Needle from the hub to just inside the arc, slimmed to
    # mostly one dot thick.
    angle = math.pi * (1 - frac)
    draw_line(cx,
              cy,
              round(cx + rx * 0.94 * math.cos(angle)),
              round(cy - ry * 0.94 * math.sin(angle)),
              3, thick=True)
    # Hub.
    for dy in (-1, 0):
        for dx in (-1, 0):
            plot(cx + dx, cy + dy, 3)

    # Quadrant block characters, keyed by which of the cell's four
    # dots are lit: (top-left, top-right, bottom-left, bottom-right).
    quadrants = {
        (0, 0, 0, 0): " ", (1, 0, 0, 0): "▘", (0, 1, 0, 0): "▝",
        (0, 0, 1, 0): "▖", (0, 0, 0, 1): "▗", (1, 1, 0, 0): "▀",
        (0, 0, 1, 1): "▄", (1, 0, 1, 0): "▌", (0, 1, 0, 1): "▐",
        (1, 0, 0, 1): "▚", (0, 1, 1, 0): "▞", (1, 1, 1, 0): "▛",
        (1, 1, 0, 1): "▜", (1, 0, 1, 1): "▙", (0, 1, 1, 1): "▟",
        (1, 1, 1, 1): "█",
    }
    lines = []
    for cell_y in range(height):
        line = Text()
        run, run_style = "", None
        for cell_x in range(width):
            key = tuple(1 if dots[cell_y * 2 + row][cell_x * 2 + col] else 0
                        for row in range(2) for col in range(2))
            priority = max(dots[cell_y * 2 + row][cell_x * 2 + col]
                           for row in range(2) for col in range(2))
            char = quadrants[key]
            style = None
            if priority >= 2:
                style = color
            elif priority == 1:
                style = THEME["dim"]
            if style != run_style and run:
                line.append(run, style=run_style)
                run = ""
            run_style = style
            run += char
        if run:
            line.append(run, style=run_style)
        lines.append(line)
    return lines

def _scale_labels(width):
    """Tick labels placed at their true positions on the rescaled dial."""
    ticks = [(0.0, "0"), (0.1, "0.1"), (10.0, "10"), (1000.0, "1000")]
    chars = [" "] * width
    for mbps, label in ticks:
        frac = max(0.0, min(1.0, math.log10(mbps * 100 + 1) / 5)) if mbps else 0.0
        start = int(round(frac * (width - 1) - len(label) / 2))
        start = max(0, min(width - len(label), start))
        for i, ch in enumerate(label):
            chars[start + i] = ch
    return "".join(chars)

# ---------------- Native speedtest (no speedtest-cli) ----------------
# Parallel HTTPS streams, stdlib only. This measures capacity the
# way Ookla does (saturate the line with several streams and time
# it), unlike the live meters, which show actual current traffic.
#
# Accuracy notes (small transfers with fresh TLS handshakes
# under-read a gigabit line badly, 58/29 vs 891/935):
# - Persistent keep-alive connections per stream (http.client), so
#   there is no TLS handshake between transfers.
# - Huge transfers per request (25 MB down, 8 MB up on Cloudflare)
#   instead of 5 MB / 512 KB, so streams spend their time moving
#   data, not reopening.
# - 12 parallel streams and 1 MB read chunks.
#
# Download tuning (12 streams read 285 down / 848 up on a
# 909/936 line; upload was fine, download was 31% of true):
# - 32 download streams instead of 12: per-stream throughput to
#   Cloudflare appears to cap around 25 Mbps, so filling a gigabit
#   pipe needs many more streams. Upload stays at 12 (848 was good).
# - 4 MB read chunks and 8 MB socket buffers, per-thread byte
#   counters with no lock in the hot loop, so Python/GIL overhead
#   per byte drops sharply.
# - Download measured two ways: bytes the app read, and the NIC
#   counter delta (psutil net_io_counters) over the same window.
#   The NIC number is primary when it is sane vs the app number,
#   since it captures wire throughput even if read loops lag.
# - Download window lengthened to 10 s so 32 streams fully ramp.
# - LibreSpeed fallback servers are latency-probed and the fastest
#   few are used, instead of the first US entries in the list.
# Backend: Cloudflare's speed-test endpoints first; if those refuse
# (they 403 some datacenter IPs), fall back to LibreSpeed.
_speedtest_status = "Press n for speedtest"
_speedtest_running = False
_UA = {"User-Agent": "Mozilla/5.0 (SSM speedtest)"}
# Random-looking payload so nothing in the path can compress it.
_UPLOAD_PAYLOAD = os.urandom(1024 * 1024) * 8          # 8 MB
_UPLOAD_PAYLOAD_LIBRE = os.urandom(1024 * 1024)        # 1 MB (PHP limits)
_libre_cache = {"at": 0.0, "servers": None}

def _open_conn(scheme, host, port):
    # Honor https_proxy (some networks only allow proxied egress);
    # on a normal home connection no proxy is set and this is direct.
    proxy = (os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
             or os.environ.get("all_proxy") or os.environ.get("ALL_PROXY"))
    if scheme == "https" and proxy:
        pp = urllib.parse.urlsplit(proxy if "://" in proxy else "//" + proxy)
        conn = http.client.HTTPSConnection(
            pp.hostname, pp.port or 8080, timeout=20,
            context=ssl.create_default_context())
        conn.set_tunnel(host, port)
    elif scheme == "https":
        conn = http.client.HTTPSConnection(
            host, port, timeout=20, context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(host, port, timeout=20)
    conn.connect()
    try:
        # Big receive buffer helps a single stream fill a fast pipe.
        conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF,
                             8 * 1024 * 1024)
        conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF,
                             8 * 1024 * 1024)
    except OSError:
        pass
    return conn

def _libre_servers():
    """Fastest few US LibreSpeed servers, latency-probed, cached 10 min."""
    now = time.monotonic()
    if _libre_cache["servers"] and now - _libre_cache["at"] < 600:
        return _libre_cache["servers"]
    req = urllib.request.Request(
        "https://librespeed.org/backend-servers/servers.json", headers=_UA)
    with urllib.request.urlopen(req, timeout=10) as resp:
        servers = json.load(resp)
    us = [sv for sv in servers
          if "United States" in sv["name"] or "USA" in sv["name"]]
    candidates = (us or servers)[:16]
    results = []

    def probe(sv):
        base = sv["server"].rstrip("/")
        url = f"{base}/{sv.get('pingURL') or 'empty.php'}"
        parts = urllib.parse.urlsplit(url)
        started = time.monotonic()
        try:
            conn = _open_conn(parts.scheme, parts.hostname,
                              parts.port or (443 if parts.scheme == "https" else 80))
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            conn.request("GET", path, headers=_UA)
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status < 400:
                results.append((time.monotonic() - started, sv))
        except Exception:
            pass

    threads = [threading.Thread(target=probe, args=(sv,), daemon=True)
               for sv in candidates]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=6)
    if not results:
        raise RuntimeError("no LibreSpeed server answered")
    results.sort(key=lambda item: item[0])
    chosen = [sv for _, sv in results[:3]]
    _libre_cache.update(at=now, servers=chosen)
    return chosen

def _speedtest_backend(direction, force_libre=False):
    """Return (label, [(scheme, host, port, path, payload_or_None)])."""
    if not force_libre:
        if direction == "down":
            path = "/__down?bytes=25000000"    # 25 MB per request, reused conn
            payload = None
        else:
            path = "/__up"
            payload = _UPLOAD_PAYLOAD          # 8 MB per POST
        return "Cloudflare", [("https", "speed.cloudflare.com", 443,
                               path, payload)]
    chosen = _libre_servers()
    targets = []
    for sv in chosen:
        base = sv["server"].rstrip("/")
        if direction == "down":
            url = f"{base}/{sv['dlURL']}?ckSize=100"
            payload = None
        else:
            url = f"{base}/{sv['ulURL']}"
            payload = _UPLOAD_PAYLOAD_LIBRE
        parts = urllib.parse.urlsplit(url)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        targets.append((parts.scheme, parts.hostname,
                        parts.port or (443 if parts.scheme == "https" else 80),
                        path, payload))
    # Short label for the status line, e.g. "LibreSpeed New York".
    name = chosen[0]["name"].split(",")[0].split("(")[0].strip()
    return f"LibreSpeed {name}"[:28], targets

def _nic_bytes(direction):
    try:
        c = psutil.net_io_counters()
        return c.bytes_recv if direction == "down" else c.bytes_sent
    except Exception:
        return None

def _transfer(direction, duration=8.0, streams=12, force_libre=False):
    """Run parallel streams for `duration` seconds.

    Returns (Mbps, backend_label, detail). The first 1.5 seconds
    are warm-up (TCP slow start) and are excluded. Connections are
    persistent per stream. Byte counting is per-thread (no lock in
    the hot loop), and the NIC counter delta over the measured
    window is captured alongside the app-read bytes.
    """
    label, targets = _speedtest_backend(direction, force_libre)
    start = time.monotonic()
    deadline = start + duration
    warmup_end = start + min(1.5, duration / 4)
    per_thread = [[0, 0] for _ in range(streams)]  # [total, warmup]
    moved = threading.Event()
    errors = []

    def worker(slot):
        scheme, host, port, path, payload = targets[slot % len(targets)]
        conn = None
        mine = per_thread[slot]
        while time.monotonic() < deadline:
            try:
                if conn is None:
                    conn = _open_conn(scheme, host, port)
                if payload is None:
                    conn.request("GET", path, headers=_UA)
                    resp = conn.getresponse()
                    if resp.status >= 400:
                        raise RuntimeError(f"HTTP {resp.status} from {host}")
                    finished = False
                    while time.monotonic() < deadline:
                        data = resp.read(4 * 1024 * 1024)
                        if not data:
                            finished = True
                            break
                        n = len(data)
                        mine[0] += n
                        if time.monotonic() < warmup_end:
                            mine[1] += n
                        moved.set()
                    if not finished:
                        conn.close()
                        conn = None
                        break
                else:
                    conn.putrequest("POST", path)
                    conn.putheader("User-Agent", _UA["User-Agent"])
                    conn.putheader("Content-Type", "application/octet-stream")
                    conn.putheader("Content-Length", str(len(payload)))
                    conn.endheaders()
                    view = memoryview(payload)
                    for off in range(0, len(payload), 1024 * 1024):
                        chunk = view[off:off + 1024 * 1024]
                        conn.send(chunk)
                        n = len(chunk)
                        mine[0] += n
                        if time.monotonic() < warmup_end:
                            mine[1] += n
                        moved.set()
                        if time.monotonic() >= deadline:
                            break
                    resp = conn.getresponse()
                    if resp.status >= 400:
                        raise RuntimeError(f"HTTP {resp.status} from {host}")
                    resp.read()
                if resp.will_close:
                    conn.close()
                    conn = None
            except Exception as e:
                errors.append(e)
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
                if not moved.is_set():
                    return
                time.sleep(0.1)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    threads = [threading.Thread(target=worker, args=(i,), daemon=True)
               for i in range(streams)]
    for t in threads:
        t.start()
    # NIC snapshots bracketing the measured (post-warmup) window.
    time.sleep(max(0.0, warmup_end - time.monotonic()))
    nic_start = _nic_bytes(direction)
    nic_t0 = time.monotonic()
    time.sleep(max(0.0, deadline - time.monotonic()))
    nic_end = _nic_bytes(direction)
    nic_t1 = time.monotonic()
    for t in threads:
        t.join(timeout=25)
    measured = sum(m[0] - m[1] for m in per_thread)
    measured_time = max(0.1, deadline - warmup_end)
    if measured <= 0:
        raise RuntimeError(str(errors[0]) if errors else "no data transferred")
    app_mbps = measured * 8 / measured_time / 1_000_000
    nic_mbps = None
    if nic_start is not None and nic_end is not None and nic_end >= nic_start:
        nic_mbps = (nic_end - nic_start) * 8 / max(0.1, nic_t1 - nic_t0) / 1_000_000
    # NIC delta is primary when sane vs app bytes (it includes TLS
    # and TCP overhead, so slightly higher is expected; wildly
    # higher means other traffic polluted the window).
    if nic_mbps is not None and 0.8 * app_mbps <= nic_mbps <= 1.6 * app_mbps:
        mbps = nic_mbps
    else:
        mbps = app_mbps
    detail = {"app_mbps": app_mbps, "nic_mbps": nic_mbps,
              "streams": streams}
    return mbps, label, detail

def run_speedtest(duration=8.0, streams=None, on_status=None):
    """Download then upload; returns (down_mbps, up_mbps).

    Download uses 32 streams over a slightly longer window;
    upload keeps 12 streams, which already read close to true.
    """
    down_streams = streams or 32
    up_streams = streams or 12
    def status(msg):
        global _speedtest_status
        _speedtest_status = msg
        if on_status:
            on_status(msg)
    try:
        status("Speedtest: measuring download...")
        try:
            down, down_label, down_detail = _transfer(
                "down", duration + 2.0, down_streams)
        except Exception:
            down, down_label, down_detail = _transfer(
                "down", duration + 2.0, down_streams, force_libre=True)
        status(f"Speedtest: down {down:.0f} Mbps, measuring upload...")
        try:
            up, up_label, up_detail = _transfer("up", duration, up_streams)
        except Exception:
            up, up_label, up_detail = _transfer(
                "up", duration, up_streams, force_libre=True)
        label = down_label if down_label == up_label else (
            f"{down_label}/{up_label}")
        status(f"Speedtest: \u2193 {down:.0f} Mbps  \u2191 {up:.0f} Mbps"
               f"  via {label}  (n to re-run)")
        if on_status:
            for name, d in (("down", down_detail), ("up", up_detail)):
                nic = f"{d['nic_mbps']:.1f}" if d["nic_mbps"] else "n/a"
                on_status(f"  {name}: app-read {d['app_mbps']:.1f} Mbps, "
                          f"NIC counters {nic} Mbps, {d['streams']} streams")
        return down, up
    except Exception as e:
        status(f"Speedtest failed: {e} (offline?)")
        raise

def build_network_panel(stats):
    # Two Ookla-style meters side by side: download and upload,
    # each with its live number under the dial.
    cols = shutil.get_terminal_size().columns
    panel_w = int(cols * 0.45) - 4
    gauge_w = max(19, min(27, (panel_w - 3) // 2))
    if gauge_w % 2 == 0:
        gauge_w -= 1
    down = _gauge_lines(stats["net_down_bps"], THEME["cpu"], width=gauge_w)
    up = _gauge_lines(stats["net_up_bps"], THEME["mem"], width=gauge_w)
    lines = []
    header = Text()
    header.append("↓ DOWNLOAD".center(gauge_w), style=f"bold {THEME['cpu']}")
    header.append("   ")
    header.append("↑ UPLOAD".center(gauge_w), style=f"bold {THEME['mem']}")
    lines.append(header)
    for d_line, u_line in zip(down, up):
        line = Text()
        line.append_text(d_line)
        line.append("   ")
        line.append_text(u_line)
        lines.append(line)
    values = Text()
    values.append(format_speed(stats["net_down_bps"]).center(gauge_w),
                  style=f"bold {THEME['cpu']}")
    values.append("   ")
    values.append(format_speed(stats["net_up_bps"]).center(gauge_w),
                  style=f"bold {THEME['mem']}")
    lines.append(values)
    scale = Text()
    scale.append(_scale_labels(gauge_w), style=f"dim {THEME['dim']}")
    scale.append("   ")
    scale.append(_scale_labels(gauge_w), style=f"dim {THEME['dim']}")
    lines.append(scale)
    lines.append(Text(_speedtest_status.center(gauge_w * 2 + 3),
                      style=f"bold {THEME['sub']}"))
    return Panel(Group(*lines), title="Network · Live",
                 border_style=THEME["border"], box=box.ROUNDED)

def display_processes(top_procs, selected_pid=None):
    # What is actually on screen: the top 10, except that a selected
    # process which has dropped below 10th takes the last visible
    # row (its real rank still shows in the No. column), so the
    # highlight never scrolls away from the user.
    if len(top_procs) <= 10:
        return list(top_procs)
    pinned = [p for p in top_procs[10:] if p["pid"] == selected_pid]
    if pinned:
        return list(top_procs[:9]) + pinned
    return list(top_procs[:10])

def build_process_table(top_procs, selected_pid=None):
    proc_table = Table(expand=True, show_header=True, header_style=f"bold {THEME['cpu']}", box=box.ROUNDED, border_style="#334155")
    proc_table.add_column("No.", justify="right", width=4)
    proc_table.add_column("PID", justify="right", width=7)
    proc_table.add_column("Name", width=24, no_wrap=True, overflow="ellipsis")
    proc_table.add_column("CPU %", justify="right", width=7)
    proc_table.add_column("Mem %", justify="right", width=7)
    for i, p in enumerate(top_procs, 1):
        style = "bold #0f172a on #7dd3fc" if p["pid"] == selected_pid else None
        proc_table.add_row(
            str(p.get("rank", i)),
            str(p["pid"]),
            p["name"][:24] if p["name"] else "N/A",
            f"{p['cpu_percent']:.1f}",
            f"{p['memory_percent']:.1f}",
            style=style
        )
    return proc_table

def build_process_panel(top_procs, selected_pid=None, status=""):
    # Status rides on the panel's bottom border (subtitle) so it
    # costs no rows: the table already fills the panel exactly.
    return Panel(build_process_table(display_processes(top_procs, selected_pid),
                                     selected_pid),
                 title="Processes", subtitle=status or None,
                 subtitle_align="center",
                 border_style=THEME["border"], box=box.ROUNDED)

_disk_preview_cache = {"panel": None, "built_at": 0.0}

def build_disk_preview():
    # Rebuilt in a background thread every 5 seconds (USB drives
    # show up well within 10 seconds, even on a slow laptop
    # as before, so a plugged-in USB drive still shows up), but the
    # render loop never waits on partition enumeration.
    if _disk_preview_cache["panel"] is not None:
        return _disk_preview_cache["panel"]
    return _build_disk_preview_now()

def _build_disk_preview_now():
    now = time.monotonic()
    disks = psutil.disk_partitions(all=False)
    table = Table(expand=True, show_header=True, header_style=f"bold {THEME['disk']}", box=box.ROUNDED, border_style="#334155")
    table.add_column("Device")
    table.add_column("Mountpoint")
    table.add_column("FS Type")
    table.add_column("Used %", justify="right")
    for d in disks:
        try:
            usage = psutil.disk_usage(d.mountpoint)
            table.add_row(d.device, d.mountpoint, d.fstype, f"{usage.percent:.0f}%")
        except PermissionError:
            continue
    panel = Panel(table, title="Disk Preview", border_style=THEME["border"], box=box.ROUNDED)
    _disk_preview_cache["panel"] = panel
    _disk_preview_cache["built_at"] = now
    return panel

def _disk_worker():
    while True:
        try:
            _build_disk_preview_now()
        except Exception:
            pass
        time.sleep(5.0)

# Process scan runs in its own thread at the same twice-a-second
# cadence. It is the expensive part on Windows (hundreds of
# processes), and it used to block the render loop, which is why
# updates stuttered. Now frames only ever do cheap counter reads.
_latest_procs = []
_procs_lock = threading.Lock()
_selected_pid = None  # set by the app; worker keeps this row attached

def _process_worker():
    global _latest_procs
    while True:
        try:
            procs = get_top_processes(include_pid=_selected_pid)
            with _procs_lock:
                _latest_procs = procs
        except Exception:
            pass
        time.sleep(0.5)

def latest_procs():
    with _procs_lock:
        return list(_latest_procs)

# ---------------- Core Districts ----------------
# The itch, scratched: every physical core is a district in a tiny
# civilization living in the computer. Windows light up with that
# core's load and take its heat color. The grid scales with the
# machine: 4 cores show 4 districts, 6 show 6, 8 show 8.
_frame = 0

def _heat_color(pct):
    if pct >= 80:
        return "#f87171"
    if pct >= 50:
        return "#fbbf24"
    return THEME["cpu"]

def build_core_districts(stats, top_procs):
    global _frame
    _frame += 1
    frame = _frame
    per_core = stats.get("per_core") or [stats["cpu"]]
    count = len(per_core)
    size = shutil.get_terminal_size()
    panel_w = max(24, int(size.columns * 0.45) - 4)
    panel_h = max(8, int((size.lines - 12) * 0.65) - 2)
    # Grid shape: as square as the panel allows.
    cols = 1
    while cols * cols < count:
        cols += 1
    if count <= 4:
        cols = 2
    elif count == 6:
        cols = 3
    elif count in (8, 12, 16):
        cols = 4
    rows = (count + cols - 1) // cols
    cell_w = max(9, (panel_w - (cols - 1)) // cols)
    cell_h = max(4, (panel_h - 1 - (rows - 1)) // rows)
    lines = []
    for r in range(rows):
        # Build each district row as text lines side by side.
        district_lines = []
        for c in range(cols):
            idx = r * cols + c
            if idx >= count:
                district_lines.append([" " * cell_w] * cell_h)
                continue
            pct = per_core[idx]
            color = _heat_color(pct)
            inner_w = cell_w - 2
            rows_out = []
            rows_out.append(("╭" + "─" * inner_w + "╮", color))
            label = f"CORE{idx} {pct:.0f}%"
            rows_out.append(("│" + label[:inner_w].ljust(inner_w) + "│", THEME["header"]))
            win_rows = max(1, cell_h - 3)
            for wy in range(win_rows):
                cells = []
                for wx in range(inner_w):
                    if wx % 2 == 1:
                        cells.append((" ", color))
                        continue
                    # Deterministic flicker: a window's lit state
                    # depends on load, its position, and slow time.
                    seed = math.sin(frame * 0.12 + wx * 1.7 + wy * 2.3 + idx * 3.1)
                    lit = seed > 1 - (pct / 100) * 1.9
                    cells.append(("▪" if lit else "·", color if lit else THEME["dim"]))
                rows_out.append(("│", color, cells, "│"))
            rows_out.append(("╰" + "─" * inner_w + "╯", color))
            # Normalize to cell_h lines of (text, color) or mixed.
            district_lines.append(rows_out[:cell_h])
        for li in range(cell_h):
            line = Text()
            for d, district in enumerate(district_lines):
                if d:
                    line.append(" ")
                entry = district[li] if li < len(district) else (" " * cell_w, THEME["dim"])
                if len(entry) == 2:
                    line.append(entry[0], style=entry[1])
                else:
                    line.append(entry[0], style=_heat_color(per_core[min(count - 1, r * cols + d)]))
                    for ch, col in entry[2]:
                        line.append(ch, style=col)
                    line.append(entry[3], style=_heat_color(per_core[min(count - 1, r * cols + d)]))
            lines.append(line)
        if r < rows - 1:
            lines.append(Text(""))
    cpu = stats["cpu"]
    top_name = top_procs[0]["name"] if top_procs else "something"
    if cpu >= 80:
        status = f"oh no, CPU is at {cpu:.0f}% — {top_name} is eating it"
    elif cpu >= 50:
        status = f"the city is busy, CPU {cpu:.0f}% — mostly {top_name}"
    else:
        status = "all quiet in the districts"
    lines.append(Text(status, style=THEME["sub"], justify="center"))
    return Panel(Group(*lines), title="✦ Core Districts", border_style=THEME["border"], box=box.ROUNDED)

# ---------------- Render ----------------
def render_layout(layout, stats, top_procs):
    header_text = Text(
        "✦ SSM — Sour CLI Sys Monitor · UniAsteria",
        style=f"bold {THEME['header']}"
    )
    commands_text = Text(
        f"{stats['hostname']} | Uptime: {stats['uptime']}    "
        "Ctrl+C Exit · Click select · k Kill · Esc Clear · n Speedtest · f Freeze",
        style=THEME["sub"]
    )
    layout["header"].update(Panel(header_text + "\n" + commands_text,
                                   border_style=THEME["border"], box=box.ROUNDED))
    layout["bars"].update(build_bars(stats))
    layout["processes"].update(build_process_panel(top_procs))
    layout["disk_preview"].update(build_disk_preview())
    layout["reserved"].update(build_core_districts(stats, top_procs))
    
    layout["network"].update(build_network_panel(stats))

# ---------------- Kill Process ----------------
def kill_proc_tree(pid):
    # Ask nicely first (terminate), then force-kill whatever is
    # still standing after a short grace period. Returns
    # (ok, message) so the UI can show the result; never prints,
    # which would corrupt the Textual screen.
    if pid in (0, 1) or pid == os.getpid():
        return False, f"Refusing to kill PID {pid}"
    try:
        parent = psutil.Process(pid)
        name = parent.name()
        children = parent.children(recursive=True)
        for proc in children + [parent]:
            try:
                proc.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        def gone(proc):
            # A zombie is dead; its parent just has not reaped it.
            try:
                return (not proc.is_running()
                        or proc.status() == psutil.STATUS_ZOMBIE)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return True
        deadline = time.monotonic() + 2
        alive = [pr for pr in children + [parent] if not gone(pr)]
        while alive and time.monotonic() < deadline:
            time.sleep(0.05)
            alive = [pr for pr in alive if not gone(pr)]
        for proc in alive:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        deadline = time.monotonic() + 2
        while alive and time.monotonic() < deadline:
            time.sleep(0.05)
            alive = [pr for pr in alive if not gone(pr)]
        return True, f"Killed {name} (PID {pid})"
    except psutil.NoSuchProcess:
        return True, f"PID {pid} already gone"
    except psutil.AccessDenied:
        return False, f"No permission to kill PID {pid}"
    except Exception as e:
        return False, f"Error killing PID {pid}: {e}"

def kill_process_prompt(top_procs, live):
    global _keys_paused
    _keys_paused = True
    _set_terminal_raw(False)
    live.stop()
    console.clear()
    console.print("[bold yellow]Kill a process[/bold yellow]")
    for i, p in enumerate(top_procs, 1):
        console.print(f"[cyan]{i}[/cyan]: {p['name']} (PID {p['pid']}) CPU {p['cpu_percent']:.1f}%")
    try:
        console.print()
        choice = int(console.input("[bold white]Enter process number to kill (0 to cancel): [/bold white]"))
        if choice == 0:
            console.print("[yellow]Canceled.[/yellow]")
        else:
            proc = top_procs[choice - 1]
            ok, msg = kill_proc_tree(proc["pid"])
            console.print(f"[{'green' if ok else 'red'}]{msg}[/]")
    except:
        console.print("[red]Invalid selection[/red]")
    finally:
        time.sleep(1)
        _set_terminal_raw(True)
        _keys_paused = False
        live.start()

# ---------------- Main (Textual) ----------------
# Honest framing: this is a Textual App shell (widgets, CSS grid,
# key bindings, timers) rendering the existing Rich panels inside
# Textual Statics. Textual is built on Rich, so the panels carry
# over unchanged; a full widget-by-widget rewrite is a later step.
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

# First process row inside the Processes panel, in widget
# coordinates: panel top border (0), table top border (1),
# column header (2), header rule (3), first data row (4).
_PROC_FIRST_ROW_Y = 4

class ProcessPanel(Static):
    # The Processes panel. Still renders the same Rich table, but
    # a click anywhere on a row selects that process. Textual
    # mouse events work the same on Windows and Linux terminals.
    def on_click(self, event):
        row = event.y - _PROC_FIRST_ROW_Y
        procs = self.app.display_procs
        if 0 <= row < len(procs):
            self.app.select_process(procs[row]["pid"])
            event.stop()

class SSMApp(App):
    CSS = """
    Screen { layout: vertical; }
    #header { height: 4; }
    #middle { height: 1fr; }
    #left { width: 55%; }
    #right { width: 45%; }
    #disk { height: 42%; }
    #procs { height: 58%; }
    #core { height: 64%; }
    #network { height: 36%; }
    #bars { height: 10; }
    Static { overflow: hidden; }
    """
    BINDINGS = [
        ("q", "quit", "Quit"),
        ("ctrl+c", "quit", "Quit"),
        ("f", "freeze", "Freeze"),
        ("n", "speedtest", "Speedtest"),
        ("k", "kill", "Kill selected"),
        ("escape", "deselect", "Clear selection"),
        ("up", "select_prev", "Select previous"),
        ("down", "select_next", "Select next"),
    ]

    def compose(self) -> ComposeResult:
        yield Static(id="header")
        with Horizontal(id="middle"):
            with Vertical(id="left"):
                yield Static(id="disk")
                yield ProcessPanel(id="procs")
            with Vertical(id="right"):
                yield Static(id="core")
                yield Static(id="network")
        yield Static(id="bars")

    def on_mount(self):
        get_static_info()
        psutil.cpu_percent(interval=None)
        get_top_processes()
        threading.Thread(target=_process_worker, daemon=True).start()
        threading.Thread(target=_disk_worker, daemon=True).start()
        self.top_procs = latest_procs() or get_top_processes()
        self.selected_pid = None
        self.proc_status = ""
        self._status_until = 0.0
        self.set_interval(0.1, self.refresh_panels)
        self.refresh_panels()

    @property
    def display_procs(self):
        return display_processes(self.top_procs, self.selected_pid)

    def select_process(self, pid):
        global _selected_pid
        self.selected_pid = pid
        _selected_pid = pid
        name = next((p["name"] for p in self.top_procs
                     if p["pid"] == pid), "")
        self._set_status(f"Selected {name} (PID {pid}) · k kills · Esc clears",
                         seconds=4)
        self._render_procs()

    def _set_status(self, msg, seconds=4):
        self.proc_status = msg
        self._status_until = time.monotonic() + seconds

    def _current_status(self):
        if self.proc_status and time.monotonic() < self._status_until:
            return self.proc_status
        if freeze:
            return "Frozen · f unfreezes"
        if self.selected_pid is not None:
            return f"PID {self.selected_pid} selected · k kills · Esc clears"
        return "Click a process to select it"

    def _render_procs(self):
        self.query_one("#procs", ProcessPanel).update(
            build_process_panel(self.top_procs, self.selected_pid,
                                self._current_status()))

    def refresh_panels(self):
        if freeze:
            return
        self.top_procs = latest_procs() or self.top_procs
        stats = get_system_stats()
        header_text = Text("✦ SSM — Sour CLI Sys Monitor · UniAsteria",
                           style=f"bold {THEME['header']}")
        commands_text = Text(
            f"{stats['hostname']} | Uptime: {stats['uptime']}    "
            "Ctrl+C Exit · Click select · k Kill · Esc Clear · n Speedtest · f Freeze",
            style=THEME["sub"])
        self.query_one("#header", Static).update(
            Panel(header_text + "\n" + commands_text,
                  border_style=THEME["border"], box=box.ROUNDED))
        # If the selected process exited on its own, drop the
        # selection instead of highlighting a ghost. (While frozen
        # refresh_panels never runs, so a frozen selection stays.)
        if (self.selected_pid is not None
                and all(p["pid"] != self.selected_pid
                        for p in self.top_procs)
                and not psutil.pid_exists(self.selected_pid)):
            global _selected_pid
            self._set_status(f"PID {self.selected_pid} exited · selection cleared")
            self.selected_pid = None
            _selected_pid = None
        self.query_one("#disk", Static).update(build_disk_preview())
        self._render_procs()
        self.query_one("#core", Static).update(
            build_core_districts(stats, self.top_procs))
        self.query_one("#network", Static).update(build_network_panel(stats))
        self.query_one("#bars", Static).update(build_bars(stats))

    def action_freeze(self):
        global freeze
        freeze = not freeze
        # Selection still works on the frozen list; redraw the
        # panel so the Frozen status shows even though refresh
        # is paused.
        self._render_procs()

    def action_deselect(self):
        global _selected_pid
        if self.selected_pid is not None:
            self._set_status("Selection cleared", seconds=2)
        self.selected_pid = None
        _selected_pid = None
        self._render_procs()

    def _move_selection(self, delta):
        procs = self.display_procs
        if not procs:
            return
        pids = [p["pid"] for p in procs]
        if self.selected_pid in pids:
            idx = min(max(pids.index(self.selected_pid) + delta, 0),
                      len(pids) - 1)
        else:
            idx = 0 if delta > 0 else len(pids) - 1
        self.select_process(pids[idx])

    def action_select_next(self):
        self._move_selection(1)

    def action_select_prev(self):
        self._move_selection(-1)

    def action_speedtest(self):
        global _speedtest_running
        if _speedtest_running:
            return
        _speedtest_running = True
        def work():
            global _speedtest_running
            try:
                run_speedtest()
            except Exception:
                pass  # status line already shows the failure
            finally:
                _speedtest_running = False
        threading.Thread(target=work, daemon=True).start()

    def action_kill(self):
        # No menu, no typing numbers: k kills the highlighted
        # process, or hints if nothing is highlighted.
        pid = self.selected_pid
        if pid is None:
            self._set_status("Click a process first, then press k")
            self._render_procs()
            return
        if pid in (0, 1) or pid == os.getpid():
            self._set_status(f"Refusing to kill PID {pid}")
            self._render_procs()
            return
        name = next((p["name"] for p in self.top_procs
                     if p["pid"] == pid), "")
        self._set_status(f"Killing {name} (PID {pid})...", seconds=10)
        self._render_procs()
        def work():
            global _selected_pid
            ok, msg = kill_proc_tree(pid)
            def done():
                global _selected_pid
                if self.selected_pid == pid:
                    self.selected_pid = None
                    _selected_pid = None
                self._set_status(msg, seconds=5)
                self._render_procs()
            self.call_from_thread(done)
        threading.Thread(target=work, daemon=True).start()

def _selftest():
    print("Gauge rendering (download meter, plain text):")
    for label, bps in [("0", 0), ("50 Kbps", 50_000), ("500 Kbps", 500_000),
                       ("1 Mbps", 1_000_000), ("10 Mbps", 10_000_000),
                       ("891 Mbps", 891_000_000)]:
        print(f"--- {label}")
        for line in _gauge_lines(bps, THEME["cpu"], width=27):
            print(line.plain)
        print(_scale_labels(27))
    print("Speedtest (small: 4s base per direction):")
    down, up = run_speedtest(duration=4.0, on_status=print)
    print(f"RESULT down={down:.1f} Mbps up={up:.1f} Mbps")

def main():
    if "--selftest" in sys.argv:
        _selftest()
        return
    SSMApp().run()
    if NVML_AVAILABLE:
        try:
            pynvml.nvmlShutdown()
        except Exception:
            pass

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
