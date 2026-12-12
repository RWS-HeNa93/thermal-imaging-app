"""Userspace driver for the InfiRay Tiny1-C vendor command channel.

The camera streams video through the standard Linux ``uvcvideo`` driver. Its
settings (shutter, gain, emissivity, ...) live behind USB vendor control
requests that ``uvcvideo`` does not expose, so they are sent here with pyusb.
Vendor requests do not need the interface to be claimed, so this works while
``uvcvideo`` is streaming.

The transport was reverse-engineered by LeoDJ/P2Pro-Viewer, and opcodes come
from InfiRay's ``libircmd``. Only read commands and the shutter switch are used:
mode-changing commands (preview start/stop, flash writes) can leave the camera
in a bad state and are deliberately not implemented.

Device access needs write permission on /dev/bus/usb/BBB/DDD, which the udev
rule in packaging/60-thermal-camera.rules grants.
"""

import struct
import threading
import time

try:
    import usb.core
except ImportError:  # pyusb is optional; without it the app just has no calibrate button
    usb = None

# bmRequestType / bRequest / wValue of the vendor channel
_OUT, _IN = 0x41, 0xC1
_REQ_WRITE, _REQ_READ = 0x45, 0x44
_VALUE = 0x78

# wIndex "registers"
_IDX_STATUS = 0x0200      # 1 byte: bits 0-1 busy, bits 2-7 error
_IDX_CMD = 0x1D00         # 8-byte short command header
_IDX_DATA = 0x1D08        # short command payload / read-back window
_IDX_CMD_LONG = 0x9D00    # long command header
_IDX_DATA_LONG = 0x1D10   # long command read-back window

CMD_GET_DEVICE_INFO = 0x8405
CMD_SHUTTER_MANUAL = 0x420C   # already carries the 0x4000 SET bit; param 1 = close, 0 = open
CMD_GET_TPD_PARAMS = 0x8514

DEVICE_INFO_FW_BUILD = 5
DEVICE_INFO_PN = 6
DEVICE_INFO_SN = 7
_DEVICE_INFO_LEN = {DEVICE_INFO_FW_BUILD: 50, DEVICE_INFO_PN: 48, DEVICE_INFO_SN: 16}

TPD_EMISSIVITY = 3
TPD_GAIN_SEL = 5


class Tiny1CError(RuntimeError):
    pass


def short_header(cmd: int, param: int = 0, length: int = 0) -> bytes:
    """8-byte command header: cmd LE16, param LE32, length BE16 (the firmware really mixes them)."""
    return struct.pack("<HI", cmd, param) + struct.pack(">H", length)


def long_header(cmd: int, p1: int, p2: int = 0) -> bytes:
    """Long-command header: cmd LE16, p1 BE16, p2 BE32."""
    return struct.pack("<H", cmd) + struct.pack(">HI", p1, p2)


class Tiny1C:
    def __init__(self, dev):
        self._dev = dev
        self._lock = threading.Lock()

    @classmethod
    def open(cls, vid: int, pid: int, bus: int | None = None, address: int | None = None) -> "Tiny1C":
        if usb is None:
            raise Tiny1CError("python3-usb (pyusb) is not installed")

        def match(d):
            return bus is None or (d.bus == bus and d.address == address)

        try:
            dev = usb.core.find(idVendor=vid, idProduct=pid, custom_match=match)
        except usb.core.NoBackendError as e:
            raise Tiny1CError("libusb is not available") from e
        if dev is None:
            raise Tiny1CError("camera not found on USB")
        return cls(dev)

    # -- transport -----------------------------------------------------------------

    def _wait_ready(self, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            status = self._dev.ctrl_transfer(_IN, _REQ_READ, _VALUE, _IDX_STATUS, 1)[0]
            if status & 0xFC:
                raise Tiny1CError(f"camera reported status error 0x{status:02x}")
            if status & 0x03 == 0:
                return
            if time.monotonic() > deadline:
                raise Tiny1CError("timeout waiting for camera")
            time.sleep(0.002)

    def _command(self, cmd: int, param: int = 0) -> None:
        self._dev.ctrl_transfer(_OUT, _REQ_WRITE, _VALUE, _IDX_CMD, short_header(cmd, param))
        self._wait_ready()

    def _read(self, cmd: int, param: int, length: int) -> bytes:
        self._dev.ctrl_transfer(_OUT, _REQ_WRITE, _VALUE, _IDX_CMD, short_header(cmd, param, length))
        self._wait_ready()
        return bytes(self._dev.ctrl_transfer(_IN, _REQ_READ, _VALUE, _IDX_DATA, length))

    def _long_read(self, cmd: int, p1: int, length: int = 2) -> bytes:
        self._dev.ctrl_transfer(_OUT, _REQ_WRITE, _VALUE, _IDX_CMD_LONG, long_header(cmd, p1))
        self._dev.ctrl_transfer(_OUT, _REQ_WRITE, _VALUE, _IDX_DATA, struct.pack(">II", 0, length))
        self._wait_ready()
        return bytes(self._dev.ctrl_transfer(_IN, _REQ_READ, _VALUE, _IDX_DATA_LONG, length))

    # -- API -------------------------------------------------------------------------

    def device_info(self) -> dict:
        def text(kind):
            raw = self._read(CMD_GET_DEVICE_INFO, kind, _DEVICE_INFO_LEN[kind])
            return raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()

        with self._lock:
            return {
                "part_number": text(DEVICE_INFO_PN),
                "serial": text(DEVICE_INFO_SN),
                "firmware": text(DEVICE_INFO_FW_BUILD),
            }

    def high_gain(self) -> bool:
        """True in high-gain mode (about -20..150 C), False in low-gain mode (up to ~450 C)."""
        with self._lock:
            return struct.unpack(">H", self._long_read(CMD_GET_TPD_PARAMS, TPD_GAIN_SEL))[0] == 1

    def set_shutter(self, closed: bool) -> None:
        with self._lock:
            self._command(CMD_SHUTTER_MANUAL, 1 if closed else 0)

    def calibrate(self, closed_time: float = 1.5) -> None:
        """Flat-field calibration: close the shutter, let the camera take its reference, reopen."""
        self.set_shutter(True)
        try:
            time.sleep(closed_time)
        finally:
            self.set_shutter(False)
