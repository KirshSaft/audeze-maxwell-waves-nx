#!/usr/bin/env python3
"""
3DOF head tracker for Audeze Maxwell -> Waves NX on Linux.

Reads 50 Hz IMU packets (HID Report ID 0x03) from /dev/hidraw*, runs a Madgwick
AHRS filter, and writes quaternions into Waves NX shared memory inside the Wine
prefix.

Signals:
  SIGUSR1: recenter ("Sweet Spot")
  SIGUSR2: recalibrate gyro bias (~1.5 s still)
"""

import argparse
import glob
import json
import math
import mmap
import os
import select
import signal
import struct
import sys
import time
from pathlib import Path

VENDOR_ID = "00003329"
PRODUCT_IDS = {"00004B19", "00004B18", "00004B1A", "00004B1E"}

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

# Calibration and stillness bias tracking (ZUPT) thresholds in raw gyro LSB (1 LSB = 0.035 deg/s)
CALIB_MAX_SPREAD_LSB = 90
CALIB_MAX_ABS_MEAN_LSB = 250
ZUPT_WINDOW_SAMPLES = 25   # ~0.5 s at 50 Hz
ZUPT_MAX_SPREAD_LSB = 35
ZUPT_MAX_DEV_LSB = 60
ZUPT_ALPHA = 0.008

# Waves NX shared memory layouts:
# 1) NxSharedMemoryName_v2 (size = 0x202C = 8236 bytes): device discovery & status
# 2) wvExtMem_SMNX         (size = 0x0310 =  784 bytes): realtime DSP pose + tracking rate
#    15 slots * 48 bytes (0x30):
#      +0x00 float frame_counter
#      +0x04 float qw, +0x08 float qx, +0x0c float qy, +0x10 float qz
#      +0x14 float pos_x, +0x18 float pos_y, +0x1c float pos_z
#      +0x20 float tracking_rate_fps (> 0.0 required for DSP to accept pose!)
#      +0x24 float yaw_deg, +0x28 float pitch_deg, +0x2c float roll_deg
SHM_SIZE = 0x202C
SMNX_SIZE = 0x310
SMNX_SLOT_STRIDE = 0x30
SHM_SLOT = 1               # Slots 1..7 = IMU Trackers
SHM_SLOT_STRIDE = 0x208    # 520 bytes per device slot
SHM_POSE_BASE = 0x1E78     # 15 * 0x208
SHM_POSE_STRIDE = 0x1C     # 7 float32: qw, qx, qy, qz, x, y, z

DEVICE_NAME = b"Audeze Maxwell"
DEVICE_ID = b"audeze-maxwell-imu"

CONFIG_DIR = Path.home() / ".config" / "maxwell-headtracker"
BIAS_FILE = CONFIG_DIR / "bias.json"
CONFIG_FILE = CONFIG_DIR / "config.json"

# Fallback gyro bias if calibration has not yet been saved to bias.json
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


