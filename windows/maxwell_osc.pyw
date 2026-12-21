import mido
from pythonosc import dispatcher, osc_server

# ==========================================
# 1. FIND AND OPEN THE VIRTUAL MIDI PORT
# ==========================================
# You need to install the free software 'loopMIDI'.
# Open loopMIDI and create a new port exactly named 'MaxwellTracker' before running this script!
ports = mido.get_output_names()
print(f"Found MIDI ports on your system: {ports}")

try:
    # Searches for the exact port name you created in loopMIDI
    port_name = [p for p in ports if 'MaxwellTracker' in p][0]
    midi_out = mido.open_output(port_name)
    print(f"--> Successfully connected to: {port_name} <--\n")
except IndexError:
    print("ERROR: loopMIDI port not found!")
    print("Please open loopMIDI, create a port named 'MaxwellTracker', and restart this script.")
    exit()

# ==========================================
# 2. RECEIVE DATA AND CONVERT TO MIDI
# ==========================================
def send_midi(address, *args):
    if len(args) >= 3:
        yaw, pitch, roll = args[0], args[1], args[2]
        
        # Math Magic: We map the head tracking angles (-180 to 180 degrees) 
        # into the standard MIDI Control Change value range (0 to 127).
        midi_yaw = int(max(0, min(127, ((yaw + 180) / 360) * 127)))
        midi_pitch = int(max(0, min(127, ((pitch + 180) / 360) * 127)))
        midi_roll = int(max(0, min(127, ((roll + 180) / 360) * 127)))
        
        # your head movements using the 'MIDI Learn' function. 
        # This script sends Yaw to CC 16, Pitch to CC 17, and Roll to CC 18.
        midi_out.send(mido.Message('control_change', control=16, value=midi_yaw))
        midi_out.send(mido.Message('control_change', control=17, value=midi_pitch))
        midi_out.send(mido.Message('control_change', control=18, value=midi_roll))
        
        
        print(f"MIDI sent -> Yaw (CC16): {midi_yaw:3d} | Pitch (CC17): {midi_pitch:3d} | Roll (CC18): {midi_roll:3d}")

# ==========================================
# 3. START THE LOCAL OSC SERVER
# ==========================================
disp = dispatcher.Dispatcher()
# Listens to the "/ypr" (Yaw, Pitch, Roll) address sent by the Audeze HQ app
disp.map("/ypr", send_midi)

# Ensure these match the IP and UDP Port set in your Audeze HQ Head Tracking settings!
ip = "127.0.0.1"
port = 8000

print(f"Listening for Audeze Maxwell data on {ip}:{port}...")
print("Move your head! (Press CTRL+C to quit)")

try:
    server = osc_server.ThreadingOSCUDPServer((ip, port), disp)
    server.serve_forever()
except KeyboardInterrupt:
    print("\nTranslator stopped.")