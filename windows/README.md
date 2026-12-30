# Windows 11 Setup: Audeze Maxwell + Waves NX 7.1

Audio routing uses VB-Audio Virtual Cable, FlexASIO, and Cantabile 4 Lite. This targets the original **Audeze Maxwell** (Maxwell 1, dongle PID `0x4B19`); the 7.1 audio chain works on any headset, while the head-tracking script uses Maxwell 1's HID IMU format.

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

## Software & Downloads

Install these on a fresh Windows 11 machine before starting:

1. **Waves NX Virtual Mix Room** (paid VST3 plugin) + **Waves Central** (installer/license manager):
   - Buy or license [Waves Nx Virtual Mix Room](https://www.waves.com/plugins/nx).
   - Install [Waves Central](https://www.waves.com/downloads/central), sign in, open **Install Products -> My Products**, and install + activate **Nx Virtual Mix Room**. This places `WaveShell1-VST3 17.x_x64.vst3` in `C:\Program Files\Common Files\VST3\`.
2. **[VB-Audio Virtual Cable](https://vb-audio.com/Cable/)** (free / donationware):
   - Extract the ZIP, run `VBCABLE_Setup_x64.exe` as **Administrator**, and **reboot** Windows afterward.
3. **[FlexASIO](https://github.com/dechamps/FlexASIO/releases)** (`1.10b` or newer, free):
   - Run the `.exe` installer from GitHub Releases.
4. **[Cantabile 4 Lite](https://www.cantabilesoftware.com/download)** (free 64-bit VST3 host):
   - The installer bundles Lite, Solo, and Performer. Pick **Cantabile Lite** on first launch.
5. **[Python 3.10+](https://www.python.org/downloads/windows/)** (free, needed for the watchdog and optional head tracker):
   - In the installer, check **Add python.exe to PATH** and keep the **py launcher** (`py.exe` / `pyw.exe`) enabled.
6. **Audeze Maxwell Firmware** (optional if already up to date):
   - Head tracking requires Maxwell firmware **v56 or newer**. Update dongle and headset via the [Audeze software page](https://www.audeze.com/pages/audeze-software) if needed. The separate Audeze ASIO driver is not required because FlexASIO uses Windows WASAPI.
7. **Optional: [maxwell-cutoff-fix](https://github.com/inoahguy02/maxwell-cutoff-fix/releases)** (`maxwell-fix.exe`):
   - Prevents the Maxwell from cutting off the first second of audio after idle pauses (example config in `config/maxwell-fix-config.json`).

## Setup

### 1. VB-Audio Virtual Cable & Windows Sound (`mmsys.cpl`)

1. Run `VBCABLE_ControlPanel.exe` as Administrator and check:
   - **Internal Sampling Rate:** `48000 Hz`
   - **Max Latency:** `7168`
2. Press `Win + R`, open **`mmsys.cpl`**, and configure the devices:
   - **Playback (`Wiedergabe`):**
     - Right-click **`CABLE In 16ch (VB-Audio Virtual Cable)`** -> **Disable** (`Deaktivieren`).
       Newer VB-Cable builds (2024+) put `CABLE Input` and `CABLE In 16ch` on the same WDM wave pin. If any app holds a session on `CABLE In 16ch` (which defaults to 2-channel stereo), `CABLE Input` stays silent.
     - Right-click **`CABLE Input (VB-Audio Virtual Cable)`** -> set as **Default Device** and **Default Communication Device**.
     - Select **`CABLE Input`** -> **Configure** (`Konfigurieren`) -> **7.1 Surround** (enable all speakers).
     - Select **`CABLE Input`** -> **Properties -> Advanced**: **24 bit, 48000 Hz**. Set **Spatial Sound** to **Off**.
     - Select **`Speakers / Lautsprecher (Game-Audeze Maxwell)`** -> **Properties -> Advanced**: **24 bit, 48000 Hz**. Keep **Spatial Sound** and **Audio Enhancements** turned **Off**.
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

1. Turn on your Audeze Maxwell so `Game-Audeze Maxwell` is active in Windows.
2. Copy `cantabile/Maxwell_Mobius_7.1_Setup.cantabileSong` into your setup folder (for example `C:\maxwell_nx\`).
3. Open **Cantabile 4 Lite**, select the free **Lite** edition if prompted, and configure **Tools -> Options**:
   - **Audio Engine:** Driver `ASIO - FlexASIO`, Sample Rate `48000 Hz`, Buffer Size `512`
   - **Plugin Options:** VST3 path `C:\Program Files\Common Files\VST3` (run **Tools -> Scan Plugin Folders** afterward)
   - **Audio Ports:**
     - Create input port **`7.1 Surround`** (8 channels, FlexASIO `IN 0` to `IN 7`, see table below)
     - Map output port **`Main Speakers`** (Stereo, FlexASIO `OUT 0 FL` and `OUT 1 FR`)
   - **General / Startup:**
     - Turn on **Show Tray Icon** and **Minimize to Tray**
     - Turn **off** **Prompt before exit** (needed so the watchdog can close Cantabile without a popup)
     - Set **Startup Song** to **Last Song**
4. Open `Maxwell_Mobius_7.1_Setup.cantabileSong` and check the routing:
   `7.1 Surround` -> `NX 7.1/Stereo 1 (seven dot one In)` -> `NX 7.1/Stereo 1 (Stereo Out)` -> `Main Speakers`.
   - *Different Waves version:* The included song references `WaveShell1-VST3 17.9_x64.vst3`. If Waves Central installed another version (e.g. `17.10` or `18.x`), add `NX 7.1/Stereo` from your WaveShell in Cantabile, wire `7.1 Surround` -> `seven dot one In` and `Stereo Out` -> `Main Speakers`, and save with `Ctrl+S`.
   - Open the **Waves NX** UI and pick your **Headphone EQ** (for example `Audeze Mobius`).
5. Test 7.1 in `mmsys.cpl` (`CABLE Input` -> **Configure -> Test**). All 8 channels should show up on the Waves NX input meters.

### 4. Autostart & Auto-Reconnect (`maxwell-cantabile-watchdog.py`)

When the Maxwell is off, the USB dongle sets `Game-Audeze Maxwell` to `NOTPRESENT`. Starting Cantabile on login fails with FlexASIO `Error code 13104`, and turning the headset off and back on stalls FlexASIO until Cantabile restarts.

Instead of putting the Cantabile song in `shell:startup`, run `scripts/maxwell-cantabile-watchdog.py` in the background:

1. Copy `scripts/maxwell-cantabile-watchdog.py` (and `scripts/Start_Watchdog_Debug.bat` if you want a console view) next to `Maxwell_Mobius_7.1_Setup.cantabileSong` (e.g. `C:\maxwell_nx\`).
2. Create a startup shortcut in `shell:startup` pointing to `pyw.exe` so no console window pops up:
   ```powershell
   $sh = New-Object -ComObject WScript.Shell
   $sc = $sh.CreateShortcut("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Maxwell_Cantabile_Watchdog.lnk")
   $sc.TargetPath = (Get-Command pyw).Source
   $sc.Arguments = '"C:\maxwell_nx\maxwell-cantabile-watchdog.py"'
   $sc.WorkingDirectory = 'C:\maxwell_nx'
   $sc.Save()
   ```
3. Behavior:
   - **PC boots with headset off:** The watchdog waits until `Game-Audeze Maxwell` becomes `ACTIVE`, then starts Cantabile minimized (`/minimized /headless`).
   - **Headset turned off and back on:** If Cantabile sits in the tray, the watchdog closes it after 3 s offline and starts it again ~2 s after the headset reconnects.
   - **Manual close:** If you close Cantabile yourself while the headset stays on, the watchdog leaves it closed (pass `--keep-alive` if you want it reopened).
   - **Check status or stop:**
     ```powershell
     py C:\maxwell_nx\maxwell-cantabile-watchdog.py --status
     py C:\maxwell_nx\maxwell-cantabile-watchdog.py --stop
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

Launch it on demand via `scripts/Start_Headtracker.bat` or PowerShell (leave it out of autostart if you do not want head tracking active all the time):

```powershell
python windows\scripts\maxwell-headtracker.py
# Live angle output:
python windows\scripts\maxwell-headtracker.py --debug
```

- **First run:** Leave the headset still on your desk for ~1.5 s. If it moves, calibration retries. The script saves gyro bias to `%USERPROFILE%\.maxwell-headtracker\bias.json` and adjusts it while the headset sits still.
- **Auto-centering (on by default):** After your head stays still for 1.5 s, yaw eases back toward center (similar to the Mobius 3D Auto mode) so yaw offsets from fast head turns do not stick. Pass `--no-auto-center` (or set `"auto_center": false` in `%USERPROFILE%\.maxwell-headtracker\config.json`) to keep the virtual room fixed.
- **In Waves NX:** Pick **`Audeze Maxwell`** from the head-tracker dropdown.

### Controls

- **In the console:**
  - `R`: Recenter ("Sweet Spot")
  - `A`: Toggle yaw auto-centering on/off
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
