# Windows 11 Setup: Audeze Maxwell + Waves NX 7.1

Audio routing uses VB-Audio Virtual Cable, FlexASIO, and Cantabile 4 Lite.

## Signal Path

```text
Apps (7.1)
  -> CABLE Input (VB-Audio Virtual Cable, 7.1 Surround, 24-bit / 48 kHz)
  -> CABLE Output (8 ch, 24-bit / 48 kHz)
  -> FlexASIO (%USERPROFILE%\FlexASIO.toml, Windows WASAPI Shared + AutoConvert)
  -> Cantabile 4 Lite: Waves NX 7.1/Stereo (WaveShell1-VST3 17.9_x64.vst3, 48 kHz / 512)
  -> FlexASIO Stereo Output
  -> Speakers / Lautsprecher (Game-Audeze Maxwell, 24-bit / 48 kHz)
```

For head tracking, `scripts/maxwell-headtracker.py` reads 50 Hz IMU packets from the Maxwell dongle over Win32 HID and writes orientation into Waves NX shared memory. It uses the Python standard library, so you do not need Audeze HQ, loopMIDI, or extra pip packages.

## What You Need

- **VB-Audio Virtual Cable** (`VBCABLE_Setup_x64.exe`)
- **FlexASIO** (`1.10b` or newer; FlexASIO GUI is optional)
- **Cantabile 4 Lite** (free 64-bit VST3 host)
- **Waves Central** + a licensed copy of **Waves NX Virtual Mix Room** (`V17.9`, VST3)
- **Audeze USB Audio Device Driver** (`v5.62.0` or newer)
- **Python 3.10+** (needed for the watchdog and optional head tracker)
- **Optional:** `maxwell-fix` if your Maxwell cuts off audio after idle pauses (example config in `config/maxwell-fix-config.json`)

## Setup

### 1. VB-Audio Virtual Cable & Windows Sound (`mmsys.cpl`)

1. Run `VBCABLE_ControlPanel.exe` as Administrator and check:
   - **Internal Sampling Rate:** `48000 Hz`
   - **Max Latency:** `7168`
2. Press `Win + R`, open **`mmsys.cpl`**, and set up the devices:
   - **Playback (`Wiedergabe`):**
     - Right-click **`CABLE In 16ch (VB-Audio Virtual Cable)`** -> **Disable** (`Deaktivieren`).
       Newer VB-Cable builds (2024+) put `CABLE Input` and `CABLE In 16ch` on the same WDM wave pin. If any app holds a session on `CABLE In 16ch` (which defaults to 2-channel stereo), `CABLE Input` stays silent.
     - Right-click **`CABLE Input (VB-Audio Virtual Cable)`** -> set as **Default Device** and **Default Communication Device**.
     - Select **`CABLE Input`** -> **Configure** (`Konfigurieren`) -> **7.1 Surround** (enable all speakers).
     - Select **`CABLE Input`** -> **Properties -> Advanced**: **24 bit, 48000 Hz**.
     - Select **`Speakers / Lautsprecher (Game-Audeze Maxwell)`** -> **Properties -> Advanced**: **24 bit, 48000 Hz**.
   - **Recording (`Aufnahme`):**
     - Select **`CABLE Output (VB-Audio Virtual Cable)`** -> **Properties -> Advanced**: **8 channel, 24 bit, 48000 Hz**.
     - Set **`Microphone / Mikrofon (Chat-Audeze Maxwell)`** as Default Recording Device.

### 2. Copy `FlexASIO.toml`

Copy `config/FlexASIO.toml` to `%USERPROFILE%\FlexASIO.toml`:

```powershell
Copy-Item windows\config\FlexASIO.toml "$env:USERPROFILE\FlexASIO.toml"
```

> On English Windows, change `Lautsprecher (Game-Audeze Maxwell)` in `%USERPROFILE%\FlexASIO.toml` to `Speakers (Game-Audeze Maxwell)` so it matches your endpoint name.

### 3. Cantabile 4 Lite

