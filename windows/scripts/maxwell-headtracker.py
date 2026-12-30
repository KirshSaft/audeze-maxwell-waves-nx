#!/usr/bin/env python3
"""
3DOF head tracker for Audeze Maxwell -> Waves NX on Windows.

Reads 50 Hz IMU packets (HID Report ID 0x03) from the Maxwell dongle over Win32 HID,
runs a Madgwick AHRS filter, and writes quaternions to Waves NX shared memory
(%LOCALAPPDATA%\\Waves Audio\\boost_waves_interprocess\\).

Console keys:
  R : recenter ("Sweet Spot")
  A : toggle yaw auto-centering on/off
  C : recalibrate gyro bias (~1.5 s still)
  Q : quit (or Ctrl+C)

CLI flags for a running instance:
  python maxwell-headtracker.py --recenter
  python maxwell-headtracker.py --recalibrate
  python maxwell-headtracker.py --stop
"""

import argparse
import ctypes
from ctypes import wintypes
import json
import math
import mmap
import msvcrt
import os
import signal
import struct
import sys
import time
from pathlib import Path

# Audeze USB VID and Maxwell dongle/headset PIDs; the RACE/IMU channel sits on usage page 0xFF13
VENDOR_ID = 0x3329
PRODUCT_IDS = {0x4B19, 0x4B18, 0x4B1A, 0x4B1E}
VENDOR_USAGE_PAGE = 0xFF13

# Sensor scaling constants from Audeze HQ
GYRO_SCALE_RAD = 0.0006108652381980154  # 0.035 deg/s -> rad/s
ACCEL_SCALE_G = 6.1e-5                  # 0.061 mg/LSB
DEFAULT_RATE_HZ = 50
DEFAULT_BETA = 0.033

# Skip accelerometer gravity feedback when linear acceleration pulls |a| away from 1g
ACCEL_GATE_MIN_G = 0.8
ACCEL_GATE_MAX_G = 1.2

# Mobius-style yaw auto-centering defaults (active after head stays still)
DEFAULT_AUTO_CENTER = True
DEFAULT_AUTO_CENTER_DELAY_S = 1.5
DEFAULT_AUTO_CENTER_TAU_S = 6.0
AUTO_CENTER_STILL_RAD_S = 0.12
AUTO_CENTER_MAX_RATE_RAD_S = math.radians(15.0)

# Waves NX shared memory layout:
# 1) NxSharedMemoryName_v2 (0x202C = 8236 bytes): device list & status
# 2) wvExtMem_SMNX         (0x0310 =  784 bytes): DSP pose + tracking rate
#    15 slots * 48 bytes (0x30):
#      +0x00 float frame_counter
#      +0x04 float qw, +0x08 float qx, +0x0c float qy, +0x10 float qz
#      +0x14 float pos_x, +0x18 float pos_y, +0x1c float pos_z
#      +0x20 float tracking_rate_fps (> 0.0 required for DSP to accept pose)
#      +0x24 float yaw_deg, +0x28 float pitch_deg, +0x2c float roll_deg
SHM_SIZE = 0x202C
SMNX_SIZE = 0x0310
SMNX_SLOT_STRIDE = 0x30
SHM_SLOT = 1               # Slots 1..7 = IMU Trackers
SHM_SLOT_STRIDE = 0x208    # 520 bytes per device slot
SHM_POSE_BASE = 0x1E78     # 15 * 0x208
SHM_POSE_STRIDE = 0x1C     # 7 float32: qw, qx, qy, qz, x, y, z

DEVICE_NAME = b"Audeze Maxwell"
DEVICE_ID = b"audeze-maxwell-imu"

LOCALAPPDATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))

# Keep config/bias out of %APPDATA% so MS Store Python MSIX virtualization does not hide them
CONFIG_DIR = Path.home() / ".maxwell-headtracker"
BIAS_FILE = CONFIG_DIR / "bias.json"
CONFIG_FILE = CONFIG_DIR / "config.json"

# Calibration and stillness bias tracking (ZUPT) thresholds in raw gyro LSB (1 LSB = 0.035 deg/s)
CALIB_MAX_SPREAD_LSB = 90
CALIB_MAX_ABS_MEAN_LSB = 250
ZUPT_WINDOW_SAMPLES = 25   # ~0.5 s at 50 Hz
ZUPT_MAX_SPREAD_LSB = 35
ZUPT_MAX_DEV_LSB = 60
ZUPT_ALPHA = 0.008

EVENT_RECENTER = "Local\\MaxwellHeadtracker_Recenter"
EVENT_CALIBRATE = "Local\\MaxwellHeadtracker_Calibrate"
EVENT_STOP = "Local\\MaxwellHeadtracker_Stop"

DEFAULT_BIAS = [0.0, 0.0, 0.0]

