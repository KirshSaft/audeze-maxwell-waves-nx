import subprocess
import time
import pyautogui

# Start the Audeze HQ application.
# Update the file path below if your Audeze HQ is installed in a different directory!
subprocess.Popen(r"C:\Program Files (x86)\Audeze\AudezeHQ\AudezeHQ.exe")

# You can increase this value (in seconds) if your PC takes longer to open the app.
time.sleep(6)

# You MUST change the 'x' and 'y' coordinates below to match the exact button location on your specific monitor!
pyautogui.click(x=1240, y=551)
time.sleep(1)

# Save the Window ID (HWND) to a temporary text file BEFORE hiding it.
# This acts as a reference so the separate toggle script can find the hidden app later.
save_hwnd_cmd = 'powershell -command "(Get-Process \'AudezeHQ\' | Where-Object {$_.MainWindowHandle -ne 0} | Select-Object -First 1).MainWindowHandle.ToString() | Out-File -FilePath $env:TEMP\\audeze_hwnd.txt -Encoding ascii"'
subprocess.run(save_hwnd_cmd, shell=True)

# Hide the window completely from the screen and taskbar (Zombie mode / 0).
hide_cmd = 'powershell -windowstyle hidden -command "$txt = (Get-Content $env:TEMP\\audeze_hwnd.txt).Trim(); if ($txt) { $hwnd = [IntPtr][int64]$txt; $code = \'[DllImport(\\"user32.dll\\")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);\'; $w = Add-Type -MemberDefinition $code -Name \'W\' -PassThru; $w::ShowWindow($hwnd, 0) }"'
subprocess.run(hide_cmd, shell=True)