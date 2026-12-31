# SSM - Sour CLI System Monitor
**Version 1.2.0 (UniNyx)**

A beautiful, real-time command-line system monitor built with Python and the `rich` library. SSM is a TUI-ish take on Task Manager / System Monitor, with live, color-coded metrics for your system's CPU, memory, disk, and GPU usage, alongside a top processes list, a disk partition preview, and an integrated network speedtest.

The header shows your hostname and system uptime, and the resource bars are labeled with your CPU name, total RAM, and GPU name. Bars turn yellow at 50% usage and red at 80%.

---

## ✨ Features
- **Real-time Resource Monitoring**: Live-updating progress bars for CPU, RAM, disk, and GPU usage.
- **Top Processes**: The top 10 most CPU-intensive processes, with PID, name, CPU %, and memory %.
- **Disk Preview**: All mounted disk partitions, with device, mountpoint, filesystem type, and usage percentage.
- **Network Speedtest**: Built-in download and upload speed testing from inside the monitor.
- **Interactive Controls**: Freeze the display, run a speedtest, or kill resource-heavy processes (including their child processes) directly from the CLI.

---

## 📦 Dependencies
- `psutil`
- `py-cpuinfo`
- `nvidia-ml-py` (imported as `pynvml`, used for NVIDIA GPU stats)
- `rich`
- `keyboard`
- `speedtest-cli`

---

## 🚀 Installation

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
4. Optional: create a desktop shortcut to `ssm_pkg\main.py` for quick and easy access.

### 🐧 Linux (Ubuntu / Debian-based)
1. Install the required dependencies, either with apt:
   ```bash
   sudo apt install python3-psutil python3-cpuinfo python3-pynvml python3-rich python3-keyboard speedtest-cli
   ```
   or with pip:
   ```bash
   python3 -m pip install -r requirements.txt
   ```
2. Run the installation script to install the `ssm` command globally:
   ```bash
   sudo bash install.sh
   ```
3. Once installed, you can access the program from **anywhere** in your terminal by running:
   ```bash
   sudo ssm
   ```
   *(Note: `sudo` is required because the `keyboard` library and process-killing features require root privileges on Linux.)*

### 🐧 Linux (Arch-based)
1. Install the required dependencies with pacman:
   ```bash
   sudo pacman -S --needed python-psutil python-py-cpuinfo python-nvidia-ml-py python-rich python-keyboard speedtest-cli
   ```
   or with pip:
   ```bash
   python3 -m pip install -r requirements.txt
   ```
2. Run the installation script to install the `ssm` command globally:
   ```bash
   sudo bash install.sh
   ```
3. Once installed, you can access the program from **anywhere** in your terminal by running:
   ```bash
   sudo ssm
   ```
   *(Note: `sudo` is required because the `keyboard` library and process-killing features require root privileges on Linux.)*

### 🗑️ Uninstalling (Linux)
From inside the SSM folder:
```bash
bash uninstall.sh
```
This removes the global `ssm` command and its installed files, then asks before deleting the local SSM folder itself.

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

## ⚠️ Notes
- **Linux Permissions**: Running `sudo ssm` is mandatory on Linux systems to allow low-level hardware access and process management.
- **GPU Detection**: NVIDIA GPUs are read through NVML (`nvidia-ml-py`). On Windows, other GPUs are detected by name through PowerShell, with a `wmic` fallback. On Linux, other GPUs are detected by name through `lspci`.
- **GPU Usage Bar Issues**: On Linux, if an AMD GPU is detected, SSM attempts to read `/sys/class/drm/card0/device/gpu_busy_percent`. If it succeeds, the usage bar will reflect it. If it fails (e.g., due to permissions or different driver layouts), it safely defaults to 0.0% while still showing the correct GPU name. Intel integrated graphics are detected by name, but their usage bar will sit at 0.0%.
- **Speedtest Accuracy**: The built-in speedtest currently runs through `speedtest-cli` (Ookla's servers), which can report lower numbers than a browser speedtest. A replacement network test is planned.

---

## 📜 Credits
Created by SourMitten.

*Enjoy monitoring your system in style!* 🎨💻