def find_maxwell_hidraw() -> str | None:
    """Locate the /dev/hidraw* node belonging to the Audeze Maxwell Dongle/Headset."""
    for sys_path in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        uevent_path = os.path.join(sys_path, "device", "uevent")
        try:
            text = Path(uevent_path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        hid_id = ""
        for line in text.splitlines():
            if line.startswith("HID_ID="):
                hid_id = line.split("=", 1)[1].strip().upper()
                break
        parts = hid_id.split(":")
        if len(parts) == 3 and parts[1] == VENDOR_ID and parts[2] in PRODUCT_IDS:
            dev = "/dev/" + os.path.basename(sys_path)
            if os.path.exists(dev):
                return dev
    return None


def find_nx_shm_paths() -> list[Path]:
    """Find Waves NX NxSharedMemoryName_v2 files in the Wine prefix."""
    pattern = str(
        Path.home()
        / ".wine/drive_c/users/*/AppData/Local/Waves Audio/boost_waves_interprocess/NxSharedMemoryName_v2"
    )
    paths = [Path(p) for p in sorted(glob.glob(pattern)) if os.path.getsize(p) >= SHM_SIZE]
    return paths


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
    """Compute Yaw, Pitch, Roll in degrees using NX.dll's exact formula (0x18006b8b0)."""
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
        # Gravity in world frame is (0, 0, +1); find shortest-arc quaternion from body accel -> (0, 0, +1)
        # In Madgwick convention: q rotates body -> world, so q * a_body * q^-1 = (0, 0, 1)
        # Cross product a x (0,0,1) = (ay, -ax, 0), dot = az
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


class NxSharedMemoryWriter:
    """Maps and updates slot 1 of Waves NX's NxSharedMemoryName_v2 and wvExtMem_SMNX files."""

    def __init__(self):
        self.fds: list[int] = []
        self.maps: list[mmap.mmap] = []
        self.smnx_fds: list[int] = []
        self.smnx_maps: list[mmap.mmap] = []
        self.paths: list[Path] = []
        self.frame_counter: float = 0.0
        self._open_all()

    def _open_all(self):
        self.close()
        self.paths = find_nx_shm_paths()
        for p in self.paths:
            try:
                fd = os.open(str(p), os.O_RDWR)
                mm = mmap.mmap(fd, SHM_SIZE, access=mmap.ACCESS_WRITE)
                self.fds.append(fd)
                self.maps.append(mm)
            except OSError as e:
                print(f"[warn] Could not map {p}: {e}", file=sys.stderr)
            smnx_p = p.parent / "wvExtMem_SMNX"
            if smnx_p.exists() and os.path.getsize(smnx_p) >= SMNX_SIZE:
                try:
                    sfd = os.open(str(smnx_p), os.O_RDWR)
                    smm = mmap.mmap(sfd, SMNX_SIZE, access=mmap.ACCESS_WRITE)
                    self.smnx_fds.append(sfd)
                    self.smnx_maps.append(smm)
                except OSError as e:
                    print(f"[warn] Could not map {smnx_p}: {e}", file=sys.stderr)

    def refresh_if_needed(self):
        if not self.maps or not self.smnx_maps:
            self._open_all()

    def set_device_status(self, connected: bool, fps: int):
        slot_off = SHM_SLOT * SHM_SLOT_STRIDE
        name_buf = DEVICE_NAME.ljust(256, b"\x00")[:256]
        id_buf = DEVICE_ID.ljust(256, b"\x00")[:256]
        meta = struct.pack("<B3xI", 1 if connected else 0, max(0, int(fps)))
        for mm in self.maps:
            mm[slot_off : slot_off + 256] = name_buf
            mm[slot_off + 256 : slot_off + 512] = id_buf
            mm[slot_off + 512 : slot_off + 520] = meta
            # Mark HeadTracker app running (offset 0x2020 = 1)
            mm[0x2020] = 1 if connected else 0

    def write_pose(self, q: tuple[float, float, float, float], fps: float):
        pose_off = SHM_POSE_BASE + SHM_SLOT * SHM_POSE_STRIDE
        packed_v2 = struct.pack("<7f", q[0], q[1], q[2], q[3], 0.0, 0.0, 0.0)
        for mm in self.maps:
            mm[pose_off : pose_off + SHM_POSE_STRIDE] = packed_v2

        self.frame_counter += 1.0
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
        for smm in self.smnx_maps:
            smm[smnx_off : smnx_off + SMNX_SLOT_STRIDE] = packed_smnx

    def disconnect_clean(self):
        self.write_pose((1.0, 0.0, 0.0, 0.0), 0.0)
        self.set_device_status(False, 0)

    def close(self):
        for mm in self.maps:
            try:
                mm.close()
            except Exception:
                pass
        for fd in self.fds:
            try:
                os.close(fd)
            except Exception:
                pass
        for smm in self.smnx_maps:
            try:
                smm.close()
            except Exception:
                pass
        for sfd in self.smnx_fds:
            try:
                os.close(sfd)
            except Exception:
                pass
        self.maps.clear()
        self.fds.clear()
        self.smnx_maps.clear()
        self.smnx_fds.clear()


def load_config() -> dict:
    cfg = dict(DEFAULT_AXIS_MAP)
    if CONFIG_FILE.exists():
        try:
            user_cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as e:
            print(f"[warn] Could not read {CONFIG_FILE}: {e}", file=sys.stderr)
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
    parser = argparse.ArgumentParser(description="Audeze Maxwell -> Waves NX 3DOF Head Tracker")
    parser.add_argument("--calibrate", action="store_true", help="Force fresh gyro bias calibration (1.5s still)")
    parser.add_argument("--auto-center", dest="auto_center", action="store_true", default=None, help="Enable slow yaw auto-centering when head is still (default: on)")
    parser.add_argument("--no-auto-center", dest="auto_center", action="store_false", help="Disable yaw auto-centering (keep room fixed until manual recenter)")
    parser.add_argument("--auto-center-tau", type=float, default=None, help="Yaw auto-centering time constant in seconds (default: 6.0)")
    parser.add_argument("--debug", action="store_true", help="Print live Yaw/Pitch/Roll angles to stdout")
    parser.add_argument("--duration", type=float, default=0.0, help="Run for N seconds then exit (0 = forever)")
    args = parser.parse_args()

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

    def on_stop(signum, _frame):
        nonlocal running
        running = False

    def on_recenter(signum, _frame):
        nonlocal want_recenter
        want_recenter = True

    def on_calibrate(signum, _frame):
        nonlocal want_calibrate
        want_calibrate = True

    signal.signal(signal.SIGINT, on_stop)
    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGUSR1, on_recenter)
    signal.signal(signal.SIGUSR2, on_calibrate)

    shm = NxSharedMemoryWriter()
    if shm.paths:
        print(f"[info] Mapped Waves NX shared memory: {[str(p) for p in shm.paths]}", flush=True)
    else:
        print("[warn] NxSharedMemoryName_v2 not found yet; will retry when available.", flush=True)

    ahrs = MadgwickAHRS(beta=beta)
    q_ref_inv = (1.0, 0.0, 0.0, 0.0)
    start_time = time.monotonic()

    fd: int | None = None
    connected_to_headset = False

    def close_hid(send_disable: bool):
        nonlocal fd, connected_to_headset
        if fd is not None:
            if send_disable:
                try:
                    os.write(fd, make_imu_cmd(False, rate_hz))
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
            fd = None
        if connected_to_headset:
            shm.disconnect_clean()
            connected_to_headset = False

    try:
        while running:
            if args.duration > 0 and (time.monotonic() - start_time) >= args.duration:
                break

            shm.refresh_if_needed()

            # 1. Wait for Maxwell HID device
            dev = find_maxwell_hidraw()
            if not dev:
                if connected_to_headset:
                    shm.disconnect_clean()
                    connected_to_headset = False
                time.sleep(1.0)
                continue

            try:
                fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
            except OSError as e:
                print(f"[warn] Cannot open {dev}: {e}", file=sys.stderr, flush=True)
                time.sleep(1.0)
                continue

            print(f"[info] Opened {dev}, enabling {rate_hz} Hz IMU stream...", flush=True)
            try:
                os.write(fd, make_imu_cmd(True, rate_hz))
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
                if args.duration > 0 and (time.monotonic() - start_time) >= args.duration:
                    break

                try:
                    r, _, _ = select.select([fd], [], [], 0.25)
                except (OSError, ValueError):
                    break

                now = time.monotonic()

                if not r:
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
                        if not os.path.exists(dev):
                            break
                        try:
                            os.write(fd, make_imu_cmd(True, rate_hz))
                            last_enable_t = now
                        except OSError:
                            break
                    continue

                try:
                    pkt = os.read(fd, 64)
                except BlockingIOError:
                    continue
                except OSError:
                    break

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
                            print(f"[info] Gyro calibration saved: {[round(b, 3) for b in bias]}", flush=True)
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

                # Subtract gyro bias & convert to physical units (matching AudezeHQ signs)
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

                # Apply optional per-axis inversion if configured
                if cfg.get("invert_roll") or cfg.get("invert_pitch") or cfg.get("invert_yaw"):
                    q_rel = (
                        q_rel[0],
                        -q_rel[1] if cfg.get("invert_roll") else q_rel[1],
                        -q_rel[2] if cfg.get("invert_pitch") else q_rel[2],
                        -q_rel[3] if cfg.get("invert_yaw") else q_rel[3],
                    )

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
        print("[info] maxwell-headtracker stopped cleanly.", flush=True)


if __name__ == "__main__":
    main()
