import mido
from pythonosc import dispatcher, osc_server

# 1. Find and open the virtual MIDI port
ports = mido.get_output_names()
print(f"Found MIDI ports on your system: {ports}")

try:
    # Look for the port created in loopMIDI
    port_name = [p for p in ports if 'MaxwellTracker' in p][0]
    midi_out = mido.open_output(port_name)
    print(f"--> Successfully connected to: {port_name} <--\n")
except IndexError:
    print("ERROR: No loopMIDI port named 'MaxwellTracker' found! Please open loopMIDI and create it.")
    exit()

# 2. Receive OSC data and convert angles to MIDI CC
def send_midi(address, *args):
    if len(args) >= 3:
        yaw, pitch, roll = args[0], args[1], args[2]

        # Map head-tracking angles (-180..180 deg) to MIDI Control Change range (0..127)
        midi_yaw = int(max(0, min(127, ((yaw + 180) / 360) * 127)))
        midi_pitch = int(max(0, min(127, ((pitch + 180) / 360) * 127)))
        midi_roll = int(max(0, min(127, ((roll + 180) / 360) * 127)))

        # Send MIDI Control Change (CC) messages on CC 16 (Yaw), CC 17 (Pitch), CC 18 (Roll)
        midi_out.send(mido.Message('control_change', control=16, value=midi_yaw))
        midi_out.send(mido.Message('control_change', control=17, value=midi_pitch))
        midi_out.send(mido.Message('control_change', control=18, value=midi_roll))

        print(f"MIDI sent -> Yaw (CC16): {midi_yaw:3d} | Pitch (CC17): {midi_pitch:3d} | Roll (CC18): {midi_roll:3d}")

# 3. Start local OSC server
disp = dispatcher.Dispatcher()
disp.map("/ypr", send_midi)

ip = "127.0.0.1"
port = 8000

print(f"Listening for Audeze Maxwell OSC data on {ip}:{port}...")
print("Move your head! (Press CTRL+C to quit)")

try:
    server = osc_server.ThreadingOSCUDPServer((ip, port), disp)
    server.serve_forever()
except KeyboardInterrupt:
    print("\nTranslator stopped.")
