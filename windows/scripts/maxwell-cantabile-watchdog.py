#!/usr/bin/env python3
"""
Watchdog for Audeze Maxwell + FlexASIO + Cantabile 4 Lite on Windows 11.

When the headset turns off or switches between the wireless dongle and USB-C
cable, Windows transitions the audio endpoints between DEVICE_STATE_ACTIVE (1)
and DEVICE_STATE_NOTPRESENT (4). FlexASIO fails on boot (Error 13104) or drops
its WASAPI stream, and Cantabile Lite does not reconnect on its own.

This script polls Core Audio (IMMDeviceEnumerator) for the active Audeze Maxwell
Game endpoint (wireless dongle or USB-C), updates [output] device in
%USERPROFILE%\\FlexASIO.toml when switching modes, and starts or restarts
Cantabile minimized. If you close Cantabile by hand while the headset stays on,
it stays closed unless you pass --keep-alive.

Usage:
  pyw maxwell-cantabile-watchdog.py           # background (autostart)
  py  maxwell-cantabile-watchdog.py --debug   # foreground with logs
  py  maxwell-cantabile-watchdog.py --status  # print device & Cantabile status
  py  maxwell-cantabile-watchdog.py --stop    # stop running instance
"""

import argparse
import ctypes
from ctypes import wintypes
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_DIR = Path.home() / ".maxwell-headtracker"
CONFIG_FILE = CONFIG_DIR / "watchdog.json"
LOG_FILE = CONFIG_DIR / "watchdog.log"
MAX_LOG_BYTES = 256 * 1024

DEFAULT_CANTABILE_CANDIDATES = [
    Path(r"C:\Program Files\Topten Software\Cantabile 4.0\Cantabile.exe"),
    Path(r"C:\Program Files\Topten Software\Cantabile 3.0\Cantabile.exe"),
]
DEFAULT_SONG_NAME = "Maxwell_Mobius_7.1_Setup.cantabileSong"
FLEXASIO_TOML_PATH = Path.home() / "FlexASIO.toml"

# Maxwell USB IDs: PS/Xbox dongles (4B19/4B18) and direct USB-C headset (4B1A/4B1E).
# MI_04 is the Game audio endpoint; MI_01 is Chat.
MAXWELL_DONGLE_PIDS = ("pid_4b19", "pid_4b18")
MAXWELL_USB_PIDS = ("pid_4b1a", "pid_4b1e")

MUTEX_NAME = "Local\\MaxwellCantabileWatchdog_Mutex"
EVENT_STOP = "Local\\MaxwellCantabileWatchdog_Stop"

# Core Audio COM constants (mmdeviceapi.h / audiopolicy.h)
DEVICE_STATE_ACTIVE = 0x00000001
DEVICE_STATEMASK_ALL = 0x0000000F
E_RENDER = 0
CLSCTX_ALL = 23
STGM_READ = 0
VT_LPWSTR = 31
AUDIO_SESSION_STATE_ACTIVE = 1

# Timing thresholds for polling, reconnect debounce, and process shutdown
POLL_INTERVAL_S = 0.5
SETTLE_ONLINE_S = 2.0
OFFLINE_CLOSE_DELAY_S = 3.0
CLOSE_TIMEOUT_S = 8.0
VERIFY_SESSION_TIMEOUT_S = 25.0

# Win32 and Core Audio COM bindings

kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)
user32 = ctypes.WinDLL("user32.dll", use_last_error=True)
ole32 = ctypes.OleDLL("ole32.dll")

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0x00000000
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_SYNCHRONIZE = 0x00100000
WM_CLOSE = 0x0010
SMTO_ABORTIFHUNG = 0x0002
COINIT_APARTMENTTHREADED = 0x2


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def make_guid(d1: int, d2: int, d3: int, d4: tuple[int, ...]) -> GUID:
    return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4))


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.WORD),
        ("r1", wintypes.WORD),
        ("r2", wintypes.WORD),
        ("r3", wintypes.WORD),
        ("pwszVal", ctypes.c_void_p),
        ("pad", ctypes.c_void_p),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


