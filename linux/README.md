# Linux Setup: Audeze Maxwell + Waves NX 7.1

Audio routing uses PipeWire, Carla, and yabridge.

## Signal Path

```text
Apps (7.1)
  -> Virtual 7.1 Surround (virtual_71_sink, autoconnect bypass disabled)
  -> Carla: NX 7.1/Stereo (Waves V17.9 VST3 via single-plugin wrapper, 512/48000)
  -> Maxwell Output Bridge (maxwell_output_bridge, node.linger = true)
  -> Audeze Maxwell Dongle
```

## What You Need

- PipeWire, WirePlumber, `pipewire-pulse`, `pipewire-jack`
- Carla (`2.5.x`), [`yabridge`](https://github.com/robbert-vdh/yabridge) (`5.1.x`), `gcc`, `python3`
- Wine 9 runner (tested with `soda-9.0-1` via Bottles) plus 32-bit base libs on 64-bit systems (`glibc.i686`, `freetype.i686`, or a system `wine`/`steam` package)
- A licensed copy of [Waves Nx Virtual Mix Room](https://www.waves.com/plugins/nx) installed via [Waves Central](https://www.waves.com/downloads/central) (V17.9 works best; V13 also works)

## Getting Waves NX into Wine

Waves Central (Electron + PowerShell) is flaky under Wine. Two ways work to get the plugin files into `~/.wine`:

### Option A: Copy from Windows (Dual-Boot or Temporary VM)

1. Install Waves NX with Waves Central on Windows and activate your license.
   - Local Waves licenses check your network adapter's MAC address. On dual-boot (same PC), copying the license folder works as-is. If you copy from a VM or another machine, activate the license onto a USB flash drive in Waves Central instead.
2. Init your Wine prefix with `soda-9.0-1` (`wineboot -u`) and copy these folders from Windows (`$WIN`) into `~/.wine/drive_c/` (this worked on a fresh Fedora prefix without `winetricks`):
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
3. Add the registry key and sync with `yabridge`:
   ```bash
   export PATH="$HOME/.local/share/bottles/runners/soda-9.0-1/bin:$PATH"
   wine reg add "HKLM\Software\Wow6432Node\Waves" /v "LocationV17" /t REG_SZ /d "C:\Program Files (x86)\Waves\Plug-Ins V17" /f
   yabridgectl add "$HOME/.wine/drive_c/Program Files/Common Files/VST3"
   yabridgectl sync
   ```

### Option B: Install Waves Central in Wine

If you do not have Windows around, you can install Waves Central in Wine. That takes extra setup (PowerShell for Wine, `vcrun`/`dxvk`/fonts via `winetricks`, env vars, DLL overrides).

Guides that cover this:
- [`tillrd/waves-linux`](https://github.com/tillrd/waves-linux)
- [`robbert-vdh/yabridge`](https://github.com/robbert-vdh/yabridge)

Once `yabridgectl status` shows `WaveShell1-VST3 17.9_x64.vst3` as `synced`, move on to the steps below.

## Setup

### 1. PipeWire Configs
```bash
mkdir -p ~/.config/pipewire/pipewire-pulse.conf.d ~/.config/pipewire/pipewire.conf.d
cp pipewire/pipewire-pulse.conf.d/50-virtual-71.conf ~/.config/pipewire/pipewire-pulse.conf.d/
cp pipewire/pipewire.conf.d/60-maxwell-bridge.conf ~/.config/pipewire/pipewire.conf.d/60-mobius-eq.conf
systemctl --user restart pipewire pipewire-pulse wireplumber
```
*(On older Waves V13 without the built-in Mobius EQ, use `60-mobius-eq.conf.optional` instead and turn `HEADPHONE EQ` off in Waves NX.)*

### 2. Build the Carla VST3 Wrapper & Copy `yabridge.toml`
Carla 2.5.10 loads only the first sub-plugin from multi-plugin VST3 bundles (`WaveShell1-VST3`). This C wrapper filters the factory so Carla sees `NX 7.1/Stereo`:
```bash
mkdir -p ~/.vst3/Waves_NX_71_V17.vst3/Contents/x86_64-linux
gcc -O2 -Wall -Wextra -shared -fPIC -fvisibility=hidden \
  vst3-wrapper/waves-nx71-vst3-wrapper.c \
  -o ~/.vst3/Waves_NX_71_V17.vst3/Contents/x86_64-linux/Waves_NX_71_V17.so -ldl

cp yabridge/yabridge.toml ~/.vst3/yabridge/yabridge.toml
```

### 3. Scripts & systemd User Services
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
# Optional: 3DOF head tracking
systemctl --user enable --now maxwell-headtracker.service
```

## 7.1 Channel Mapping in Carla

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

- **Start / stop:** `systemctl --user start|stop maxwell-headtracker.service`
- **Turn off autostart:** `systemctl --user disable --now maxwell-headtracker.service`
- **Recenter ("Sweet Spot"):** `pkill -USR1 -f maxwell-headtracker.py`
- **Recalibrate gyro bias (leave headset still for ~1.5 s):** `pkill -USR2 -f maxwell-headtracker.py`
- **Yaw auto-centering (on by default):** After 1.5 s of stillness, yaw eases back toward center (like Mobius 3D Auto). Pass `--no-auto-center` or set `"auto_center": false` in `~/.config/maxwell-headtracker/config.json` to keep the virtual room fixed.