# Default sensor-to-NX axis mapping (pure SO(3) rotation, det = +1 in raw IMU frame):
# On Maxwell, gravity sits on -Y_raw (ay ~ -16000), so Z_nx = -Y_raw (+1g up).
# X_nx = -Z_raw, Y_nx = +X_raw, Z_nx = -Y_raw -> (-Z) x (+X) = -Y = Z_nx (right-handed).
DEFAULT_AXIS_MAP = {
    "x": [2, -1],   # Roll  <- -Z_raw
    "y": [0, 1],    # Pitch <- +X_raw
    "z": [1, -1],   # Yaw   <- -Y_raw (+1g up)
    "invert_yaw": False,
    "invert_pitch": False,
    "invert_roll": False,
    "beta": DEFAULT_BETA,
    "rate_hz": DEFAULT_RATE_HZ,
    "auto_center": DEFAULT_AUTO_CENTER,
    "auto_center_delay_s": DEFAULT_AUTO_CENTER_DELAY_S,
    "auto_center_tau_s": DEFAULT_AUTO_CENTER_TAU_S,
}

# Win32 HID & Event bindings

setupapi = ctypes.WinDLL("setupapi.dll", use_last_error=True)
hid_dll = ctypes.WinDLL("hid.dll", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32.dll", use_last_error=True)

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
ERROR_IO_PENDING = 997
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
EVENT_MODIFY_STATE = 0x0002


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.ULONG),
        ("VendorID", wintypes.USHORT),
        ("ProductID", wintypes.USHORT),
        ("VersionNumber", wintypes.USHORT),
    ]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT),
        ("UsagePage", wintypes.USHORT),
        ("InputReportByteLength", wintypes.USHORT),
        ("OutputReportByteLength", wintypes.USHORT),
        ("FeatureReportByteLength", wintypes.USHORT),
        ("Reserved", wintypes.USHORT * 17),
        ("NumberLinkCollectionNodes", wintypes.USHORT),
        ("NumberInputButtonCaps", wintypes.USHORT),
        ("NumberInputValueCaps", wintypes.USHORT),
        ("NumberInputDataIndices", wintypes.USHORT),
        ("NumberOutputButtonCaps", wintypes.USHORT),
        ("NumberOutputValueCaps", wintypes.USHORT),
        ("NumberOutputDataIndices", wintypes.USHORT),
        ("NumberFeatureButtonCaps", wintypes.USHORT),
        ("NumberFeatureValueCaps", wintypes.USHORT),
        ("NumberFeatureDataIndices", wintypes.USHORT),
    ]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


hid_dll.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
hid_dll.HidD_GetAttributes.argtypes = [wintypes.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
hid_dll.HidD_GetAttributes.restype = wintypes.BOOLEAN
hid_dll.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
hid_dll.HidD_GetPreparsedData.restype = wintypes.BOOLEAN
hid_dll.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hid_dll.HidD_FreePreparsedData.restype = wintypes.BOOLEAN
hid_dll.HidD_SetNumInputBuffers.argtypes = [wintypes.HANDLE, wintypes.ULONG]
hid_dll.HidD_SetNumInputBuffers.restype = wintypes.BOOLEAN
hid_dll.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid_dll.HidP_GetCaps.restype = wintypes.LONG

setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)
]
setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
]
setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE
]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.ReadFile.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(OVERLAPPED)
]
kernel32.ReadFile.restype = wintypes.BOOL
kernel32.WriteFile.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(OVERLAPPED)
]
kernel32.WriteFile.restype = wintypes.BOOL
kernel32.GetOverlappedResult.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(wintypes.DWORD), wintypes.BOOL
]
kernel32.GetOverlappedResult.restype = wintypes.BOOL
kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED)]
kernel32.CancelIoEx.restype = wintypes.BOOL
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.SetEvent.restype = wintypes.BOOL
kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
kernel32.ResetEvent.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


def signal_named_event(name: str) -> bool:
    h = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not h:
        return False
    try:
        return bool(kernel32.SetEvent(h))
    finally:
        kernel32.CloseHandle(h)


def find_maxwell_hid_path() -> tuple[str, int, int] | None:
    """Find the vendor HID path for the Maxwell dongle or headset."""
    hid_guid = GUID()
    hid_dll.HidD_GetHidGuid(ctypes.byref(hid_guid))
    hdev = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(hid_guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if not hdev or hdev == INVALID_HANDLE_VALUE:
        return None

    fallback = None
    try:
        idx = 0
        # Win32 SP_DEVICE_INTERFACE_DETAIL_DATA_W fixed header size is 8 bytes on 64-bit, 6 on 32-bit
        detail_cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
        while True:
            did = SP_DEVICE_INTERFACE_DATA()
            did.cbSize = ctypes.sizeof(did)
            if not setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(hid_guid), idx, ctypes.byref(did)):
                break
            idx += 1

            req = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(did), None, 0, ctypes.byref(req), None)
            if req.value == 0:
                continue

            buf = ctypes.create_string_buffer(req.value)
            ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0] = detail_cb_size
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                hdev, ctypes.byref(did), buf, req.value, None, None
            ):
                continue

            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            if f"vid_{VENDOR_ID:04x}" not in path.lower():
                continue

            h = kernel32.CreateFileW(
                path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
            )
            if h == INVALID_HANDLE_VALUE:
                continue

            try:
                attr = HIDD_ATTRIBUTES()
                attr.Size = ctypes.sizeof(attr)
                if not hid_dll.HidD_GetAttributes(h, ctypes.byref(attr)):
                    continue
                if attr.VendorID != VENDOR_ID or attr.ProductID not in PRODUCT_IDS:
                    continue

                ppd = ctypes.c_void_p()
                if not hid_dll.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
                    continue
                try:
                    caps = HIDP_CAPS()
                    hid_dll.HidP_GetCaps(ppd, ctypes.byref(caps))
                finally:
                    hid_dll.HidD_FreePreparsedData(ppd)

                # Prefer the vendor RACE/IMU interface (UsagePage 0xFF13) over media/telephony collections
                in_len = int(caps.InputReportByteLength)
                out_len = int(caps.OutputReportByteLength)
                if caps.UsagePage == VENDOR_USAGE_PAGE and out_len >= 12 and in_len >= 14:
                    return path, in_len, out_len
                if out_len >= 62 and in_len >= 14 and fallback is None:
                    fallback = (path, in_len, out_len)
            finally:
                kernel32.CloseHandle(h)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)

    return fallback