1. Copy `cantabile/Maxwell_Mobius_7.1_Setup.cantabileSong` wherever you keep your setup files (for example `A:\maxwell_headtracking\`).
2. Open **Cantabile 4 Lite** and check **Tools -> Options**:
   - **Audio Engine:** Driver `ASIO - FlexASIO`, Sample Rate `48000 Hz`, Buffer Size `512`
   - **Plugin Options:** VST3 path `C:\Program Files\Common Files\VST3`
   - **Audio Ports:**
     - Input port **`7.1 Surround`** (8 channels, FlexASIO `IN 0` to `IN 7`, see table below)
     - Output port **`Main Speakers`** (Stereo, FlexASIO `OUT 0 FL` and `OUT 1 FR`)
   - **General / Startup:** Turn on **Show Tray Icon** and **Minimize to Tray**. Set **Startup Song** to **Last Song**.
3. Open `Maxwell_Mobius_7.1_Setup.cantabileSong` and check the routing:
   `7.1 Surround` -> `NX 7.1/Stereo 1 (seven dot one In)` -> `NX 7.1/Stereo 1 (Stereo Out)` -> `Main Speakers`.
   Inside Waves NX, pick your preferred **Headphone EQ** (for example `Audeze Mobius`).
4. Test 7.1 in `mmsys.cpl` (`CABLE Input` -> **Configure -> Test**). All 8 channels should show up on the Waves NX input meters.

### 4. Autostart & Auto-Reconnect (`maxwell-cantabile-watchdog.py`)

When the Maxwell is off, the USB dongle sets `Game-Audeze Maxwell` to `NOTPRESENT`. Starting Cantabile on login fails with FlexASIO `Error code 13104`, and turning the headset off and back on stalls FlexASIO until Cantabile restarts.

Instead of putting the Cantabile song in `shell:startup`, run `scripts/maxwell-cantabile-watchdog.py` in the background:

1. Copy `scripts/maxwell-cantabile-watchdog.py` (and `scripts/Start_Watchdog_Debug.bat` if you want a console view) next to `Maxwell_Mobius_7.1_Setup.cantabileSong` (e.g. `A:\maxwell_headtracking\`).
2. Create a startup shortcut in `shell:startup` pointing to `pyw.exe` so no console window pops up:
   ```powershell
   $sh = New-Object -ComObject WScript.Shell
   $sc = $sh.CreateShortcut("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Maxwell_Cantabile_Watchdog.lnk")
   $sc.TargetPath = (Get-Command pyw).Source
   $sc.Arguments = '"A:\maxwell_headtracking\maxwell-cantabile-watchdog.py"'
   $sc.WorkingDirectory = 'A:\maxwell_headtracking'
   $sc.Save()
   ```
3. Behavior:
   - **PC boots with headset off:** The watchdog waits until `Game-Audeze Maxwell` becomes `ACTIVE`, then starts Cantabile minimized (`/minimized /headless`).
   - **Headset turned off and back on:** If Cantabile sits in the tray, the watchdog closes it after 3 s offline and starts it again ~2 s after the headset reconnects.
   - **Manual close:** If you close Cantabile yourself while the headset stays on, the watchdog leaves it closed (pass `--keep-alive` if you want it reopened).
   - **Check status or stop:**
     ```powershell
     py A:\maxwell_headtracking\maxwell-cantabile-watchdog.py --status
     py A:\maxwell_headtracking\maxwell-cantabile-watchdog.py --stop
     ```
     Logs go to `%USERPROFILE%\.maxwell-headtracker\watchdog.log`.
4. *(Optional)* If you use `maxwell-fix`, copy `config/maxwell-fix-config.json` into its folder (swap `Lautsprecher` for `Speakers` on English Windows) and add `maxwell-fix.exe` to startup.

## 7.1 Channel Mapping

| Windows WASAPI 7.1 (`0x63F`) | FlexASIO Input | Cantabile `7.1 Surround` Port | Waves NX `seven dot one In` |
|---|---|---|---|
| Front Left (`FL`) | `IN 0` (`#0`) | `Left (L)` | `#0` (`0x001`) |
| Front Right (`FR`) | `IN 1` (`#1`) | `Right (R)` | `#1` (`0x002`) |
| Front Center (`FC`) | `IN 2` (`#2`) | `Center (C)` | `#2` (`0x004`) |
| Subwoofer (`LFE`) | `IN 3` (`#3`) | `Subbass (Lfe)` | `#3` (`0x008`) |
| Back Left (`BL`) | `IN 4` (`#4`) | `Left Surround (Ls)` | `#4` (`0x010`) |
| Back Right (`BR`) | `IN 5` (`#5`) | `Right Surround (Rs)` | `#5` (`0x020`) |
| Side Left (`SL`) | `IN 6` (`#6`) | `Side Left (Sl)` | `#6` (`0x200`) |
| Side Right (`SR`) | `IN 7` (`#7`) | `Side Right (Sr)` | `#7` (`0x400`) |

Output: `NX 7.1/Stereo: Stereo Out` -> `Main Speakers (Left/Right)` -> FlexASIO `OUT 0 FL / OUT 1 FR` -> `Game-Audeze Maxwell`.

## Optional: 3DOF Head Tracking

`scripts/maxwell-headtracker.py` reads 50 Hz IMU reports (`0x03`) from the Maxwell dongle (`VID 0x3329`, Usage Page `0xFF13`) and writes quaternions into Waves NX shared memory (`%LOCALAPPDATA%\Waves Audio\boost_waves_interprocess\NxSharedMemoryName_v2` and `wvExtMem_SMNX`).

I keep this out of autostart and launch it only when I want head tracking, via `scripts/Start_Headtracker.bat` or PowerShell:

```powershell
python windows\scripts\maxwell-headtracker.py
# Live angle output:
python windows\scripts\maxwell-headtracker.py --debug
```

- **First run:** Leave the headset still on your desk for ~1.5 s. If it moves, calibration retries. The script saves gyro bias to `%USERPROFILE%\.maxwell-headtracker\bias.json` and adjusts it slowly while the headset sits still.
- **In Waves NX:** Pick **`Audeze Maxwell`** from the head-tracker dropdown.

### Controls

- **In the console:**
  - `R`: Recenter ("Sweet Spot")
  - `C`: Recalibrate gyro bias (~1.5 s still)
  - `Q` or `Ctrl+C`: Stop and reset Waves NX Slot 1
- **From another terminal while running:**
  - `python windows\scripts\maxwell-headtracker.py --recenter`
  - `python windows\scripts\maxwell-headtracker.py --recalibrate`
  - `python windows\scripts\maxwell-headtracker.py --stop`

## Troubleshooting

- **No sound on `CABLE Input`:** Disable **`CABLE In 16ch`** in `mmsys.cpl`, then restart Cantabile's audio engine (or restart open audio apps).
- **FlexASIO `Error code 13104` on boot or silence after turning the headset off/on:** Use `maxwell-cantabile-watchdog.py` for autostart (Step 4). Check `%USERPROFILE%\.maxwell-headtracker\watchdog.log` or run `Start_Watchdog_Debug.bat` to see what happened. Without the watchdog, turn the headset on and click Cantabile's audio engine power button in the top right.
- **3D head drifts while still:** Put the headset down on the desk and press `C` in the head tracker console (or run `--calibrate`).
