# Windows Setup – Audeze Maxwell + Waves NX 7.1 (Audeze HQ + loopMIDI + Cantabile)

Scripts for receiving Audeze Maxwell head-tracking data from **Audeze HQ** (OSC `/ypr`) and forwarding it via a virtual MIDI port (**loopMIDI**) to **Cantabile** / **Waves NX**.

## Included Files

- **`maxwell_osc.py` / `maxwell_osc.pyw`** – Listens for OSC `/ypr` messages (`127.0.0.1:8000`) sent by Audeze HQ and maps Yaw, Pitch, and Roll to MIDI CC 16, 17, and 18 on the `MaxwellTracker` loopMIDI port.
- **`Audeze_AutoClicker.pyw`** – Launches `AudezeHQ.exe`, enables head tracking via automated click (adjust the X/Y coordinates to match your monitor), and hides the window.
- **`Toggle_Audeze.bat`** – Shows or hides the hidden Audeze HQ window on demand.

## Dependencies (Python)

```powershell
pip install mido python-rtmidi python-osc pyautogui
```