class Win32HidDevice:
    """Overlapped Win32 HID reader/writer."""

    def __init__(self, path: str, in_len: int, out_len: int):
        self.path = path
        self.in_len = max(62, in_len)
        self.out_len = max(62, out_len)
        self.handle = kernel32.CreateFileW(
            path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            None,
        )
        if self.handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise OSError(f"CreateFileW failed (WinError {err}) for {path}")

        hid_dll.HidD_SetNumInputBuffers(self.handle, 64)
        self._read_event = kernel32.CreateEventW(None, True, False, None)
        self._write_event = kernel32.CreateEventW(None, True, False, None)
        self._read_buf = ctypes.create_string_buffer(self.in_len)
        self._read_ov = OVERLAPPED()
        self._read_ov.hEvent = self._read_event
        self._read_pending = False

    def write(self, data: bytes, timeout_ms: int = 500):
        padded = data.ljust(self.out_len, b"\x00")[: self.out_len]
        kernel32.ResetEvent(self._write_event)
        ov = OVERLAPPED()
        ov.hEvent = self._write_event
        written = wintypes.DWORD(0)
        ok = kernel32.WriteFile(self.handle, padded, len(padded), ctypes.byref(written), ctypes.byref(ov))
        if not ok:
            err = ctypes.get_last_error()
            if err != ERROR_IO_PENDING:
                raise OSError(f"WriteFile failed (WinError {err})")
            wait = kernel32.WaitForSingleObject(self._write_event, timeout_ms)
            if wait != WAIT_OBJECT_0:
                kernel32.CancelIoEx(self.handle, ctypes.byref(ov))
                raise OSError(f"WriteFile timeout (wait={wait})")
            if not kernel32.GetOverlappedResult(self.handle, ctypes.byref(ov), ctypes.byref(written), False):
                err = ctypes.get_last_error()
                raise OSError(f"WriteFile GetOverlappedResult failed (WinError {err})")

    def read(self, timeout_ms: int = 200) -> bytes | None:
        # Keep the same overlapped ReadFile pending across timeouts so we do not drop HID reports
        nread = wintypes.DWORD(0)
        if not self._read_pending:
            kernel32.ResetEvent(self._read_event)
            self._read_ov = OVERLAPPED()
            self._read_ov.hEvent = self._read_event
            ok = kernel32.ReadFile(
                self.handle, self._read_buf, self.in_len, ctypes.byref(nread), ctypes.byref(self._read_ov)
            )
            if ok:
                return self._read_buf.raw[: nread.value]
            err = ctypes.get_last_error()
            if err != ERROR_IO_PENDING:
                raise OSError(f"ReadFile failed (WinError {err})")
            self._read_pending = True

        wait = kernel32.WaitForSingleObject(self._read_event, timeout_ms)
        if wait == WAIT_TIMEOUT:
            return None
        if wait != WAIT_OBJECT_0:
            self._read_pending = False
            raise OSError(f"ReadFile wait failed (wait={wait})")

        self._read_pending = False
        if not kernel32.GetOverlappedResult(self.handle, ctypes.byref(self._read_ov), ctypes.byref(nread), False):
            err = ctypes.get_last_error()
            raise OSError(f"ReadFile GetOverlappedResult failed (WinError {err})")
        return self._read_buf.raw[: nread.value]

    def close(self):
        if self.handle and self.handle != INVALID_HANDLE_VALUE:
            if self._read_pending:
                kernel32.CancelIoEx(self.handle, ctypes.byref(self._read_ov))
                self._read_pending = False
            kernel32.CloseHandle(self.handle)
            self.handle = INVALID_HANDLE_VALUE
        if self._read_event:
            kernel32.CloseHandle(self._read_event)
            self._read_event = None
        if self._write_event:
            kernel32.CloseHandle(self._write_event)
            self._write_event = None


# IMU protocol, math, and Madgwick AHRS


def make_imu_cmd(enable: bool, rate_hz: int) -> bytes:
    """Build the 62-byte Airoha RACE HID report 0x06 to toggle the IMU stream."""
    pkt = bytearray(62)
    # Bit 7 enables streaming; lower bits set the sample rate in Hz (1..60)
    val = (0x80 | max(1, min(60, rate_hz))) if enable else 0x00
    pkt[:12] = bytes([0x06, 0x09, 0x80, 0x05, 0x5A, 0x05, 0x00, 0x00, 0x09, 0x2E, 0x00, val])
    return bytes(pkt)


