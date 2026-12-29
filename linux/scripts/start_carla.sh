#!/bin/bash
# Put the Bottles Wine 9 runner first on PATH so yabridge loads WaveShell with it
export PATH="$HOME/.local/share/bottles/runners/soda-9.0-1/bin:$PATH"
# Pin PipeWire quantum to 512/48000 so Waves NX and Discord do not fight over buffer size
export PIPEWIRE_LATENCY="512/48000"
exec carla "$@"
