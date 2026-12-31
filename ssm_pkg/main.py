#!/usr/bin/env python3
import psutil
import time
import shutil
import math
import socket
import threading
import platform
import subprocess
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
import speedtest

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
network_visible = True
freeze = False
speedtest_active = False
speedtest_running = False
speedtest_final = None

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
            time.sleep(0.05)
        return msvcrt.getwch().lower()
    import select
    while True:
        if _keys_paused:
            return None
        ready, _, _ = select.select([sys.stdin], [], [], 0.1)
        if ready:
            return sys.stdin.read(1).lower()

def listen_for_keys():
    global kill_requested, network_visible, freeze, speedtest_active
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
        elif key == "n":
            network_visible = True
            speedtest_active = True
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
    mbps = bps / 1_000_000
    return f"{mbps:.2f} Mbps"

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

_gpu_cache = {"value": 0.0, "at": 0.0}

def get_gpu_usage():
    now = time.monotonic()
    if now - _gpu_cache["at"] < 0.5:
        return _gpu_cache["value"]
    value = _get_gpu_usage_uncached()
    _gpu_cache["value"] = value
    _gpu_cache["at"] = now
    return value

def _get_gpu_usage_uncached():
    """Live GPU usage only. The name is static and cached separately."""
    if NVML_AVAILABLE:
        try:
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            return pynvml.nvmlDeviceGetUtilizationRates(handle).gpu
        except Exception:
            pass
    if platform.system() == "Linux":
        try:
            with open("/sys/class/drm/card0/device/gpu_busy_percent", "r") as f:
                return float(f.read().strip())
        except Exception:
            pass
    return 0.0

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
        "gpu_usage": get_gpu_usage(),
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

def get_top_processes(limit=10):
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
    procs = sorted(procs, key=lambda p: p['cpu_percent'], reverse=True)[:limit]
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
        Layout(name="bars", size=8)
    )
    layout["bottom"].split_row(
        Layout(name="left", ratio=55),
        Layout(name="right", ratio=45)
    )
    # Asymmetric left column: Disk Preview up top, Processes below.
    # 38/62 instead of 35/65 so Disk Preview keeps its fifth row
    # after ratio rounding (35% of 28 rows rounds down to 9).
    layout["left"].split_column(
        Layout(name="disk_preview", ratio=38),
        Layout(name="processes", ratio=62)
    )
    layout["right"].split_column(
        Layout(name="reserved", ratio=65),
        Layout(name="network", ratio=35)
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

_history = {key: deque(maxlen=240) for key in ("cpu", "mem", "gpu")}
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
    rows = [
        ("CPU", stats["cpu"], THEME["cpu"], stats["cpu_name"], _history["cpu"]),
        ("Memory", stats["mem_used"], THEME["mem"], f"{mem_total_gb:.1f} GB Total RAM", _history["mem"]),
        ("GPU", stats["gpu_usage"], THEME["gpu"], stats["gpu_name"], _history["gpu"]),
    ]
    lines = []
    for label, pct, color, sub, history in rows:
        line = Text()
        line.append(f"{label:<7}", style=f"bold {color}")
        line.append(_bar_text(pct), style=color)
        line.append(f" {pct:>5.1f}%  ", style=f"bold {color}")
        spark_width = max(10, shutil.get_terminal_size().columns - 62)
        line.append(_sparkline(list(history)[-spark_width:]), style=f"dim {color}")
        lines.append(line)
        lines.append(Text(f"       {sub}", style=f"dim {THEME['dim']}"))
    return Panel(Group(*lines), border_style=THEME["border"], box=box.ROUNDED)


def build_process_table(top_procs):
    proc_table = Table(expand=True, show_header=True, header_style=f"bold {THEME['cpu']}", box=box.ROUNDED, border_style="#334155")
    proc_table.add_column("No.", justify="right", width=4)
    proc_table.add_column("PID", justify="right", width=7)
    proc_table.add_column("Name", width=24, no_wrap=True, overflow="ellipsis")
    proc_table.add_column("CPU %", justify="right", width=7)
    proc_table.add_column("Mem %", justify="right", width=7)
    for i, p in enumerate(top_procs, 1):
        proc_table.add_row(
            str(i),
            str(p["pid"]),
            p["name"][:24] if p["name"] else "N/A",
            f"{p['cpu_percent']:.1f}",
            f"{p['memory_percent']:.1f}"
        )
    return proc_table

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

def _process_worker():
    global _latest_procs
    while True:
        try:
            procs = get_top_processes()
            with _procs_lock:
                _latest_procs = procs
        except Exception:
            pass
        time.sleep(0.5)

def latest_procs():
    with _procs_lock:
        return list(_latest_procs)

# ---------------- Speedtest ----------------
def run_speedtest(panel):
    global speedtest_running, speedtest_final
    speedtest_running = True
    try:
        st = speedtest.Speedtest()
        st.get_best_server()
        
        download_bar = Progress(
            "[bold green]Download ",
            BarColumn(bar_width=None, complete_style=Style(color="green")),
            TextColumn("{task.percentage:>3.0f}%")
        )
        upload_bar = Progress(
            "[bold cyan]Upload   ",
            BarColumn(bar_width=None, complete_style=Style(color="cyan")),
            TextColumn("{task.percentage:>3.0f}%")
        )
        
        dl_id = download_bar.add_task("download", total=100)
        ul_id = upload_bar.add_task("upload", total=100)
        
        panel.update(Panel(download_bar, title="Network Speedtest", border_style=THEME["border"], box=box.ROUNDED))
        
        def animate_bar(bar, task_id):
            for i in range(100):
                bar.update(task_id, completed=i + 1)
                time.sleep(0.01)
                
        dl_thread = threading.Thread(target=lambda: st.download())
        dl_anim = threading.Thread(target=lambda: animate_bar(download_bar, dl_id))
        dl_thread.start()
        dl_anim.start()
        dl_thread.join()
        dl_anim.join()
        
        panel.update(Panel(upload_bar, title="Network Speedtest", border_style=THEME["border"], box=box.ROUNDED))
        
        ul_thread = threading.Thread(target=lambda: st.upload())
        ul_anim = threading.Thread(target=lambda: animate_bar(upload_bar, ul_id))
        ul_thread.start()
        ul_anim.start()
        ul_thread.join()
        ul_anim.join()
        
        download_bps = st.results.download
        upload_bps = st.results.upload
        speedtest_final = (download_bps, upload_bps)
        
        panel.update(
            Panel(
                Text(f"Final Outputs:\nUpload: {format_speed(upload_bps)}\nDownload: {format_speed(download_bps)}", justify="center"),
                title="Speedtest Complete",
                style="bold green",
            )
        )
    except Exception as e:
        panel.update(Panel(Text(f"Speedtest failed: {e}", justify="center"), style="bold red"))
    finally:
        speedtest_running = False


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
        "Ctrl+C Exit · k Kill · n Speedtest · f Freeze",
        style=THEME["sub"]
    )
    layout["header"].update(Panel(header_text + "\n" + commands_text,
                                   border_style=THEME["border"], box=box.ROUNDED))
    layout["bars"].update(build_bars(stats))
    layout["processes"].update(Panel(build_process_table(top_procs), title="Processes",
                                      border_style=THEME["border"], box=box.ROUNDED))
    layout["disk_preview"].update(build_disk_preview())
    layout["reserved"].update(build_core_districts(stats, top_procs))
    
    if network_visible:
        if speedtest_running:
            pass
        elif speedtest_final:
            download_bps, upload_bps = speedtest_final
            layout["network"].update(
                Panel(
                    Text(f"Final Outputs:\nUp.: {format_speed(upload_bps)}\nDown.: {format_speed(download_bps)}", justify="center"),
                    title="Network Speedtest", border_style=THEME["border"], box=box.ROUNDED
                )
            )
        else:
            layout["network"].update(
                Panel(Text("Press 'n' to run Speedtest", justify="center", style=THEME["sub"]), title="Network Speedtest", border_style=THEME["border"], box=box.ROUNDED)
            )
    else:
        layout["network"].update(Panel(Text("Network panel hidden", justify="center", style=THEME["sub"]), border_style=THEME["border"], box=box.ROUNDED))