CLSID_MMDeviceEnumerator = make_guid(0xBCDE0395, 0xE52F, 0x467C, (0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E))
IID_IMMDeviceEnumerator = make_guid(0xA95664D2, 0x9614, 0x4F35, (0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6))
IID_IAudioSessionManager2 = make_guid(0x77AA99A0, 0x1BD6, 0x484F, (0x8B, 0xC7, 0x2C, 0x65, 0x4C, 0x9A, 0x9B, 0x6F))
IID_IAudioSessionControl2 = make_guid(0xBFB7FF88, 0x7239, 0x4FC9, (0x8F, 0xA2, 0x07, 0xC9, 0x50, 0xBE, 0x9C, 0x6D))
PKEY_Device_FriendlyName = PROPERTYKEY(
    make_guid(0xA45C254E, 0xDF1C, 0x4EFD, (0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0)), 14
)
# PKEY_Device_InstanceId / parent hardware ID on the audio endpoint (contains VID_3329&PID_...&MI_04)
PKEY_Endpoint_ParentId = PROPERTYKEY(
    make_guid(0xB3F8FA53, 0x0004, 0x438E, (0x90, 0x03, 0x51, 0xA4, 0x6E, 0x13, 0x9B, 0xFC)), 2
)

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.SetEvent.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
ole32.CoInitializeEx.restype = ctypes.c_long
ole32.CoUninitialize.argtypes = []
ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
]
ole32.CoCreateInstance.restype = ctypes.c_long
ole32.PropVariantClear.argtypes = [ctypes.POINTER(PROPVARIANT)]
ole32.PropVariantClear.restype = ctypes.c_long


def _vcall(obj: ctypes.c_void_p, index: int, restype, *argtypes):
    """Invoke a COM vtable slot by index without pulling in comtypes."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return lambda *args: fn(obj, *args)


def _release(obj: ctypes.c_void_p | None):
    """Call IUnknown::Release (vtable slot 2)."""
    if obj and obj.value:
        try:
            _vcall(obj, 2, wintypes.ULONG)()
        except Exception:
            pass


class Logger:
    def __init__(self, to_console: bool):
        self.to_console = to_console
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def log(self, level: str, msg: str):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] [{level}] {msg}"
        if self.to_console:
            print(line, flush=True)
        try:
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
                tail = LOG_FILE.read_text(encoding="utf-8", errors="ignore")[-MAX_LOG_BYTES // 2 :]
                LOG_FILE.write_text(tail, encoding="utf-8")
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def read_flexasio_output_device() -> str | None:
    """Parse [output] device = \"...\" from %USERPROFILE%\\FlexASIO.toml if present."""
    if not FLEXASIO_TOML_PATH.exists():
        return None
    section = ""
    try:
        for raw_line in FLEXASIO_TOML_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip().lower()
                continue
            if section == "output" and "=" in line:
                k, v = line.split("=", 1)
                if k.strip().lower() == "device":
                    val = v.strip().strip('"').strip("'")
                    if val:
                        return val
    except OSError:
        pass
    return None


def update_flexasio_output_device(device_name: str, logger: Logger) -> bool:
    """Update [output] device in %USERPROFILE%\\FlexASIO.toml if it differs from device_name."""
    if not FLEXASIO_TOML_PATH.exists():
        logger.log("warn", f"{FLEXASIO_TOML_PATH} not found; cannot update FlexASIO output device.")
        return False

    escaped = device_name.replace("\\", "\\\\").replace('"', '\\"')
    new_line = f'device = "{escaped}"'

    try:
        text = FLEXASIO_TOML_PATH.read_text(encoding="utf-8", errors="ignore")
    except OSError as e:
        logger.log("error", f"Could not read {FLEXASIO_TOML_PATH}: {e}")
        return False

    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    section = ""
    output_header_idx: int | None = None
    device_line_idx: int | None = None
    current_val: str | None = None

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.split("#", 1)[0].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().lower()
            if section == "output":
                output_header_idx = idx
            continue
        if section == "output" and "=" in stripped:
            k, v = stripped.split("=", 1)
            if k.strip().lower() == "device":
                device_line_idx = idx
                current_val = v.strip().strip('"').strip("'")
                break

    if current_val == device_name:
        return False

    if device_line_idx is not None:
        lines[device_line_idx] = new_line
    elif output_header_idx is not None:
        lines.insert(output_header_idx + 1, new_line)
    else:
        lines.extend(["", "[output]", new_line])

    try:
        FLEXASIO_TOML_PATH.write_text(newline.join(lines) + newline, encoding="utf-8")
        logger.log("info", f"Updated FlexASIO.toml [output] device -> '{device_name}'")
        return True
    except OSError as e:
        logger.log("error", f"Could not write {FLEXASIO_TOML_PATH}: {e}")
        return False


