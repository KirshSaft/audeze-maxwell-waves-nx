# Audeze Maxwell + Waves NX 7.1 (Linux & Windows)

Setup, scripts, and configurations for running **Waves NX Virtual Mix Room (7.1 Surround)** with the **Audeze Maxwell** headset on **Linux** and **Windows**.

> **Note:** This repository contains only custom scripts, wrappers, and configuration files. Proprietary software (Waves NX, WaveShell, Audeze HQ, Cantabile) and license files are **not** included and must be properly licensed separately.

---

## Repository Structure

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
│   ├── Audeze_AutoClicker.pyw
│   ├── Toggle_Audeze.bat
│   ├── maxwell_osc.py
│   ├── maxwell_osc.pyw
│   └── README.md
├── .gitignore
└── LICENSE
```

## Overview

- **`linux/`** – Fully native PipeWire / Carla / yabridge setup for **Waves NX V17.x (VST3)** (with an optional native 10-band PipeWire Mobius EQ for V13):
  - Virtual 7.1 surround sink without dry bypass and without Discord quantum conflicts (`512/48000`).
  - Neutral PipeWire output bridge with `node.linger = true` so powering the headset off and back on reconnects automatically.
  - Automatic ALSA volume sync for the Audeze Maxwell Dongle on login and USB reconnect.
  - Single-plugin VST3 wrapper for Carla 2.5.x (`Waves_NX_71_V17.vst3`) plus `yabridge.toml` HiDPI deadlock fix (`editor_disable_host_scaling = true`).
  - Native **3DOF head tracker** (`maxwell-headtracker.py`, 50 Hz directly from `/dev/hidraw*` into Waves NX shared memory, no Audeze HQ required).
- **`windows/`** – Scripts for the Windows 11 setup using **Audeze HQ** (OSC `/ypr`), **loopMIDI**, and **Cantabile**.

See `linux/README.md` and `windows/README.md` for full setup instructions.
