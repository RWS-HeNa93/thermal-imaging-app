"""Camera discovery and the background capture thread."""

import glob
import os
import re
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

from .measure import SENSOR_H, SENSOR_W, is_startup_frame, raw_to_celsius, split_frame
from .tiny1c import Tiny1C

# USB IDs of InfiRay Tiny1-C based cameras (P2 Pro, TOPDON TC001 and rebrands).
KNOWN_IDS = {(0x0BDA, 0x5840), (0x0BDA, 0x5830)}


@dataclass
class CameraDevice:
    path: str            # /dev/videoN
    vid: int
    pid: int
    bus: int | None
    address: int | None

    @property
    def usb_id(self) -> str:
        return f"{self.vid:04x}:{self.pid:04x}"


@dataclass
class Frame:
    temps: np.ndarray    # 192x256 float32, degrees C as reported by the camera (emissivity 1.0)
    time: float          # time.monotonic() at capture


def _read(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def find_cameras(sysfs: str = "/sys/class/video4linux") -> list[CameraDevice]:
    """Capture nodes (/dev/videoN) of connected thermal cameras with known USB IDs."""
    found = []
    nodes = glob.glob(os.path.join(sysfs, "video*"))
    for node in sorted(nodes, key=lambda p: int(re.sub(r"\D", "", os.path.basename(p)) or 0)):
        if _read(os.path.join(node, "index")) not in (None, "0"):
            continue  # the second node of a UVC camera carries metadata, not video
        usb_dev = os.path.dirname(os.path.realpath(os.path.join(node, "device")))
        try:
            vid = int(_read(os.path.join(usb_dev, "idVendor")) or "", 16)
            pid = int(_read(os.path.join(usb_dev, "idProduct")) or "", 16)
        except ValueError:
            continue
        if (vid, pid) not in KNOWN_IDS:
            continue
        bus, addr = _read(os.path.join(usb_dev, "busnum")), _read(os.path.join(usb_dev, "devnum"))
        found.append(CameraDevice(
            path="/dev/" + os.path.basename(node), vid=vid, pid=pid,
            bus=int(bus) if bus else None, address=int(addr) if addr else None))
    return found


class ThermalCamera:
    """Reads frames in a background thread and hands them to callbacks.

    Callbacks run on the capture thread:
      on_frame(Frame), on_status(str), on_vendor(dict | str)
    on_vendor gets the device info dict once the vendor channel answers, or an
    error string if it cannot be used (calibration is then unavailable).
    """

    def __init__(self, device: str | None = None, on_frame=None, on_status=None, on_vendor=None):
        self.device = device
        self.on_frame = on_frame or (lambda f: None)
        self.on_status = on_status or (lambda s: None)
        self.on_vendor = on_vendor or (lambda v: None)
        self.vendor: Tiny1C | None = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="thermal-capture", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _pick_device(self) -> CameraDevice | None:
        cams = find_cameras()
        if self.device:
            for cam in cams:
                if cam.path == self.device:
                    return cam
            return CameraDevice(self.device, 0, 0, None, None) if os.path.exists(self.device) else None
        return cams[0] if cams else None

    def _run(self):
        last_status = None

        def status(msg):
            nonlocal last_status
            if msg != last_status:
                last_status = msg
                self.on_status(msg)

        while not self._stop.is_set():
            cam = self._pick_device()
            if cam is None:
                status("No thermal camera found - plug it in")
                self._stop.wait(1.0)
                continue
            if not os.access(cam.path, os.R_OK | os.W_OK):
                status(f"No permission for {cam.path} - add your user to the 'video' group")
                self._stop.wait(2.0)
                continue

            cap = cv2.VideoCapture(cam.path, cv2.CAP_V4L2)
            if not cap.isOpened():
                status(f"Cannot open {cam.path} (in use by another program?)")
                self._stop.wait(2.0)
                continue
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"YUYV"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, SENSOR_W)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, SENSOR_H * 2)
            cap.set(cv2.CAP_PROP_CONVERT_RGB, 0)
            if (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))) != (SENSOR_W, SENSOR_H * 2):
                status(f"{cam.path} does not offer the 256x384 thermal mode")
                cap.release()
                self._stop.wait(2.0)
                continue

            status(f"Starting camera on {cam.path}...")
            self._stream(cap, cam, status)
            cap.release()
            self.vendor = None
            if not self._stop.is_set():
                status("Camera disconnected - waiting for it...")
                self._stop.wait(1.0)

    def _stream(self, cap, cam: CameraDevice, status):
        failures = 0
        streaming = False
        probes, next_probe = 0, 0.0
        while not self._stop.is_set():
            ok, frame = cap.read()
            if not ok or frame is None:
                failures += 1
                if failures > 25 or not os.path.exists(cam.path):
                    return
                time.sleep(0.04)
                continue
            failures = 0
            try:
                raw = split_frame(frame)
            except ValueError as e:
                status(f"Unexpected data from camera: {e}")
                continue
            if is_startup_frame(raw):
                status(f"Camera warming up on {cam.path}...")
                continue
            if not streaming:
                streaming = True
                status(f"Streaming from {cam.path} ({cam.usb_id})")
            if self.vendor is None and probes < 5 and time.monotonic() >= next_probe:
                # a cold camera may answer vendor commands a little after the first frame
                probes += 1
                error = self._probe_vendor(cam)
                if error and ("permission" in error or "not installed" in error or probes == 5):
                    self.on_vendor(error)
                    probes = 5
                next_probe = time.monotonic() + 2.0
            self.on_frame(Frame(raw_to_celsius(raw), time.monotonic()))

    def _probe_vendor(self, cam: CameraDevice) -> str | None:
        """Open the vendor command channel; returns an error message or None on success."""
        if not cam.vid:
            return "unknown USB device (started with --device)"
        try:
            vendor = Tiny1C.open(cam.vid, cam.pid, cam.bus, cam.address)
            info = vendor.device_info()
            info["high_gain"] = vendor.high_gain()
        except Exception as e:  # Tiny1CError, usb.core.USBError, ...
            return _explain_vendor_error(e)
        self.vendor = vendor
        self.on_vendor(info)
        return None


def _explain_vendor_error(e: Exception) -> str:
    msg = str(e)
    if "Access denied" in msg or "Errno 13" in msg or "insufficient permissions" in msg.lower():
        return "no USB permission - run install.sh to install the udev rule"
    return msg