def quat_mul(a: tuple[float, float, float, float], b: tuple[float, float, float, float]):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def quat_conj(q: tuple[float, float, float, float]):
    return (q[0], -q[1], -q[2], -q[3])


def quat_norm(q: tuple[float, float, float, float]):
    n = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3])
    if n < 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def quat_to_nx_euler_deg(q: tuple[float, float, float, float]) -> tuple[float, float, float]:
    """Yaw, pitch, roll in degrees matching NX.dll."""
    qw, qx, qy, qz = q
    rad2deg = 180.0 / math.pi
    roll = math.atan2(-2.0 * (qy * qz - qw * qx), qw * qw - qx * qx - qy * qy + qz * qz) * rad2deg
    sp = max(-1.0, min(1.0, 2.0 * (qw * qy + qx * qz)))
    pitch = -math.asin(sp) * rad2deg
    yaw = math.atan2(-2.0 * (qx * qy - qw * qz), qw * qw + qx * qx - qy * qy - qz * qz) * rad2deg
    return yaw, pitch, roll


class MadgwickAHRS:
    """6-DOF Madgwick IMU orientation filter (gravity + gyro fusion)."""

    def __init__(self, beta: float = DEFAULT_BETA):
        self.beta = beta
        self.q = [1.0, 0.0, 0.0, 0.0]
        self.initialized = False

    def reset(self):
        self.q = [1.0, 0.0, 0.0, 0.0]
        self.initialized = False

    def init_from_accel(self, ax: float, ay: float, az: float):
        """Set initial pitch/roll from gravity to skip warm-up drift."""
        norm = math.sqrt(ax * ax + ay * ay + az * az)
        if norm < 1e-6:
            return
        ax /= norm
        ay /= norm
        az /= norm
        if az < -0.9999:
            self.q = [0.0, 1.0, 0.0, 0.0]
        else:
            w = 1.0 + az
            x = ay
            y = -ax
            z = 0.0
            n = math.sqrt(w * w + x * x + y * y + z * z)
            self.q = [w / n, x / n, y / n, z / n]
        self.initialized = True

    def update(self, gx: float, gy: float, gz: float, ax: float, ay: float, az: float, dt: float):
        q0, q1, q2, q3 = self.q

        # Integrate gyro using an exact axis-angle rotation step so fast turns do not overshoot
        w_norm = math.sqrt(gx * gx + gy * gy + gz * gz)
        if w_norm > 1e-9:
            half = 0.5 * w_norm * dt
            s = math.sin(half) / w_norm
            dq = (math.cos(half), gx * s, gy * s, gz * s)
            nq0, nq1, nq2, nq3 = quat_mul((q0, q1, q2, q3), dq)
        else:
            nq0, nq1, nq2, nq3 = q0, q1, q2, q3

        # Apply gravity correction only when |a| is near 1g so sudden head jolts do not skew orientation
        anorm = math.sqrt(ax * ax + ay * ay + az * az)
        if ACCEL_GATE_MIN_G <= anorm <= ACCEL_GATE_MAX_G:
            ax /= anorm
            ay /= anorm
            az /= anorm

            _2q0 = 2.0 * q0
            _2q1 = 2.0 * q1
            _2q2 = 2.0 * q2
            _2q3 = 2.0 * q3
            _4q0 = 4.0 * q0
            _4q1 = 4.0 * q1
            _4q2 = 4.0 * q2
            _8q1 = 8.0 * q1
            _8q2 = 8.0 * q2
            q0q0 = q0 * q0
            q1q1 = q1 * q1
            q2q2 = q2 * q2
            q3q3 = q3 * q3

            s0 = _4q0 * q2q2 + _2q2 * ax + _4q0 * q1q1 - _2q1 * ay
            s1 = _4q1 * q3q3 - _2q3 * ax + 4.0 * q0q0 * q1 - _2q0 * ay - _4q1 + _8q1 * q1q1 + _8q1 * q2q2 + _4q1 * az
            s2 = 4.0 * q0q0 * q2 + _2q0 * ax + _4q2 * q3q3 - _2q3 * ay - _4q2 + _8q2 * q1q1 + _8q2 * q2q2 + _4q2 * az
            s3 = 4.0 * q1q1 * q3 - _2q1 * ax + 4.0 * q2q2 * q3 - _2q2 * ay

            snorm = math.sqrt(s0 * s0 + s1 * s1 + s2 * s2 + s3 * s3)
            if snorm > 1e-12:
                step = self.beta * dt / snorm
                nq0 -= s0 * step
                nq1 -= s1 * step
                nq2 -= s2 * step
                nq3 -= s3 * step

        qnorm = math.sqrt(nq0 * nq0 + nq1 * nq1 + nq2 * nq2 + nq3 * nq3)
        if qnorm > 1e-12:
            self.q = [nq0 / qnorm, nq1 / qnorm, nq2 / qnorm, nq3 / qnorm]

        return tuple(self.q)


# Waves NX shared memory writer (boost_waves_interprocess)


def find_nx_shm_dir() -> Path | None:
    shm_dir = LOCALAPPDATA_DIR / "Waves Audio" / "boost_waves_interprocess"
    v2 = shm_dir / "NxSharedMemoryName_v2"
    if v2.exists() and v2.stat().st_size >= SHM_SIZE:
        return shm_dir
    return None