def resolve_cantabile_exe(override: str | None) -> Path | None:
    if override:
        p = Path(override)
        return p if p.exists() else None
    for cand in DEFAULT_CANTABILE_CANDIDATES:
        if cand.exists():
            return cand
    return None


def resolve_song_path(override: str | None) -> Path | None:
    if override:
        p = Path(override)
        return p if p.exists() else None
    candidates = [
        SCRIPT_DIR / DEFAULT_SONG_NAME,
        SCRIPT_DIR.parent / "cantabile" / DEFAULT_SONG_NAME,
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def load_config() -> dict:
    cfg: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg = data
        except Exception:
            pass
    return cfg


def get_cantabile_pids() -> list[int]:
    """Return PIDs of all running Cantabile.exe processes."""
    pids: list[int] = []
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE:
        return pids
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                if entry.szExeFile.lower() == "cantabile.exe":
                    pids.append(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return pids


def get_cantabile_windows(pids: list[int]) -> list[tuple[int, bool, str]]:
    """Return (hwnd, is_visible, title) for top-level Cantabile windows."""
    if not pids:
        return []
    pid_set = set(pids)
    found: list[tuple[int, bool, str]] = []

    def _cb(hwnd, _lparam):
        p = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value in pid_set:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value
            # Skip Cantabile's hidden DDE helper window ("Cantabile3")
            if "Cantabile" in title and title != "Cantabile3":
                vis = bool(user32.IsWindowVisible(hwnd))
                found.append((int(hwnd), vis, title))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return found


def _score_maxwell_endpoint(name: str, parent_id: str, device_match: str | None) -> int:
    """
    Return a match priority (> 0) for a render endpoint, or 0 if it does not match.
    In auto mode (device_match is None), prefers Maxwell Dongle Game (MI_04) and falls
    back to direct USB-C Maxwell Game (MI_04), skipping the Chat endpoints (MI_01).
    """
    nl = name.lower()
    pl = parent_id.lower()

    if device_match:
        return 100 if device_match.lower() in nl else 0

    if "vid_3329" in pl:
        if "mi_01" in pl:
            return 0  # Chat endpoint
        is_game = "mi_04" in pl
        if any(pid in pl for pid in MAXWELL_DONGLE_PIDS):
            return 100 if is_game else 60
        if any(pid in pl for pid in MAXWELL_USB_PIDS):
            return 90 if is_game else 50
        return 40 if is_game else 0

    # Fallback name matching if the parent hardware ID property is unavailable
    if "game-audeze maxwell" in nl:
        return 80
    if "usb-audeze maxwell" in nl and "chat" not in nl and "(2-" not in nl:
        return 70
    return 0


def _read_prop_str(p_store: ctypes.c_void_p, key: PROPERTYKEY) -> str:
    pv = PROPVARIANT()
    if _vcall(p_store, 5, ctypes.c_long, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(
        ctypes.byref(key), ctypes.byref(pv)
    ) == 0:
        val = ctypes.wstring_at(pv.pwszVal) if (pv.vt == VT_LPWSTR and pv.pwszVal) else ""
        ole32.PropVariantClear(ctypes.byref(pv))
        return val
    return ""


def inspect_audio_endpoint(device_match: str | None, cantabile_pids: list[int]) -> tuple[bool, int | None, str | None, bool]:
    """
    Query Windows Core Audio render endpoints for the active Audeze Maxwell Game output
    (wireless dongle or direct USB-C) or a user-specified substring.
    Returns:
      (is_active, device_state, matched_friendly_name, cantabile_has_active_session)
    """
    pid_set = set(cantabile_pids)

    p_enum = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(CLSID_MMDeviceEnumerator),
        None,
        CLSCTX_ALL,
        ctypes.byref(IID_IMMDeviceEnumerator),
        ctypes.byref(p_enum),
    )
    if hr != 0 or not p_enum.value:
        return False, None, None, False

    p_col = ctypes.c_void_p()
    try:
        # IMMDeviceEnumerator::EnumAudioEndpoints (slot 3)
        hr = _vcall(p_enum, 3, ctypes.c_long, wintypes.UINT, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
            E_RENDER, DEVICE_STATEMASK_ALL, ctypes.byref(p_col)
        )
        if hr != 0 or not p_col.value:
            return False, None, None, False

        # IMMDeviceCollection::GetCount (slot 3)
        cnt = wintypes.UINT(0)
        _vcall(p_col, 3, ctypes.c_long, ctypes.POINTER(wintypes.UINT))(ctypes.byref(cnt))

        best_active: tuple[int, int, str, bool] | None = None
        best_offline: tuple[int, int, str] | None = None

        for i in range(cnt.value):
            p_dev = ctypes.c_void_p()
            # IMMDeviceCollection::Item (slot 4)
            if _vcall(p_col, 4, ctypes.c_long, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(i, ctypes.byref(p_dev)) != 0:
                continue
            try:
                # IMMDevice::GetState (slot 6)
                state = wintypes.DWORD(0)
                _vcall(p_dev, 6, ctypes.c_long, ctypes.POINTER(wintypes.DWORD))(ctypes.byref(state))

                # IMMDevice::OpenPropertyStore (slot 4) -> IPropertyStore::GetValue (slot 5)
                p_store = ctypes.c_void_p()
                name = ""
                parent_id = ""
                if _vcall(p_dev, 4, ctypes.c_long, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
                    STGM_READ, ctypes.byref(p_store)
                ) == 0 and p_store.value:
                    try:
                        name = _read_prop_str(p_store, PKEY_Device_FriendlyName)
                        parent_id = _read_prop_str(p_store, PKEY_Endpoint_ParentId)
                    finally:
                        _release(p_store)

                if not name:
                    continue

                score = _score_maxwell_endpoint(name, parent_id, device_match)
                if score <= 0:
                    continue

                is_active = (state.value == DEVICE_STATE_ACTIVE)
                if not is_active:
                    if best_offline is None or score > best_offline[0]:
                        best_offline = (score, int(state.value), name)
                    continue

                # Check whether Cantabile holds an active WASAPI render session on this endpoint
                has_session = False
                if pid_set:
                    p_mgr = ctypes.c_void_p()
                    # IMMDevice::Activate (slot 3) -> IAudioSessionManager2
                    if _vcall(
                        p_dev, 3, ctypes.c_long,
                        ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                    )(ctypes.byref(IID_IAudioSessionManager2), CLSCTX_ALL, None, ctypes.byref(p_mgr)) == 0 and p_mgr.value:
                        try:
                            p_se = ctypes.c_void_p()
                            # IAudioSessionManager2::GetSessionEnumerator (slot 5)
                            if _vcall(p_mgr, 5, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(p_se)) == 0 and p_se.value:
                                try:
                                    # IAudioSessionEnumerator::GetCount (slot 3) / GetSession (slot 4)
                                    sc = ctypes.c_int(0)
                                    _vcall(p_se, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(ctypes.byref(sc))
                                    for j in range(sc.value):
                                        p_sc = ctypes.c_void_p()
                                        if _vcall(p_se, 4, ctypes.c_long, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                                            j, ctypes.byref(p_sc)
                                        ) != 0 or not p_sc.value:
                                            continue
                                        try:
                                            # QueryInterface (slot 0) for IAudioSessionControl2
                                            p_sc2 = ctypes.c_void_p()
                                            if _vcall(
                                                p_sc, 0, ctypes.c_long,
                                                ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p),
                                            )(ctypes.byref(IID_IAudioSessionControl2), ctypes.byref(p_sc2)) == 0 and p_sc2.value:
                                                try:
                                                    # GetState (slot 3) and GetProcessId (slot 14)
                                                    sstate = ctypes.c_int(0)
                                                    spid = wintypes.DWORD(0)
                                                    _vcall(p_sc2, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(ctypes.byref(sstate))
                                                    _vcall(p_sc2, 14, ctypes.c_long, ctypes.POINTER(wintypes.DWORD))(ctypes.byref(spid))
                                                    if spid.value in pid_set and sstate.value == AUDIO_SESSION_STATE_ACTIVE:
                                                        has_session = True
                                                        break
                                                finally:
                                                    _release(p_sc2)
                                        finally:
                                            _release(p_sc)
                                finally:
                                    _release(p_se)
                        finally:
                            _release(p_mgr)

                if best_active is None or score > best_active[0]:
                    best_active = (score, int(state.value), name, has_session)
            finally:
                _release(p_dev)

        if best_active is not None:
            return True, best_active[1], best_active[2], best_active[3]
        if best_offline is not None:
            return False, best_offline[1], best_offline[2], False
        return False, None, None, False
    finally:
        _release(p_col)
        _release(p_enum)


def close_cantabile_cleanly(logger: Logger, timeout_s: float = CLOSE_TIMEOUT_S):
    """Ask Cantabile to exit via WM_CLOSE, falling back to TerminateProcess if CoreEngine hangs."""
    pids = get_cantabile_pids()
    if not pids:
        return

    logger.log("info", f"Closing Cantabile (PIDs={pids})...")
    windows = get_cantabile_windows(pids)
    for hwnd, _vis, _title in windows:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

    # CoreEngine waits ~5 s when FlexASIO loses its WASAPI stream, so give it up to 8 s
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not get_cantabile_pids():
            logger.log("info", "Cantabile exited.")
            return
        time.sleep(0.25)

    remaining = get_cantabile_pids()
    if remaining:
        logger.log("warn", f"Cantabile did not exit within {timeout_s:.1f}s (CoreEngine timeout); terminating PIDs={remaining}.")
        for pid in remaining:
            h = kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_SYNCHRONIZE, False, pid)
            if h:
                try:
                    kernel32.TerminateProcess(h, 0)
                    kernel32.WaitForSingleObject(h, 3000)
                finally:
                    kernel32.CloseHandle(h)


def launch_cantabile(cantabile_exe: Path, song_path: Path, logger: Logger):
    # /minimized puts Cantabile into the tray; /headless suppresses FlexASIO error dialogs
    cmd = [str(cantabile_exe), "/minimized", "/headless", str(song_path)]
    logger.log("info", f"Launching Cantabile minimized: {' '.join(cmd)}")
    subprocess.Popen(
        cmd,
        cwd=str(song_path.parent),
        close_fds=True,
    )


def signal_stop_event() -> bool:
    h = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, EVENT_STOP)
    if not h:
        return False
    try:
        return bool(kernel32.SetEvent(h))
    finally:
        kernel32.CloseHandle(h)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Audeze Maxwell -> Cantabile 4 Lite Auto-Reconnect Watchdog")
    parser.add_argument("--cantabile", type=str, default=None, help="Path to Cantabile.exe")
    parser.add_argument("--song", type=str, default=None, help="Path to Maxwell_Mobius_7.1_Setup.cantabileSong")
    parser.add_argument("--device", type=str, default=None, help="Override output device substring (default: auto-detect Maxwell Dongle or USB-C Game endpoint)")
    parser.add_argument("--settle", type=float, default=SETTLE_ONLINE_S, help="Seconds to wait after headset connects before starting Cantabile")
    parser.add_argument("--keep-alive", action="store_true", help="Also restart Cantabile if closed manually while headset is active")
    parser.add_argument("--debug", action="store_true", help="Print verbose logs to console")
    parser.add_argument("--status", action="store_true", help="Print current Maxwell & Cantabile status and exit")
    parser.add_argument("--stop", action="store_true", help="Stop a running watchdog instance and exit")
    args = parser.parse_args()

    if args.stop:
        ok = signal_stop_event()
        print("[info] Sent stop signal to watchdog." if ok else "[warn] No running watchdog instance found.")
        return

    cfg = load_config()
    cantabile_exe = resolve_cantabile_exe(args.cantabile or cfg.get("cantabile_exe"))
    song_path = resolve_song_path(args.song or cfg.get("song_path"))
    raw_device = args.device or cfg.get("device")
    device_match: str | None = None if (not raw_device or str(raw_device).lower() == "auto") else str(raw_device)
    settle_s = float(cfg.get("settle_seconds", args.settle))
    keep_alive = bool(args.keep_alive or cfg.get("keep_alive", False))

    ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    try:
        if args.status:
            pids = get_cantabile_pids()
            active, state, name, has_session = inspect_audio_endpoint(device_match, pids)
            wins = get_cantabile_windows(pids)
            print(f"Target device filter : {device_match or 'auto (Maxwell Dongle + USB-C Game)'}")
            print(f"FlexASIO.toml output : {read_flexasio_output_device() or '(not set)'}")
            print(f"Matched endpoint     : {name or '(not found)'}")
            print(f"Endpoint state       : {state} ({'ACTIVE' if active else 'OFFLINE/NOTPRESENT'})")
            print(f"Cantabile exe        : {cantabile_exe or '(not found)'}")
            print(f"Song file            : {song_path or '(not found)'}")
            print(f"Cantabile PIDs       : {pids}")
            print(f"Cantabile visible    : {any(v for _, v, _ in wins)}")
            print(f"Active WASAPI session: {has_session}")
            return

        to_console = args.debug or (sys.stdout is not None and sys.stdout.isatty())
        logger = Logger(to_console=to_console)

        if not cantabile_exe:
            logger.log("error", "Cantabile.exe not found. Pass --cantabile or install Cantabile 4.")
            sys.exit(1)
        if not song_path:
            logger.log("error", f"{DEFAULT_SONG_NAME} not found. Pass --song or place it next to this script.")
            sys.exit(1)

        # Allow only one watchdog process per Windows user session
        mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            logger.log("info", "Watchdog is already running; exiting duplicate instance.")
            if mutex:
                kernel32.CloseHandle(mutex)
            return

        ev_stop = kernel32.CreateEventW(None, False, False, EVENT_STOP)
        running = True

        def on_stop(_signum, _frame):
            nonlocal running
            running = False

        signal.signal(signal.SIGINT, on_stop)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, on_stop)
        signal.signal(signal.SIGTERM, on_stop)

        logger.log(
            "info",
            f"Watchdog started | device='{device_match or 'auto (Dongle + USB-C)'}' | song='{song_path}' | settle={settle_s:.1f}s | keep_alive={keep_alive}",
        )

        pids = get_cantabile_pids()
        active, state, name, has_session = inspect_audio_endpoint(device_match, pids)
        logger.log("info", f"Initial state: endpoint='{name}' active={active} (state={state}) | cantabile_pids={pids} | session={has_session}")

        prev_active = active
        prev_active_name = name if active else None
        want_connect = False
        online_since: float | None = None
        offline_since: float | None = None
        closed_on_offline = False

        if not active:
            want_connect = True
            offline_since = time.monotonic()
            logger.log("info", "Headset is offline at startup -> waiting for Maxwell Dongle or USB-C endpoint to become ACTIVE...")
        elif not has_session:
            want_connect = True
            online_since = time.monotonic() - settle_s  # already active, skip the settle delay
            logger.log("info", f"Headset is ACTIVE ('{name}') at startup, but Cantabile has no active audio session -> starting/restarting Cantabile...")
        else:
            logger.log("info", f"Headset is ACTIVE ('{name}') and Cantabile already has an active WASAPI session. Monitoring...")

        def should_stop() -> bool:
            if not running:
                return True
            if ev_stop and kernel32.WaitForSingleObject(ev_stop, 0) == WAIT_OBJECT_0:
                return True
            return False

        def reconnect_cantabile() -> bool:
            """Update FlexASIO.toml if needed, restart Cantabile minimized, and wait for a WASAPI session."""
            for attempt in (1, 2):
                if should_stop():
                    return False

                cur_pids = get_cantabile_pids()
                cur_active, _st, cur_name, cur_sess = inspect_audio_endpoint(device_match, cur_pids)
                if not cur_active or not cur_name:
                    logger.log("info", "Headset went offline before Cantabile launch; aborting reconnect.")
                    return False
                if cur_sess:
                    logger.log("info", f"Cantabile already connected to '{cur_name}'.")
                    return True

                if cur_pids:
                    close_cantabile_cleanly(logger)
                    time.sleep(0.5)

                # Point FlexASIO to whichever Maxwell Game endpoint is active (Dongle vs USB-C)
                update_flexasio_output_device(cur_name, logger)
                launch_cantabile(cantabile_exe, song_path, logger)

                deadline = time.monotonic() + VERIFY_SESSION_TIMEOUT_S
                while time.monotonic() < deadline:
                    if should_stop():
                        return False
                    time.sleep(0.5)
                    check_pids = get_cantabile_pids()
                    c_active, _cst, c_name, c_sess = inspect_audio_endpoint(device_match, check_pids)
                    if not c_active:
                        logger.log("info", "Headset disconnected while waiting for Cantabile session.")
                        return False
                    if c_name != cur_name:
                        logger.log("info", f"Active Maxwell endpoint switched during launch ('{cur_name}' -> '{c_name}'); retrying...")
                        break
                    if c_sess:
                        logger.log("info", f"Cantabile audio session ACTIVE on '{c_name}' (PIDs={check_pids}). Reconnect complete!")
                        return True

                if attempt == 1:
                    logger.log("warn", "Cantabile did not establish an active WASAPI session in time; retrying once...")
                    time.sleep(2.0)

            logger.log("error", "Cantabile failed to acquire an active WASAPI session after retry.")
            return False

        try:
            while not should_stop():
                now = time.monotonic()
                pids = get_cantabile_pids()
                active, state, name, has_session = inspect_audio_endpoint(device_match, pids)

                if active != prev_active:
                    if active:
                        logger.log("info", f"Headset CONNECTED ('{name}', state={state}). Settling for {settle_s:.1f}s...")
                        online_since = now
                        offline_since = None
                        closed_on_offline = False
                        want_connect = True
                    else:
                        logger.log("info", f"Headset DISCONNECTED ('{name}', state={state}).")
                        offline_since = now
                        online_since = None
                        closed_on_offline = False
                        want_connect = True
                    prev_active = active
                    prev_active_name = name if active else None
                elif active and name != prev_active_name:
                    # Direct switch between Dongle and USB-C without an offline gap
                    logger.log("info", f"Headset output switched ('{prev_active_name}' -> '{name}'). Settling for {settle_s:.1f}s...")
                    prev_active_name = name
                    online_since = now
                    want_connect = True

                # Close tray-only Cantabile after 3 s offline so FlexASIO does not hang on reconnect
                if not active and offline_since is not None and not closed_on_offline:
                    if (now - offline_since) >= OFFLINE_CLOSE_DELAY_S:
                        if pids:
                            wins = get_cantabile_windows(pids)
                            any_visible = any(vis for _, vis, _ in wins)
                            if not any_visible:
                                logger.log("info", "Headset offline and Cantabile is in tray -> closing Cantabile.")
                                close_cantabile_cleanly(logger)
                            else:
                                logger.log("info", "Headset offline, but Cantabile window is visible -> leaving open until reconnect.")
                        closed_on_offline = True

                if active and want_connect and online_since is not None:
                    if (now - online_since) >= settle_s:
                        ok = reconnect_cantabile()
                        if ok:
                            want_connect = False
                        else:
                            # Back off 15 s if the headset is still online after a failed reconnect
                            cur_active, _, _, _ = inspect_audio_endpoint(device_match, get_cantabile_pids())
                            if cur_active:
                                online_since = time.monotonic() + 15.0
                            else:
                                prev_active = False
                                offline_since = time.monotonic()
                                online_since = None

                elif active and keep_alive and not has_session and not pids:
                    logger.log("info", "keep_alive enabled and Cantabile is not running -> relaunching...")
                    want_connect = True
                    online_since = now

                time.sleep(POLL_INTERVAL_S)
        finally:
            logger.log("info", "Watchdog stopped.")
            if ev_stop:
                kernel32.CloseHandle(ev_stop)
            if mutex:
                kernel32.CloseHandle(mutex)
    finally:
        ole32.CoUninitialize()


if __name__ == "__main__":
    main()
