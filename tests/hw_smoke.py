"""Hardware-in-the-loop smoke test: drives the real GUI against a connected camera.

    python3 tests/hw_smoke.py OUTPUT_DIR

Files are written to OUTPUT_DIR (not ~/Pictures). Exits non-zero on failure.
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
out = Path(sys.argv[1] if len(sys.argv) > 1 else "out").resolve()
out.mkdir(parents=True, exist_ok=True)
os.environ["XDG_CONFIG_HOME"] = str(out / "config")   # keep the user's settings untouched

import cv2
import numpy as np
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from thermal_app import app as appmod

appmod.PICTURES_DIR = out / "pictures"
appmod.VIDEOS_DIR = out / "videos"

qapp = QApplication([])
win = appmod.MainWindow()
win.resize(1240, 720)
win.show()
failures = []


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        failures.append(what)


def wait_for(pred, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if pred():
            return True
        time.sleep(0.02)
    return False


def pump(seconds):
    wait_for(lambda: False, seconds)


t0 = time.monotonic()
check(wait_for(lambda: win.image is not None, 30), "frames arrive")
print(f"     first frame after {time.monotonic() - t0:.1f} s; status: {win._camera_text}")
check(wait_for(lambda: win.cal_btn.isEnabled() or "unavailable" in win.cal_btn.toolTip(), 15), "vendor probe finished")
check(win.cal_btn.isEnabled(), f"vendor channel usable ({win.cal_btn.toolTip().splitlines()[0]})")
print("     window title:", win.windowTitle())
pump(10)   # let the camera finish its start-up flat-field

temps = win.temps
check(temps.shape == (192, 256), "temperature array is 192x256")
check(-20 < float(temps.min()) < float(temps.max()) < 200, f"plausible range {temps.min():.1f}..{temps.max():.1f} °C")

# hover: widget position -> sensor pixel
view = win.view
target = view._target
cx, cy = int(target.left() + 100 * 3 * target.width() / win.image.width()), int(target.top() + 80 * 3 * target.height() / win.image.height())
QTest.mouseMove(view, QPoint(cx, cy))
pump(0.2)
check(win.hover is not None and abs(win.hover[0] - 100) <= 1 and abs(win.hover[1] - 80) <= 1, f"hover maps to sensor pixel {win.hover}")
check(win.cursor_label.text().endswith("°C"), f"cursor readout {win.cursor_label.text()}")

# pin two points, remove one with right-click
QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(cx, cy))
hx, hy = int(target.left() + 30 * 3 * target.width() / win.image.width()), int(target.top() + 150 * 3 * target.height() / win.image.height())
QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(hx, hy))
pump(0.3)
check(len(win.points) == 2, f"two points pinned {win.points}")
QTest.mouseClick(view, Qt.MouseButton.RightButton, pos=QPoint(hx + 3, hy))
pump(0.3)
check(len(win.points) == 1, "right-click removes nearest point")
x, y = win.points[0]
check(f"{win.temps[y, x]:.1f}" in win.points_label.text(), f"point readout: {win.points_label.text()}")

# snapshot
win.palette_box.setCurrentText("Iron")
pump(0.5)
win.grab().save(str(out / "window.png"))
win.snapshot()
pngs = sorted((out / "pictures").glob("*.png"))
csvs = sorted((out / "pictures").glob("*.csv"))
check(len(pngs) == 1 and len(csvs) == 1, "snapshot writes PNG + CSV")
if csvs:
    data = np.loadtxt(csvs[0], delimiter=",")
    check(data.shape == (192, 256), "CSV holds 192x256 temperatures")
    img = cv2.imread(str(pngs[0]))
    check(img is not None and img.shape == (576, 864, 3), f"PNG is 864x576 ({None if img is None else img.shape})")

# record ~4 s
win.toggle_record()
check(win.recorder is not None, "recording started")
pump(4.0)
win.toggle_record()
vids = sorted((out / "videos").glob("*.mp4"))
check(len(vids) == 1, "video file written")
if vids:
    cap = cv2.VideoCapture(str(vids[0]))
    n, fps = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), cap.get(cv2.CAP_PROP_FPS)
    ok, frame = cap.read()
    cap.release()
    check(ok and frame.shape == (576, 864, 3), "video frames are 864x576")
    check(90 <= n <= 115 and abs(fps - 25) < 0.1, f"video is real-time: {n} frames @ {fps} fps (~{n / fps:.1f} s)")

# calibration: frames pause, then resume
before = win.raw.copy()
win.calibrate()
pump(0.3)
check(win.hold_until > time.monotonic(), "calibration holds the display")
check(wait_for(lambda: time.monotonic() > win.hold_until, 6), "calibration window ends")
pump(1.0)
check(win.raw is not None and not np.array_equal(win.raw, before), "frames resume after calibration")
check("failed" not in win.statusBar().currentMessage(), f"calibration message: {win.statusBar().currentMessage()!r}")
spread = float(win.raw.max() - win.raw.min())
check(spread > 3.0, f"after calibration the scene is visible again (spread {spread:.1f} °C, shutter open)")

# freeze
win.freeze_btn.toggle()
frozen = win.raw.copy()
pump(1.0)
check(np.array_equal(frozen, win.raw), "freeze stops updates")
win.freeze_btn.toggle()
pump(1.0)
check(not np.array_equal(frozen, win.raw), "resume restarts updates")

# rotation
win.rotate()
pump(0.5)
check(win.raw.shape == (256, 192) and win.image.width() == 192 * 3 + 96, "rotate 90° turns the image")
for _ in range(3):
    win.rotate()
pump(0.5)
check(win.raw.shape == (192, 256), "four rotations return to normal")

# other palettes / manual range render without error
for name in ("Rainbow", "Inferno", "White hot", "Black hot", "Iron"):
    win.palette_box.setCurrentText(name)
    pump(0.1)
win.auto_range.setChecked(False)
win.range_min.setValue(20)
win.range_max.setValue(45)
pump(0.5)
check(not win.range_min.isEnabled() is False, "manual range enabled")
win.show_center.setChecked(True)
pump(0.5)
win.grab().save(str(out / "window_manual_range.png"))
win.auto_range.setChecked(True)

win.close()
print(f"\n{len(failures)} failure(s)" if failures else "\nALL CHECKS PASSED")
sys.exit(1 if failures else 0)