class NxSharedMemoryWriter:
    """Maps and updates slot 1 of Waves NX's NxSharedMemoryName_v2 and wvExtMem_SMNX files."""

    def __init__(self):
        self.v2_file = None
        self.v2_map: mmap.mmap | None = None
        self.smnx_file = None
        self.smnx_map: mmap.mmap | None = None
        self.shm_dir: Path | None = None
        self.frame_counter: float = 0.0
        self._open_all()

    def _open_all(self):
        self.close()
        self.shm_dir = find_nx_shm_dir()
        if not self.shm_dir:
            return

        v2_path = self.shm_dir / "NxSharedMemoryName_v2"
        if v2_path.exists() and v2_path.stat().st_size >= SHM_SIZE:
            try:
                self.v2_file = open(v2_path, "r+b")
                self.v2_map = mmap.mmap(self.v2_file.fileno(), SHM_SIZE, access=mmap.ACCESS_WRITE)
            except OSError as e:
                print(f"[warn] Could not map {v2_path}: {e}", file=sys.stderr, flush=True)

        smnx_path = self.shm_dir / "wvExtMem_SMNX"
        if smnx_path.exists() and smnx_path.stat().st_size >= SMNX_SIZE:
            try:
                self.smnx_file = open(smnx_path, "r+b")
                self.smnx_map = mmap.mmap(self.smnx_file.fileno(), SMNX_SIZE, access=mmap.ACCESS_WRITE)
            except OSError as e:
                print(f"[warn] Could not map {smnx_path}: {e}", file=sys.stderr, flush=True)

    def refresh_if_needed(self):
        if self.v2_map is None or self.smnx_map is None:
            self._open_all()

    def set_device_status(self, connected: bool, fps: int):
        if self.v2_map is None:
            return
        slot_off = SHM_SLOT * SHM_SLOT_STRIDE
        name_buf = DEVICE_NAME.ljust(256, b"\x00")[:256]
        id_buf = DEVICE_ID.ljust(256, b"\x00")[:256]
        meta = struct.pack("<B3xI", 1 if connected else 0, max(0, int(fps)))
        self.v2_map[slot_off : slot_off + 256] = name_buf
        self.v2_map[slot_off + 256 : slot_off + 512] = id_buf
        self.v2_map[slot_off + 512 : slot_off + 520] = meta
        # Mark HeadTracker app running (offset 0x2020 = 1)
        self.v2_map[0x2020] = 1 if connected else 0

    def write_pose(self, q: tuple[float, float, float, float], fps: float):
        if self.v2_map is not None:
            pose_off = SHM_POSE_BASE + SHM_SLOT * SHM_POSE_STRIDE
            packed_v2 = struct.pack("<7f", q[0], q[1], q[2], q[3], 0.0, 0.0, 0.0)
            self.v2_map[pose_off : pose_off + SHM_POSE_STRIDE] = packed_v2

        self.frame_counter += 1.0
        if self.smnx_map is not None:
            yaw, pitch, roll = quat_to_nx_euler_deg(q)
            smnx_off = SHM_SLOT * SMNX_SLOT_STRIDE
            packed_smnx = struct.pack(
                "<12f",
                self.frame_counter,
                q[0], q[1], q[2], q[3],
                0.0, 0.0, 0.0,
                float(fps),
                yaw, pitch, roll,
            )
            self.smnx_map[smnx_off : smnx_off + SMNX_SLOT_STRIDE] = packed_smnx

    def disconnect_clean(self):
        self.write_pose((1.0, 0.0, 0.0, 0.0), 0.0)
        self.set_device_status(False, 0)

    def close(self):
        for obj in (self.v2_map, self.v2_file, self.smnx_map, self.smnx_file):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        self.v2_map = None
        self.v2_file = None
        self.smnx_map = None
        self.smnx_file = None


# Config and bias persistence


def load_config() -> dict:
    cfg = dict(DEFAULT_AXIS_MAP)
    if CONFIG_FILE.exists():
        try:
            user_cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as e:
            print(f"[warn] Could not read {CONFIG_FILE}: {e}", file=sys.stderr, flush=True)
    return cfg


def load_bias() -> list[float] | None:
    if BIAS_FILE.exists():
        try:
            data = json.loads(BIAS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list) and len(data) == 3:
                return [float(x) for x in data]
        except Exception:
            pass
    return None


def save_bias(bias: list[float]):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    BIAS_FILE.write_text(json.dumps(bias, indent=2) + "\n", encoding="utf-8")


