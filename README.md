# SSM - Sour CLI System Monitor
**Version 1.3.7 (UniAsteria)**

Tools like btop and htop are powerful, but they are busy, and half the screen is numbers most people have to stop and decode. SSM is the opposite idea: a real-time command-line system monitor for Windows and Linux, built with Python, `rich`, and `textual`, that is meant to be user friendly. Not every feature the big monitors have, and not stripped to the bare essentials either. Simple, easy, approachable, and nice to look at. SSM is a TUI-ish take on Task Manager / System Monitor: live CPU, memory, GPU, and VRAM bars with history sparklines, a top processes list with real application names that you can click to select and kill, a disk partition preview, live network meters with a built-in speedtest, and Core Districts, a tiny civilization living in your computer where every physical core is a district and its windows light up with that core's load.

![SSM 1.3.7 (UniAsteria) running](docs/ssm-1.3.7.png)

The header shows your hostname and system uptime. The bars are labeled with your CPU name, total RAM, and GPU name, and they react to changes as small as a fraction of a percent.

---

## ⬇️ Download (no Python needed)

Grab the latest build from the [Releases page](https://github.com/SourMitten/SSM/releases):

- **Windows:** download `SSM-windows.exe` and run it. Nothing to install.
- **Linux:** download `SSM-linux`, make it executable, and run it:
  ```bash
  chmod +x SSM-linux
  ./SSM-linux
  ```
- **Source:** `main.py` is the raw program, for anyone who already has Python and the dependencies below.

The Windows and Linux builds are single files with Python and every dependency bundled inside. They are built automatically by GitHub Actions on every release.

---

## ✨ Features
- **Core Districts**: Every physical core is a district in a tiny city. Windows light up with that core's real load, cyan when quiet, amber at 50%, red at 80%. It scales with your machine: 4 cores show 4 districts, 6 show 6, 8 show 8. When the city gets busy, the status line names the process responsible.
- **Real-time Resource Bars**: CPU, memory, GPU, and VRAM bars updating 10 times a second, sensitive to changes under half a percent, with a trailing history sparkline behind each one. The VRAM bar sits under the GPU bar and shows used/total on NVIDIA cards.
- **Top Processes, Click to Kill**: The top 10 processes by CPU, shown with their real application names (Google Chrome, Discord, Desktop Window Manager) instead of raw executable names, plus PID, CPU %, and memory %. Click any row to highlight it. The highlight follows that process as the list re-sorts, and if it drops below the top 10 it stays pinned as the last row so you don't lose it. Press `k` and it's gone, children included. No menu, no typing PIDs.
- **Disk Preview**: All mounted disk partitions with device, mountpoint, filesystem type, and usage percentage. Checked every 5 seconds, so a USB drive you plug in shows up within seconds.
- **Live Network Meters**: Two Ookla-style dials showing your actual download and upload traffic right now, needles and all. At idle they read in Kbps, because that's honestly what idle traffic is. Start a big download and watch the needle sweep.
- **Built-in Speedtest**: Press `n` for a proper speedtest, built natively into SSM with no `speedtest-cli`. It saturates your connection with parallel streams (Cloudflare first, LibreSpeed public servers as fallback) and reports the average sustained throughput, bumps and dips included, instead of a flattering peak number. On a gigabit line it lands within a few percent of Ookla.
- **Interactive Controls**: Click processes, freeze the display, run a speedtest, kill resource-heavy processes directly from the CLI. No root or admin rights needed on either OS for normal use.

---

## 🎮 Controls

| Input | Action |
| :--- | :--- |
| Click a process row | Highlight that process. The highlight follows it as the list re-sorts, even below the top 10. |
| `↑` / `↓` | Move the process highlight up / down. |
| `k` | Kill the highlighted process and its child processes. No menu. |
| `Esc` | Clear the process highlight. |
| `n` | Run the built-in network speedtest (download and upload). |
| `f` | Freeze / unfreeze the live display (useful for reading process details, or catching a spike). |
| `q` or `Ctrl + C` | Exit the program. |

Mouse support needs a mouse-capable terminal, which Windows Terminal and most Linux terminals are. One tradeoff: while SSM is running you can't click-and-drag to select text, because the mouse belongs to SSM. That's how these apps work, btop included.

---

## 🛠️ Running from source

### 📦 Dependencies
- `textual`
- `psutil`
- `rich`
- `py-cpuinfo`
- `nvidia-ml-py` (imported as `pynvml`, used for NVIDIA GPU and VRAM stats)

First, clone the repository:

```bash
git clone https://github.com/SourMitten/SSM.git
cd SSM
```

### 🪟 Windows
1. Ensure Python 3 is installed and added to your system's PATH.
2. Open a terminal in the SSM folder and install the required dependencies:
   ```cmd
   py -m pip install -r requirements.txt
   ```
3. Run the monitor:
   ```cmd
   py ssm_pkg\main.py
   ```

### 🐧 Linux (Ubuntu / Debian-based)
1. Install the required dependencies with pip (recommended, since the apt version of `python3-textual` can be years behind):
   ```bash
   python3 -m pip install -r requirements.txt
   ```
   Or with apt, if your release's packages are current enough:
   ```bash
   sudo apt install python3-textual python3-psutil python3-cpuinfo python3-pynvml python3-rich
   ```
2. Run the installation script to install the `ssm` command globally:
   ```bash
   sudo bash install.sh
   ```
3. Once installed, run it from anywhere:
   ```bash
   ssm
   ```
   *(Note: `sudo` is only needed if you want to kill processes owned by other users. SSM itself runs fine without it.)*

### 🐧 Linux (Arch-based)
1. Install the required dependencies with pacman:
   ```bash
   sudo pacman -S --needed python-textual python-psutil python-py-cpuinfo python-nvidia-ml-py python-rich
   ```
   or with pip:
   ```bash
   python3 -m pip install -r requirements.txt
   ```
2. Run the installation script to install the `ssm` command globally:
   ```bash
   sudo bash install.sh
   ```
3. Once installed, run it from anywhere:
   ```bash
   ssm
   ```
   *(Note: `sudo` is only needed if you want to kill processes owned by other users. SSM itself runs fine without it.)*

### 🗑️ Uninstalling (Linux)
From inside the SSM folder:
```bash
bash uninstall.sh
```
This removes the global `ssm` command and its installed files, then asks before deleting the local SSM folder itself.

---

## ⚠️ Notes
- **GPU Detection**: NVIDIA GPUs are read through NVML (`nvidia-ml-py`) for live usage and VRAM. On Windows, other GPUs are detected by name through PowerShell, with a `wmic` fallback. On Linux, other GPUs are detected by name through `lspci`.
- **GPU Usage Bar Issues**: On Linux, if an AMD GPU is detected, SSM attempts to read `/sys/class/drm/card0/device/gpu_busy_percent`. If it succeeds, the usage bar will reflect it. If it fails (e.g., due to permissions or different driver layouts), it safely defaults to 0.0% while still showing the correct GPU name. Intel integrated graphics are detected by name, but their usage bar will sit at 0.0%. The VRAM bar needs an NVIDIA card reporting through NVML; without one it reads 0 and says so.
- **Speedtest Numbers**: The built-in speedtest reports average sustained throughput over the test window, so it can read a little lower than Ookla, which trims the slow parts. That's deliberate: it's closer to what your connection actually does day to day. The live meters are a different thing entirely; they show current traffic, not capacity, so Kbps at idle is correct.
- **Windows Defender**: The Windows build is an unsigned single-file exe, and Defender sometimes flags unsigned PyInstaller builds on sight. If that happens, it's a false positive from the packaging, not anything SSM does. The full source is right here if you want to check, or run `main.py` directly instead.

---

## 📜 Credits
Created by SourMitten.

*Enjoy monitoring your system in style!* 🎨💻
