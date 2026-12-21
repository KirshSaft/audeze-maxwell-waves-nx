#!/bin/bash
export PATH="$HOME/.local/share/bottles/runners/soda-9.0-1/bin:$PATH"
export PIPEWIRE_LATENCY="512/48000"
exec carla "$@"