def map_vec(raw: tuple[float, float, float], cfg: dict) -> tuple[float, float, float]:
    xi, xs = cfg["x"]
    yi, ys = cfg["y"]
    zi, zs = cfg["z"]
    return (raw[xi] * xs, raw[yi] * ys, raw[zi] * zs)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Audeze Maxwell -> Waves NX 3DOF Head Tracker (Windows)")
    parser.add_argument("--calibrate", action="store_true", help="Force fresh gyro bias calibration on start (1.5s still)")
    parser.add_argument("--auto-center", dest="auto_center", action="store_true", default=None, help="Enable slow yaw auto-centering when head is still (default: on)")
    parser.add_argument("--no-auto-center", dest="auto_center", action="store_false", help="Disable yaw auto-centering (keep room fixed until manual recenter)")
    parser.add_argument("--auto-center-tau", type=float, default=None, help="Yaw auto-centering time constant in seconds (default: 6.0)")
    parser.add_argument("--debug", action="store_true", help="Print live Yaw/Pitch/Roll angles to stdout")
    parser.add_argument("--duration", type=float, default=0.0, help="Run for N seconds then exit (0 = forever)")
    parser.add_argument("--recenter", action="store_true", help="Signal a running instance to recenter (Sweet Spot)")
    parser.add_argument("--recalibrate", action="store_true", help="Signal a running instance to recalibrate gyro bias")
    parser.add_argument("--stop", action="store_true", help="Signal a running instance to stop")
    args = parser.parse_args()

    if args.recenter or args.recalibrate or args.stop:
        if args.recenter:
            ok = signal_named_event(EVENT_RECENTER)
            print("[info] Sent recenter signal." if ok else "[warn] No running maxwell-headtracker instance found.")
        if args.recalibrate:
            ok = signal_named_event(EVENT_CALIBRATE)
            print("[info] Sent recalibrate signal." if ok else "[warn] No running maxwell-headtracker instance found.")
        if args.stop:
            ok = signal_named_event(EVENT_STOP)
            print("[info] Sent stop signal." if ok else "[warn] No running maxwell-headtracker instance found.")
        return

    cfg = load_config()
    rate_hz = int(cfg.get("rate_hz", DEFAULT_RATE_HZ))
    beta = float(cfg.get("beta", DEFAULT_BETA))
    auto_center = bool(cfg.get("auto_center", DEFAULT_AUTO_CENTER)) if args.auto_center is None else args.auto_center
    auto_center_delay_s = max(0.0, float(cfg.get("auto_center_delay_s", DEFAULT_AUTO_CENTER_DELAY_S)))
    auto_center_tau_s = max(0.5, float(args.auto_center_tau if args.auto_center_tau is not None else cfg.get("auto_center_tau_s", DEFAULT_AUTO_CENTER_TAU_S)))
    bias = None if args.calibrate else load_bias()
    need_initial_calib = bias is None
    if bias is None:
        bias = list(DEFAULT_BIAS)

    running = True
    want_recenter = True
    want_calibrate = args.calibrate or need_initial_calib

    def on_stop(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, on_stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, on_stop)
    signal.signal(signal.SIGTERM, on_stop)

    ev_recenter = kernel32.CreateEventW(None, False, False, EVENT_RECENTER)
    ev_calibrate = kernel32.CreateEventW(None, False, False, EVENT_CALIBRATE)
    ev_stop = kernel32.CreateEventW(None, False, False, EVENT_STOP)

    shm = NxSharedMemoryWriter()
    if shm.v2_map is not None:
        print(f"[info] Mapped Waves NX shared memory: {shm.shm_dir}", flush=True)
    else:
        print("[warn] NxSharedMemoryName_v2 not found yet; open Waves NX in Cantabile (will retry automatically).", flush=True)

    is_tty = sys.stdin is not None and sys.stdin.isatty()
    if is_tty:
        ac_state = "ON" if auto_center else "OFF"
        print(
            f"[info] Controls: [R] Recenter | [A] Auto-center ({ac_state}) | [C] Recalibrate gyro | [Q] Quit",
            flush=True,
        )

    ahrs = MadgwickAHRS(beta=beta)
    q_ref_inv = (1.0, 0.0, 0.0, 0.0)
    start_time = time.monotonic()

    hid_dev: Win32HidDevice | None = None
    connected_to_headset = False

    def poll_controls():
        nonlocal running, want_recenter, want_calibrate, auto_center
        if ev_stop and kernel32.WaitForSingleObject(ev_stop, 0) == WAIT_OBJECT_0:
            running = False
        if ev_recenter and kernel32.WaitForSingleObject(ev_recenter, 0) == WAIT_OBJECT_0:
            want_recenter = True
            print("[info] Recenter requested.", flush=True)
        if ev_calibrate and kernel32.WaitForSingleObject(ev_calibrate, 0) == WAIT_OBJECT_0:
            want_calibrate = True
            print("[info] Gyro recalibration requested (keep headset still ~1.5 s)...", flush=True)
        if is_tty:
            while msvcrt.kbhit():
                ch = msvcrt.getwch().lower()
                if ch == "r":
                    want_recenter = True
                    print("[info] Recenter requested (Sweet Spot).", flush=True)
                elif ch == "a":
                    auto_center = not auto_center
                    print(f"[info] Auto-center {'ON' if auto_center else 'OFF'}.", flush=True)
                elif ch == "c":
                    want_calibrate = True
                    print("[info] Gyro recalibration requested (keep headset still ~1.5 s)...", flush=True)
                elif ch in ("q", "\x03"):
                    running = False

    def close_hid(send_disable: bool):
        nonlocal hid_dev, connected_to_headset
        if hid_dev is not None:
            if send_disable:
                try:
                    hid_dev.write(make_imu_cmd(False, rate_hz), timeout_ms=250)
                except OSError:
                    pass
            hid_dev.close()
            hid_dev = None
        if connected_to_headset:
            shm.disconnect_clean()
            connected_to_headset = False

    try:
        while running:
            poll_controls()
            if not running:
                break
            if args.duration > 0 and (time.monotonic() - start_time) >= args.duration:
                break

            shm.refresh_if_needed()

            found = find_maxwell_hid_path()
            if not found:
                if connected_to_headset:
                    shm.disconnect_clean()
                    connected_to_headset = False
                time.sleep(0.5)
                continue

            dev_path, in_len, out_len = found
            try:
                hid_dev = Win32HidDevice(dev_path, in_len, out_len)
            except OSError as e:
                print(f"[warn] Cannot open Maxwell HID device: {e}", file=sys.stderr, flush=True)
                time.sleep(1.0)
                continue

            print(f"[info] Opened Maxwell HID (In={in_len}, Out={out_len}), enabling {rate_hz} Hz IMU stream...", flush=True)
            try:
                hid_dev.write(make_imu_cmd(True, rate_hz))
            except OSError:
                close_hid(False)
                time.sleep(1.0)
                continue

            last_pkt_t = time.monotonic()
            last_enable_t = last_pkt_t
            last_fps_t = last_pkt_t
            last_dbg_t = last_pkt_t
            pkt_in_sec = 0
            measured_fps = rate_hz
            prev_sample_t: float | None = None
            prev_cnt: int | None = None
            still_time = 0.0
            first_packets = 0

            calib_samples: list[tuple[int, int, int]] = []
            calib_target = int(rate_hz * 1.5)
            zupt_buf: list[tuple[int, int, int]] = []

            while running:
                poll_controls()
                if not running:
                    break
                if args.duration > 0 and (time.monotonic() - start_time) >= args.duration:
                    break

                try:
                    pkt = hid_dev.read(timeout_ms=200)
                except OSError:
                    break

                now = time.monotonic()

                if pkt is None:
                    # Headset powered off or asleep?
                    if connected_to_headset and (now - last_pkt_t) > 0.8:
                        print("[info] IMU stream paused (headset off/asleep), waiting for reconnect...", flush=True)
                        shm.disconnect_clean()
                        connected_to_headset = False
                        prev_sample_t = None
                        prev_cnt = None
                        still_time = 0.0
                        ahrs.reset()
                        zupt_buf.clear()
                        want_recenter = True
                    # Periodically re-send enable in case headset just woke up
                    if not connected_to_headset and (now - last_enable_t) >= 2.0:
                        try:
                            hid_dev.write(make_imu_cmd(True, rate_hz), timeout_ms=250)
                            last_enable_t = now
                        except OSError:
                            break
                    continue

                # Report 0x03 layout: 6 signed 16-bit ints (gx, gy, gz, ax, ay, az) + 1-byte counter (0..rate_hz-1)
                if not pkt or pkt[0] != 0x03 or len(pkt) < 14:
                    continue

                gx_r, gy_r, gz_r, ax_r, ay_r, az_r, cnt = struct.unpack_from("<hhhhhhB", pkt, 1)
                last_pkt_t = now

                # Drop the first couple of packets (often contain stale startup spikes)
                if first_packets < 2:
                    first_packets += 1
                    prev_sample_t = now
                    prev_cnt = cnt
                    continue

                if want_calibrate:
                    if not calib_samples:
                        print("[info] Calibrating gyro bias (~1.5 s, keep headset still or place on desk)...", flush=True)
                    calib_samples.append((gx_r, gy_r, gz_r))
                    if len(calib_samples) >= calib_target:
                        spreads = [
                            max(s[i] for s in calib_samples) - min(s[i] for s in calib_samples)
                            for i in range(3)
                        ]
                        means = [
                            sum(s[i] for s in calib_samples) / len(calib_samples)
                            for i in range(3)
                        ]
                        calib_samples.clear()
                        # Reject calibration if the headset moved during the 1.5 s window
                        if max(spreads) > CALIB_MAX_SPREAD_LSB or max(abs(m) for m in means) > CALIB_MAX_ABS_MEAN_LSB:
                            print(
                                f"[warn] Headset moved during calibration (spread={spreads}, mean={[round(m, 1) for m in means]}). "
                                "Keep still for 1.5 s, retrying...",
                                flush=True,
                            )
                        else:
                            bias = means
                            save_bias(bias)
                            want_calibrate = False
                            want_recenter = True
                            zupt_buf.clear()
                            pkt_in_sec = 0
                            last_fps_t = now
                            still_time = 0.0
                            print(f"[info] Gyro calibration saved to {BIAS_FILE}: {[round(b, 3) for b in bias]}", flush=True)
                    prev_sample_t = now
                    prev_cnt = cnt
                    continue

                # Slow bias update while still (ZUPT) to keep yaw from drifting
                zupt_buf.append((gx_r, gy_r, gz_r))
                if len(zupt_buf) > ZUPT_WINDOW_SAMPLES:
                    zupt_buf.pop(0)
                if len(zupt_buf) == ZUPT_WINDOW_SAMPLES:
                    z_spread = max(
                        max(s[i] for s in zupt_buf) - min(s[i] for s in zupt_buf)
                        for i in range(3)
                    )
                    if z_spread <= ZUPT_MAX_SPREAD_LSB:
                        if all(abs((gx_r, gy_r, gz_r)[i] - bias[i]) <= ZUPT_MAX_DEV_LSB for i in range(3)):
                            for i in range(3):
                                bias[i] = (1.0 - ZUPT_ALPHA) * bias[i] + ZUPT_ALPHA * (gx_r, gy_r, gz_r)[i]

                # Derive dt from the headset's hardware sample counter (0..rate_hz-1) to avoid USB burst jitter
                if prev_cnt is not None and 0 <= cnt < rate_hz and 0 <= prev_cnt < rate_hz:
                    steps = (cnt - prev_cnt) % rate_hz
                    if 1 <= steps <= max(5, rate_hz // 5):
                        dt = steps / float(rate_hz)
                    else:
                        dt = (now - prev_sample_t) if prev_sample_t is not None else (1.0 / rate_hz)
                else:
                    dt = (now - prev_sample_t) if prev_sample_t is not None else (1.0 / rate_hz)
                prev_cnt = cnt
                prev_sample_t = now
                dt = max(0.002, min(0.1, dt))

                gx_s = (gx_r - bias[0]) * GYRO_SCALE_RAD
                gy_s = (gy_r - bias[1]) * GYRO_SCALE_RAD
                gz_s = (gz_r - bias[2]) * GYRO_SCALE_RAD

                ax_s = ax_r * ACCEL_SCALE_G
                ay_s = ay_r * ACCEL_SCALE_G
                az_s = az_r * ACCEL_SCALE_G

                gx, gy, gz = map_vec((gx_s, gy_s, gz_s), cfg)
                ax, ay, az = map_vec((ax_s, ay_s, az_s), cfg)

                if not ahrs.initialized:
                    ahrs.init_from_accel(ax, ay, az)
                    q_abs = tuple(ahrs.q)
                    q_ref_inv = quat_conj(q_abs)
                    want_recenter = False
                else:
                    q_abs = ahrs.update(gx, gy, gz, ax, ay, az, dt)

                if want_recenter:
                    q_ref_inv = quat_conj(q_abs)
                    still_time = 0.0
                    want_recenter = False

                # Rotate current pose relative to the recentered "Sweet Spot" orientation
                q_rel = quat_norm(quat_mul(q_ref_inv, q_abs))

                # Optional Mobius-style yaw auto-centering: once the head stays still past the delay,
                # rotate the world reference heading around vertical Z so small yaw offsets settle back to 0.
                if auto_center:
                    w_norm = math.sqrt(gx * gx + gy * gy + gz * gz)
                    if w_norm < AUTO_CENTER_STILL_RAD_S:
                        still_time += dt
                        if still_time >= auto_center_delay_s:
                            raw_yaw_deg, _, _ = quat_to_nx_euler_deg(q_rel)
                            if abs(raw_yaw_deg) > 0.2:
                                yaw_rad = math.radians(raw_yaw_deg)
                                step = yaw_rad * (1.0 - math.exp(-dt / auto_center_tau_s))
                                max_step = AUTO_CENTER_MAX_RATE_RAD_S * dt
                                step = max(-max_step, min(max_step, step))
                                half = -0.5 * step
                                q_ref_inv = quat_norm(quat_mul(q_ref_inv, (math.cos(half), 0.0, 0.0, math.sin(half))))
                                q_rel = quat_norm(quat_mul(q_ref_inv, q_abs))
                    else:
                        still_time = 0.0

                if cfg.get("invert_roll") or cfg.get("invert_pitch") or cfg.get("invert_yaw"):
                    q_rel = (
                        q_rel[0],
                        -q_rel[1] if cfg.get("invert_roll") else q_rel[1],
                        -q_rel[2] if cfg.get("invert_pitch") else q_rel[2],
                        -q_rel[3] if cfg.get("invert_yaw") else q_rel[3],
                    )

                shm.refresh_if_needed()
                if not connected_to_headset:
                    shm.set_device_status(True, measured_fps)
                    connected_to_headset = True
                    print("[info] IMU stream active -> feeding Waves NX (Slot 1: Audeze Maxwell)", flush=True)

                shm.write_pose(q_rel, measured_fps)

                pkt_in_sec += 1
                if now - last_fps_t >= 1.0:
                    measured_fps = max(1, int(round(pkt_in_sec / (now - last_fps_t))))
                    shm.set_device_status(True, measured_fps)
                    pkt_in_sec = 0
                    last_fps_t = now

                if args.debug and (now - last_dbg_t) >= 0.15:
                    yaw, pitch, roll = quat_to_nx_euler_deg(q_rel)
                    print(
                        f"FPS={measured_fps:2d} | Yaw={yaw:+6.1f}°  Pitch={pitch:+6.1f}°  Roll={roll:+6.1f}° | "
                        f"raw_acc=({ax_r:6d},{ay_r:6d},{az_r:6d})",
                        flush=True,
                    )
                    last_dbg_t = now

            close_hid(send_disable=not running)
            if running:
                time.sleep(1.0)
    finally:
        close_hid(send_disable=True)
        shm.disconnect_clean()
        shm.close()
        for ev in (ev_recenter, ev_calibrate, ev_stop):
            if ev:
                kernel32.CloseHandle(ev)
        print("[info] maxwell-headtracker stopped cleanly.", flush=True)


if __name__ == "__main__":
    main()
