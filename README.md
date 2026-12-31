# SSM - Sour CLI System Monitor
**Version 1.3.0 (UniAsteria)**

Tools like btop and htop are powerful, but they are busy, and half the screen is numbers most people have to stop and decode. SSM is the opposite idea: a real-time command-line system monitor for Windows and Linux, built with Python and the `rich` library, that is meant to be user friendly. Not every feature the big monitors have, and not stripped to the bare essentials either. Simple, easy, approachable, and nice to look at. SSM is a TUI-ish take on Task Manager / System Monitor: live CPU, memory, and GPU bars with history sparklines, a top processes list with real application names, a disk partition preview, a built-in network speedtest, and Core Districts, a tiny civilization living in your computer where every physical core is a district and its windows light up with that core's load.

![SSM UniAsteria running fullscreen](docs/ssm-uniasteria.png)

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
- **Real-time Resource Bars**: CPU, memory, and GPU bars updating 10 times a second, sensitive to changes under half a percent, with a trailing history sparkline behind each one.
- **Top Processes**: The top 10 processes by CPU, shown with their real application names (Google Chrome, Discord, Desktop Window Manager) instead of raw executable names, plus PID, CPU %, and memory %.
- **Disk Preview**: All mounted disk partitions with device, mountpoint, filesystem type, and usage percentage. Checked every 5 seconds, so a USB drive you plug in shows up within seconds.
- **Network Speedtest**: Built-in download and upload speed testing from inside the monitor.
- **Interactive Controls**: Freeze the display, run a speedtest, or kill resource-heavy processes (including their child processes) directly from the CLI. Keys are read straight from the terminal, so no root or admin rights are needed on either OS.

---

## 🎮 Controls
While the program is running, use the following keyboard shortcuts:

| Key | Action |
| :--- | :--- |
| `Ctrl + C` | Exit the program gracefully. |
| `k` | Open the process killer prompt. Enter a process number to terminate it and its child processes, or `0` to cancel. |
| `n` | Trigger a network speedtest (download and upload). |
| `f` | Freeze / unfreeze the live display (useful for reading process details). |

---

## 🛠️ Running from source

### 📦 Dependencies
- `psutil`
- `py-cpuinfo`
- `nvidia-ml-py` (imported as `pynvml`, used for NVIDIA GPU stats)
- `rich`
- `speedtest-cli`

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
1. Install the required dependencies, either with apt:
   ```bash
   sudo apt install python3-psutil python3-cpuinfo python3-pynvml python3-rich speedtest-cli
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

### 🐧 Linux (Arch-based)
1. Install the required dependencies with pacman:
   ```bash
   sudo pacman -S --needed python-psutil python-py-cpuinfo python-nvidia-ml-py python-rich speedtest-cli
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
- **GPU Detection**: NVIDIA GPUs are read through NVML (`nvidia-ml-py`) for live usage. On Windows, other GPUs are detected by name through PowerShell, with a `wmic` fallback. On Linux, other GPUs are detected by name through `lspci`.
- **GPU Usage Bar Issues**: On Linux, if an AMD GPU is detected, SSM attempts to read `/sys/class/drm/card0/device/gpu_busy_percent`. If it succeeds, the usage bar will reflect it. If it fails (e.g., due to permissions or different driver layouts), it safely defaults to 0.0% while still showing the correct GPU name. Intel integrated graphics are detected by name, but their usage bar will sit at 0.0%.
- **Speedtest Accuracy**: The built-in speedtest currently runs through `speedtest-cli` (Ookla's servers), which can report lower numbers than a browser speedtest.

---

## 📜 Credits
Created by SourMitten.

*Enjoy monitoring your system in style!* 🎨💻
