# Audeze Maxwell + Waves NX 7.1 (Linux & Windows)

Linux and Windows 11 configs and scripts for running Waves NX Virtual Mix Room (7.1) with 3DOF head tracking on an Audeze Maxwell. This recreates the Audeze Mobius 3D audio and head-tracking setup on the Maxwell.

> This repo holds only custom scripts, wrappers, and config files. You still need your own copies and licenses for Waves NX, WaveShell, Cantabile, VB-Cable, and FlexASIO.

## Repo Layout

```text
audeze-maxwell-waves-nx/
├── linux/
│   ├── autostart/
│   │   └── carla-surround.desktop
│   ├── pipewire/
│   │   ├── pipewire-pulse.conf.d/50-virtual-71.conf
│   │   ├── pipewire.conf.d/60-maxwell-bridge.conf
│   │   └── pipewire.conf.d/60-mobius-eq.conf.optional
│   ├── scripts/
│   │   ├── maxwell-headtracker.py
│   │   ├── maxwell-volume-sync.sh
│   │   └── start_carla.sh
│   ├── systemd/
│   │   ├── maxwell-headtracker.service
│   │   └── maxwell-volume-sync.service
│   ├── vst3-wrapper/
│   │   └── waves-nx71-vst3-wrapper.c
│   ├── yabridge/
│   │   └── yabridge.toml
│   └── README.md
├── windows/
│   ├── cantabile/
│   │   └── Maxwell_Mobius_7.1_Setup.cantabileSong
│   ├── config/
│   │   ├── FlexASIO.toml
│   │   └── maxwell-fix-config.json
│   ├── scripts/
│   │   ├── Start_Headtracker.bat
│   │   ├── Start_Watchdog_Debug.bat
│   │   ├── maxwell-cantabile-watchdog.py
│   │   └── maxwell-headtracker.py
│   └── README.md
├── .gitignore
└── LICENSE
```

## What's in Here

- **`linux/`**: PipeWire, Carla, and yabridge setup for Waves NX V17.x (VST3), plus an optional 10-band PipeWire Mobius EQ for V13.
  - PipeWire output bridge with `node.linger = true` so Carla stays linked when you turn the headset off and back on.
  - Volume sync script for the Maxwell dongle on login and USB reconnect.
  - Small C wrapper (`Waves_NX_71_V17.vst3`) to expose `NX 7.1/Stereo` in Carla 2.5.x, plus a `yabridge.toml` tweak for HiDPI (`editor_disable_host_scaling = true`).
  - Optional 3DOF head tracker (`maxwell-headtracker.py`) that reads 50 Hz IMU packets from `/dev/hidraw*` and writes to Waves NX shared memory.
- **`windows/`**: Windows 11 setup with VB-Audio Virtual Cable, FlexASIO, Cantabile 4 Lite, and Waves NX V17.9 (VST3).
  - 7.1 audio chain (`CABLE Input` -> `CABLE Output` -> `FlexASIO` -> `Cantabile / Waves NX 7.1` -> `Game-Audeze Maxwell`).
  - `FlexASIO.toml`, the Cantabile 7.1 song file, and an example `maxwell-fix` config.
  - Background watchdog (`maxwell-cantabile-watchdog.py`) that starts Cantabile once the headset turns on and restarts it if you power-cycle the headset.
  - Optional 3DOF head tracker (`maxwell-headtracker.py`) using Win32 HID and Waves NX shared memory.

Check `linux/README.md` and `windows/README.md` for the setup steps.
