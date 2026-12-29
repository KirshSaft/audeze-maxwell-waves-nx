#!/usr/bin/env bash
# Workaround for the Maxwell dongle ignoring PipeWire's restored ALSA volume
# on login or USB reconnect: nudge the sink volume by 1% and restore it so
# the hardware applies the saved level.
set -u

SINK="alsa_output.usb-Audeze_LLC_Audeze_Maxwell_Dongle_0000000000000000-01.analog-stereo"
SUB_PID=""

cleanup() {
    [ -n "$SUB_PID" ] && kill "$SUB_PID" 2>/dev/null || true
    exit 0
}
trap cleanup TERM INT

sync_volume() {
    local vol_line pct nudge
    vol_line=$(LC_ALL=C pactl get-sink-volume "$SINK" 2>/dev/null) || return 0
    pct=$(printf '%s\n' "$vol_line" | grep -oE '[0-9]+%' | head -n1 | tr -d '%')
    [ -n "$pct" ] || return 0

    if [ "$pct" -gt 0 ]; then
        nudge=$((pct - 1))
    else
        nudge=1
    fi

    pactl set-sink-volume "$SINK" "${nudge}%" 2>/dev/null || return 0
    sleep 0.15
    pactl set-sink-volume "$SINK" "${pct}%" 2>/dev/null || true
}

# Wait up to 30s at login for PipeWire & Maxwell Dongle
for _ in $(seq 1 30); do
    if LC_ALL=C pactl get-sink-volume "$SINK" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

sleep 2
sync_volume
sleep 5
sync_volume

# Re-sync whenever a sink is (re-)added (e.g. USB reconnect / wakeup)
coproc SUB_PROC { exec env LC_ALL=C pactl subscribe; }
SUB_PID=$SUB_PROC_PID

last_sync=0
while IFS= read -r -u "${SUB_PROC[0]}" line; do
    case "$line" in
        *"Event 'new' on sink "*)
            now=$(date +%s)
            if [ $((now - last_sync)) -ge 2 ]; then
                sleep 1.5
                sync_volume
                last_sync=$(date +%s)
            fi
            ;;
    esac
done