# ---------------- Kill Process ----------------
def kill_proc_tree(pid):
    try:
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        for child in children:
            child.kill()
        parent.kill()
        psutil.wait_procs(children, timeout=3)
    except Exception as e:
        console.print(f"[red]Error killing process: {e}[/red]")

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
            kill_proc_tree(proc["pid"])
            console.print(f"[green]Killed {proc['name']} (PID {proc['pid']})[/green]")
    except:
        console.print("[red]Invalid selection[/red]")
    finally:
        time.sleep(1)
        _set_terminal_raw(True)
        _keys_paused = False
        live.start()

# ---------------- Main ----------------
def main():
    global kill_requested, speedtest_active
    threading.Thread(target=listen_for_keys, daemon=True).start()
    # Prime the per-process CPU measurements so the first frame shows
    # real numbers instead of a screen full of zeros.
    get_static_info()
    psutil.cpu_percent(interval=None)  # prime the system CPU reading
    get_top_processes()
    time.sleep(0.5)
    threading.Thread(target=_process_worker, daemon=True).start()
    threading.Thread(target=_disk_worker, daemon=True).start()
    layout = create_layout()
    # Real-time loop: bars redraw 10 times a second from cheap counter
    # reads. The process list rescans twice a second, which is also the
    # window its CPU percentages are measured over, so the numbers stay
    # meaningful instead of flickering. Disk preview rebuilds every 2s.
    top_procs = latest_procs() or get_top_processes()
    with Live(layout, refresh_per_second=10, screen=True, auto_refresh=False) as live:
        try:
            while True:
                if freeze:
                    time.sleep(0.05)
                    continue
                top_procs = latest_procs() or top_procs
                render_layout(layout, get_system_stats(), top_procs)
                live.refresh()
                if kill_requested:
                    kill_requested = False
                    kill_process_prompt(top_procs, live)

                if network_visible and speedtest_active and not speedtest_running:
                    speedtest_active = False
                    threading.Thread(target=run_speedtest, args=(layout["network"],), daemon=True).start()
                time.sleep(0.1)
        except KeyboardInterrupt:
            _set_terminal_raw(False)
            console.print("\n[red]Exiting Sour CLI Sys Monitor...[/red]")
    if NVML_AVAILABLE:
        try:
            pynvml.nvmlShutdown()
        except:
            pass

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
