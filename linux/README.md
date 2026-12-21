# Linux Setup – Audeze Maxwell + Waves NX 7.1 (PipeWire + Carla + yabridge)

## Signal Path

```text
Apps (7.1)
  -> Virtual 7.1 Surround (virtual_71_sink, autoconnect bypass disabled)
  -> Carla: NX 7.1/Stereo (Waves V17.9 VST3 via single-plugin wrapper, 512/48000)
  -> Maxwell Output Bridge (maxwell_output_bridge, node.linger = true)
  -> Audeze Maxwell Dongle
```

## Prerequisites

- PipeWire + WirePlumber + `pipewire-pulse` + `pipewire-jack`
- Carla (`2.5.x`), [`yabridge`](https://github.com/robbert-vdh/yabridge) (`5.1.x`), `gcc`, `python3`
- Wine 9 runner (e.g., `soda-9.0-1` via Bottles) including 32-bit base libraries on 64-bit systems (`glibc.i686`, `freetype.i686`, or an installed `wine`/`steam` package)
- A legitimately licensed copy of Waves NX (V17.9 recommended; V13 also supported)

## Installing Waves NX on Linux

Because **Waves Central** (Electron + PowerShell) often has compatibility issues under Wine, there are two proven ways to get the plugin files into your Wine prefix (`~/.wine`):

### Method A – Recommended: Copy from Windows (Dual-Boot or Temporary Windows VM)

1. Install Waves NX normally via **Waves Central** on Windows and activate your license.
   - **License note:** Local Waves licenses are tied to your network adapter's MAC address. On a **dual-boot setup on the same PC**, the copied license works directly. If you copy the files from a **Windows VM or another machine**, activate your license onto a **USB flash drive** in Waves Central instead (officially supported by Waves).
2. Initialize your Wine prefix with `soda-9.0-1` (`wineboot -u`) and copy the following directories/files from Windows (`$WIN`) into `~/.wine/drive_c/` (tested on a clean Fedora prefix without needing `winetricks`):
   ```bash
   mkdir -p ~/.wine/drive_c/"Program Files (x86)/Waves" \
            ~/.wine/drive_c/"Program Files/Common Files/VST3" \
            ~/.wine/drive_c/"ProgramData/Waves Audio"

   cp -a "$WIN/Program Files (x86)/Waves/Plug-Ins V17"       ~/.wine/drive_c/"Program Files (x86)/Waves/"
   cp -a "$WIN/Program Files (x86)/Waves/WaveShells V17"     ~/.wine/drive_c/"Program Files (x86)/Waves/"
   cp -a "$WIN/Program Files (x86)/Waves/Data"               ~/.wine/drive_c/"Program Files (x86)/Waves/"
   cp -a "$WIN/Program Files/Common Files/VST3/WaveShell1-VST3 17.9_x64.vst3" \
                                                             ~/.wine/drive_c/"Program Files/Common Files/VST3/"
   cp -a "$WIN/ProgramData/Waves Audio/Licenses"             ~/.wine/drive_c/"ProgramData/Waves Audio/"
   cp -a "$WIN/ProgramData/Waves Audio/Modules"              ~/.wine/drive_c/"ProgramData/Waves Audio/"
   cp -a "$WIN/ProgramData/Waves Audio/WavesLocalServer"     ~/.wine/drive_c/"ProgramData/Waves Audio/"
   cp -a "$WIN/ProgramData/Waves Audio/WavesPluginServer"    ~/.wine/drive_c/"ProgramData/Waves Audio/"
   ```
3. Add the registry path and sync the VST3 directory with `yabridge`:
   ```bash
   export PATH="$HOME/.local/share/bottles/runners/soda-9.0-1/bin:$PATH"
   wine reg add "HKLM\Software\Wow6432Node\Waves" /v "LocationV17" /t REG_SZ /d "C:\Program Files (x86)\Waves\Plug-Ins V17" /f
   yabridgectl add "$HOME/.wine/drive_c/Program Files/Common Files/VST3"
   yabridgectl sync
   ```

### Method B – Directly on Linux (Without Windows)

If you do not have access to Windows, **Waves Central** can also be installed directly inside Wine. Depending on the Waves Central version, this requires extra Wine setup (such as PowerShell for Wine, `vcrun`/`dxvk`/fonts via `winetricks`, environment variables, and DLL overrides).

For a full step-by-step guide and helper script covering Waves Central and Wine dependencies, see:
- **Community guide for Waves on Linux:** [`tillrd/waves-linux`](https://github.com/tillrd/waves-linux)
- **yabridge documentation & troubleshooting:** [`robbert-vdh/yabridge`](https://github.com/robbert-vdh/yabridge)

Once `WaveShell1-VST3 17.9_x64.vst3` shows up as `synced` in `yabridgectl status`, continue with the installation steps below.

## Installation

### 1. Copy PipeWire Configurations
```bash
mkdir -p ~/.config/pipewire/pipewire-pulse.conf.d ~/.config/pipewire/pipewire.conf.d
cp pipewire/pipewire-pulse.conf.d/50-virtual-71.conf ~/.config/pipewire/pipewire-pulse.conf.d/
cp pipewire/pipewire.conf.d/60-maxwell-bridge.conf ~/.config/pipewire/pipewire.conf.d/60-mobius-eq.conf
systemctl --user restart pipewire pipewire-pulse wireplumber
```
*(If you are using older Waves V13 without the built-in Mobius profile, use `60-mobius-eq.conf.optional` instead and set `HEADPHONE EQ = OFF` inside Waves NX.)*

### 2. Compile the Carla VST3 Wrapper & Copy `yabridge.toml`
Carla 2.5.10 always loads only the first sub-plugin from multi-plugin VST3 bundles (`WaveShell1-VST3`). This C wrapper filters the VST3 factory cleanly to expose only `NX 7.1/Stereo`:
```bash
mkdir -p ~/.vst3/Waves_NX_71_V17.vst3/Contents/x86_64-linux
gcc -O2 -Wall -Wextra -shared -fPIC -fvisibility=hidden \
  vst3-wrapper/waves-nx71-vst3-wrapper.c \
  -o ~/.vst3/Waves_NX_71_V17.vst3/Contents/x86_64-linux/Waves_NX_71_V17.so -ldl

cp yabridge/yabridge.toml ~/.vst3/yabridge/yabridge.toml
```

### 3. Install Scripts & systemd User Services
```bash
mkdir -p ~/.local/bin ~/.config/systemd/user ~/.config/autostart
cp scripts/start_carla.sh ~/start_carla.sh
cp scripts/maxwell-volume-sync.sh ~/.local/bin/
cp scripts/maxwell-headtracker.py ~/.local/bin/
chmod +x ~/start_carla.sh ~/.local/bin/maxwell-volume-sync.sh ~/.local/bin/maxwell-headtracker.py

cp systemd/maxwell-volume-sync.service ~/.config/systemd/user/
cp systemd/maxwell-headtracker.service ~/.config/systemd/user/
cp autostart/carla-surround.desktop ~/.config/autostart/

systemctl --user daemon-reload
systemctl --user enable --now maxwell-volume-sync.service
# Optional – native 3DOF head tracking:
systemctl --user enable --now maxwell-headtracker.service
```

## 7.1 Channel Mapping for `NX 7.1/Stereo` in Carla

| PipeWire Port | Carla / Waves NX Input |
|---|---|
| `monitor_FL` | `input_1` |
| `monitor_FR` | `input_2` |
| `monitor_FC` | `input_3` |
| `monitor_LFE` | `input_4` |
| `monitor_SL` | `input_5` |
| `monitor_SR` | `input_6` |
| `monitor_RL` | `input_7` |
| `monitor_RR` | `input_8` |

Output: `NX 7.1.Stereo:output_1/2` -> `Maxwell Output Bridge:playback_FL/FR`.

## Head Tracking Controls (Optional)

- **Start / stop manually:** `systemctl --user start|stop maxwell-headtracker.service`
- **Disable autostart:** `systemctl --user disable --now maxwell-headtracker.service`
- **Recenter ("Sweet Spot") at any time:** `pkill -USR1 -f maxwell-headtracker.py`
- **Recalibrate gyro bias (keep headset still for ~1.5 s):** `pkill -USR2 -f maxwell-headtracker.py`
