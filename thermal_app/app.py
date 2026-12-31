"""The main window."""

import argparse
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, QSettings, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QFontMetricsF, QImage, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QMainWindow, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from . import __version__
from .camera import Frame, ThermalCamera
from .measure import UNIT_C, UNIT_F, UNIT_K, apply_emissivity, from_display, to_display, unit_symbol
from .palettes import DEFAULT_PALETTE, PALETTES
from .recorder import VideoRecorder
from .render import SCALE, Marker, compose, extremes, format_temp, qimage_to_rgb

MAX_POINTS = 9
PICTURES_DIR = Path.home() / "Pictures" / "Thermal"
VIDEOS_DIR = Path.home() / "Videos" / "Thermal"


class ThermalView(QWidget):
    """Shows the rendered image scaled to fit and reports mouse positions in sensor pixels."""

    hovered = pyqtSignal(object)            # (x, y) or None
    clicked = pyqtSignal(int, int, object)  # x, y, Qt.MouseButton

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setMinimumSize(400, 300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._image: QImage | None = None
        self._sensor_size = (0, 0)
        self._target = QRectF()
        self._mouse: QPointF | None = None
        self.cursor_text = ""
        self.message = "Waiting for camera..."

    def set_image(self, image: QImage, sensor_w: int, sensor_h: int):
        self._image = image
        self._sensor_size = (sensor_w, sensor_h)
        self.update()

    def clear(self, message: str):
        self._image = None
        self.message = message
        self.update()

    def _to_sensor(self, pos: QPointF):
        if self._image is None or self._target.isEmpty() or not self._target.contains(pos):
            return None
        k = self._target.width() / self._image.width()
        x = int((pos.x() - self._target.left()) / k / SCALE)
        y = int((pos.y() - self._target.top()) / k / SCALE)
        w, h = self._sensor_size
        return (x, y) if 0 <= x < w and 0 <= y < h else None

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(16, 16, 16))
        if self._image is None:
            p.setPen(QColor(200, 200, 200))
            font = QFont()
            font.setPixelSize(16)
            p.setFont(font)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.message)
            return
        iw, ih = self._image.width(), self._image.height()
        k = min(self.width() / iw, self.height() / ih)
        self._target = QRectF((self.width() - iw * k) / 2, (self.height() - ih * k) / 2, iw * k, ih * k)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(self._target, self._image)

        if self._mouse is not None and self.cursor_text:
            font = QFont()
            font.setPixelSize(14)
            font.setBold(True)
            p.setFont(font)
            fm = QFontMetricsF(font)
            tw, th = fm.horizontalAdvance(self.cursor_text) + 12, fm.height() + 6
            x, y = self._mouse.x() + 16, self._mouse.y() + 16
            if x + tw > self.width():
                x = self._mouse.x() - 16 - tw
            if y + th > self.height():
                y = self._mouse.y() - 16 - th
            box = QRectF(x, y, tw, th)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(box, 5, 5)
            p.setPen(QColor(255, 255, 160))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, self.cursor_text)

    def mouseMoveEvent(self, event):
        pos = event.position()
        sensor = self._to_sensor(pos)
        self._mouse = pos if sensor else None
        self.hovered.emit(sensor)
        self.update()

    def leaveEvent(self, event):
        self._mouse = None
        self.hovered.emit(None)
        self.update()

    def mousePressEvent(self, event):
        sensor = self._to_sensor(event.position())
        if sensor:
            self.clicked.emit(sensor[0], sensor[1], event.button())


def _big_label(color: str = "#ffffff") -> QLabel:
    label = QLabel("--")
    label.setStyleSheet(f"font-size: 18px; font-weight: bold; color: {color};")
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _unique_path(directory: Path, stem: str, *suffixes: str) -> Path:
    """directory/stem (without suffix) such that no file with any of the suffixes exists."""
    directory.mkdir(parents=True, exist_ok=True)
    candidate, n = directory / stem, 1
    while any(candidate.with_name(candidate.name + s).exists() for s in suffixes):
        candidate, n = directory / f"{stem}_{n}", n + 1
    return candidate


class MainWindow(QMainWindow):
    frame_received = pyqtSignal()
    camera_status = pyqtSignal(str)
    vendor_info = pyqtSignal(object)
    message = pyqtSignal(str)

    def __init__(self, device: str | None = None):
        super().__init__()
        self.setWindowTitle("Thermal Imaging")
        self.settings = QSettings("thermal-imaging-app", "thermal-imaging-app")
        self._unit = UNIT_C
        self._vendor_info: dict | None = None
        self._range_c = (20.0, 80.0)  # manual colour range, canonical Celsius

        self.raw: np.ndarray | None = None        # latest frame (rotated), emissivity 1.0
        self.temps: np.ndarray | None = None      # emissivity corrected, what is displayed
        self.image: QImage | None = None          # latest rendered image
        self.points: list[tuple[int, int]] = []
        self.hover: tuple[int, int] | None = None
        self.frozen = False
        self.hold_until = 0.0                     # ignore frames until (during calibration)
        self.recorder: VideoRecorder | None = None
        self.rotation = int(self.settings.value("rotation", 0)) % 360
        self._frame_times: list[float] = []
        self._pending: Frame | None = None        # newest frame not yet shown (latest wins)
        self._pending_lock = threading.Lock()
        self._camera_text = "Waiting for camera..."

        self._build_ui()
        self._load_settings()

        self.frame_received.connect(self.on_frame)
        self.camera_status.connect(self.on_camera_status)
        self.vendor_info.connect(self.on_vendor_info)
        self.message.connect(lambda m: self.statusBar().showMessage(m, 8000))
        self.camera = ThermalCamera(device, on_frame=self._frame_from_camera,
                                    on_status=self.camera_status.emit, on_vendor=self.vendor_info.emit)
        self.camera.start()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._update_status)
        self._timer.start(500)

    # -- UI ---------------------------------------------------------------------------

    def _build_ui(self):
        self.view = ThermalView()
        self.view.hovered.connect(self.on_hover)
        self.view.clicked.connect(self.on_click)

        side = QVBoxLayout()

        readings = QGroupBox("Temperatures")
        form = QFormLayout(readings)
        self.max_label = _big_label("#ff6a6a")
        self.min_label = _big_label("#6ab0ff")
        self.center_label = _big_label()
        self.cursor_label = _big_label("#ffffa0")
        form.addRow("Max:", self.max_label)
        form.addRow("Min:", self.min_label)
        form.addRow("Center:", self.center_label)
        form.addRow("Cursor:", self.cursor_label)
        self.points_label = QLabel()
        self.points_label.setWordWrap(True)
        self.points_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(self.points_label)
        side.addWidget(readings)

        display = QGroupBox("Display")
        dform = QFormLayout(display)
        self.palette_box = QComboBox()
        self.palette_box.addItems(PALETTES.keys())
        self.palette_box.currentTextChanged.connect(self._setting_changed)
        dform.addRow("Palette:", self.palette_box)

        self.unit_box = QComboBox()
        self.unit_box.addItem("°C", UNIT_C)
        self.unit_box.addItem("°F", UNIT_F)
        self.unit_box.addItem("K", UNIT_K)
        self.unit_box.setToolTip("Temperature unit for all readouts, markers, scale bar and snapshots")
        self.unit_box.currentIndexChanged.connect(self._unit_changed)
        dform.addRow("Units:", self.unit_box)

        self.auto_range = QCheckBox("Auto range")
        self.auto_range.toggled.connect(self._auto_range_toggled)
        self.range_min = QDoubleSpinBox()
        self.range_max = QDoubleSpinBox()
        for box in (self.range_min, self.range_max):
            box.setSingleStep(1.0)
            box.setDecimals(1)
        self.range_min.valueChanged.connect(lambda v: self._range_box_changed(0, v))
        self.range_max.valueChanged.connect(lambda v: self._range_box_changed(1, v))
        self._apply_unit()
        range_row = QHBoxLayout()
        range_row.addWidget(self.range_min)
        range_row.addWidget(QLabel("to"))
        range_row.addWidget(self.range_max)
        dform.addRow(self.auto_range)
        dform.addRow("Range:", range_row)

        self.emissivity = QDoubleSpinBox()
        self.emissivity.setRange(0.10, 1.00)
        self.emissivity.setSingleStep(0.01)
        self.emissivity.setDecimals(2)
        self.emissivity.setToolTip("0.95 suits PCBs, chips and plastics. Shiny metal reads too low:\n"
                                   "put a piece of electrical/Kapton tape on it and measure the tape.")
        self.emissivity.valueChanged.connect(self._setting_changed)
        dform.addRow("Emissivity:", self.emissivity)

        self.show_spots = QCheckBox("Mark hottest / coldest spot")
        self.show_spots.toggled.connect(self._setting_changed)
        self.show_center = QCheckBox("Mark center")
        self.show_center.toggled.connect(self._setting_changed)
        dform.addRow(self.show_spots)
        dform.addRow(self.show_center)
        side.addWidget(display)

        buttons = QGridLayout()
        self.snap_btn = QPushButton("Snapshot  [S]")
        self.snap_btn.clicked.connect(self.snapshot)
        self.rec_btn = QPushButton("Record  [R]")
        self.rec_btn.clicked.connect(self.toggle_record)
        self.freeze_btn = QPushButton("Freeze  [Space]")
        self.freeze_btn.setCheckable(True)
        self.freeze_btn.toggled.connect(self.set_frozen)
        self.cal_btn = QPushButton("Calibrate  [C]")
        self.cal_btn.setEnabled(False)
        self.cal_btn.setToolTip("Waiting for camera...")
        self.cal_btn.clicked.connect(self.calibrate)
        self.rotate_btn = QPushButton("Rotate 90°")
        self.rotate_btn.clicked.connect(self.rotate)
        self.clear_btn = QPushButton("Clear points")
        self.clear_btn.clicked.connect(self.clear_points)
        self.folder_btn = QPushButton("Open folder")
        self.folder_btn.clicked.connect(self.open_folder)
        grid = [(self.snap_btn, self.rec_btn), (self.freeze_btn, self.cal_btn),
                (self.rotate_btn, self.clear_btn), (self.folder_btn, None)]
        for r, row in enumerate(grid):
            for c, btn in enumerate(row):
                if btn is not None:
                    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    btn.setMinimumHeight(32)
                    buttons.addWidget(btn, r, c)
        side.addLayout(buttons)

        hint = QLabel("Hover over the image to read a temperature. Left-click pins a point, "
                      "right-click removes it. Snapshots go to ~/Pictures/Thermal, "
                      "videos to ~/Videos/Thermal.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #999;")
        side.addWidget(hint)
        side.addStretch(1)

        panel = QWidget()
        panel.setLayout(side)
        panel.setFixedWidth(330)

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.view, 1)
        layout.addWidget(panel)
        self.setCentralWidget(central)

        self.camera_label = QLabel()
        self.rec_label = QLabel()
        self.rec_label.setStyleSheet("color: #ff4040; font-weight: bold;")
        self.statusBar().addPermanentWidget(self.rec_label)
        self.statusBar().addPermanentWidget(self.camera_label)

        for key, slot in (("S", self.snapshot), ("R", self.toggle_record), ("Space", self.freeze_btn.toggle),
                          ("C", self.calibrate), ("Delete", self.clear_points), ("Ctrl+Q", self.close)):
            QShortcut(QKeySequence(key), self, activated=slot)

    def _load_settings(self):
        s = self.settings
        palette = s.value("palette", DEFAULT_PALETTE)
        self.palette_box.setCurrentText(palette if palette in PALETTES else DEFAULT_PALETTE)
        unit = s.value("unit", UNIT_C)
        if unit not in (UNIT_C, UNIT_F, UNIT_K):
            unit = UNIT_C
        self.unit_box.blockSignals(True)
        self.unit_box.setCurrentIndex(self.unit_box.findData(unit))
        self.unit_box.blockSignals(False)
        self._unit = unit
        self._apply_unit()
        self.emissivity.setValue(float(s.value("emissivity", 0.95)))
        # range_min / range_max are stored in Celsius
        self._range_c = (float(s.value("range_min", 20.0)),
                         float(s.value("range_max", 80.0)))
        self._show_range()
        self.auto_range.setChecked(s.value("auto_range", "true") == "true")
        self._auto_range_toggled(self.auto_range.isChecked())
        self.show_spots.setChecked(s.value("show_spots", "true") == "true")
        self.show_center.setChecked(s.value("show_center", "false") == "true")
        geometry = s.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        else:
            self.resize(1240, 720)

    def _save_settings(self):
        s = self.settings
        s.setValue("palette", self.palette_box.currentText())
        s.setValue("unit", self._unit)
        s.setValue("emissivity", self.emissivity.value())
        s.setValue("range_min", self._range_c[0])
        s.setValue("range_max", self._range_c[1])
        s.setValue("auto_range", "true" if self.auto_range.isChecked() else "false")
        s.setValue("show_spots", "true" if self.show_spots.isChecked() else "false")
        s.setValue("show_center", "true" if self.show_center.isChecked() else "false")
        s.setValue("rotation", self.rotation)
        s.setValue("geometry", self.saveGeometry())

    # -- camera events ----------------------------------------------------------------

    def _frame_from_camera(self, frame: Frame):
        """Capture thread: keep only the newest frame so a slow display never lags behind."""
        with self._pending_lock:
            idle = self._pending is None
            self._pending = frame
        if idle:
            self.frame_received.emit()

    def on_frame(self):
        with self._pending_lock:
            frame, self._pending = self._pending, None
        if frame is None:
            return
        now = time.monotonic()
        self._frame_times = [t for t in self._frame_times if now - t < 2.0] + [now]
        if self.frozen or now < self.hold_until:
            return
        self.raw = np.rot90(frame.temps, k=-(self.rotation // 90)) if self.rotation else frame.temps
        self.refresh()

    def on_camera_status(self, text: str):
        self._camera_text = text
        if not text.startswith(("Streaming", "Unexpected")) and not self.frozen:
            # camera is gone or (re)starting: don't keep showing a stale picture
            self.raw = self.temps = self.image = None
            self.view.clear(text)
        self._update_status()

    def on_vendor_info(self, info):
        if isinstance(info, dict):
            self._vendor_info = info
            self.cal_btn.setEnabled(True)
            self.cal_btn.setToolTip("Close the shutter and re-run the flat-field calibration (~3 s).\n"
                                    "Do it after the camera has warmed up or when the image looks streaky.")
            self._update_title()
            self.camera_label.setToolTip(
                f"Part: {info.get('part_number')}\nSerial: {info.get('serial')}\nFirmware: {info.get('firmware')}")
        else:
            self._vendor_info = None
            self.cal_btn.setEnabled(False)
            self.cal_btn.setToolTip(f"Calibration unavailable: {info}")
            self.statusBar().showMessage(f"Calibration unavailable: {info}", 15000)

    def _update_title(self):
        info = self._vendor_info
        if not info:
            return
        unit = self._unit
        if info.get("high_gain"):
            gain = (f"high gain, {to_display(-20.0, unit):.0f}.."
                    f"{to_display(150.0, unit):.0f} {unit_symbol(unit)}")
        else:
            gain = f"low gain, up to ~{to_display(450.0, unit):.0f} {unit_symbol(unit)}"
        part = info.get("part_number", "")
        model = "InfiRay Tiny1-C" if part.startswith("Tiny1_C") else part.split("_")[0]
        self.setWindowTitle(f"Thermal Imaging - {model} ({gain})")

    # -- units ------------------------------------------------------------------------

    def _apply_unit(self):
        """Set the range spin boxes' suffix and limits to match self._unit."""
        lo = to_display(-40.0, self._unit)
        hi = to_display(600.0, self._unit)
        for box in (self.range_min, self.range_max):
            box.blockSignals(True)
            box.setRange(lo, hi)
            box.setSuffix(" " + unit_symbol(self._unit))
            box.blockSignals(False)

    def _show_range(self):
        """Display the canonical Celsius range in the active unit."""
        for box, value_c in ((self.range_min, self._range_c[0]), (self.range_max, self._range_c[1])):
            box.blockSignals(True)
            box.setValue(to_display(value_c, self._unit))
            box.blockSignals(False)

    def _range_box_changed(self, which: int, value: float):
        """User edited one range box: store its value as canonical Celsius."""
        value_c = from_display(value, self._unit)
        if which == 0:
            self._range_c = (value_c, self._range_c[1])
        else:
            self._range_c = (self._range_c[0], value_c)
        self.refresh()

    def _unit_changed(self, *args):
        unit = self.unit_box.currentData()
        if unit == self._unit:
            return
        # The spin boxes only display the canonical Celsius range, so switching
        # units re-renders them without chaining any rounding.
        self._unit = unit
        self._apply_unit()
        self._show_range()
        self._update_title()
        self.refresh()

    # -- rendering --------------------------------------------------------------------

    def _range(self, temps) -> tuple[float, float]:
        if self.auto_range.isChecked():
            lo, hi = float(temps.min()), float(temps.max())
            if hi - lo < 1.0:  # flat scene: avoid amplifying noise
                mid = (hi + lo) / 2
                lo, hi = mid - 0.5, mid + 0.5
            return lo, hi
        lo, hi = self._range_c
        return (lo, hi) if hi > lo else (hi, lo + 0.1)

    def refresh(self):
        if self.raw is None:
            return
        temps = apply_emissivity(self.raw, self.emissivity.value())
        self.temps = temps
        h, w = temps.shape
        lo, hi = self._range(temps)
        (cold_x, cold_y), (hot_x, hot_y) = extremes(temps)

        unit = self._unit
        markers = []
        if self.show_center.isChecked():
            markers.append(Marker(w // 2, h // 2, format_temp(temps[h // 2, w // 2], unit), "center"))
        if self.show_spots.isChecked():
            markers.append(Marker(cold_x, cold_y, format_temp(temps[cold_y, cold_x], unit), "cold"))
            markers.append(Marker(hot_x, hot_y, format_temp(temps[hot_y, hot_x], unit), "hot"))
        for i, (x, y) in enumerate(self.points, 1):
            markers.append(Marker(x, y, f"P{i}  {format_temp(temps[y, x], unit)}", "point"))

        palette = PALETTES.get(self.palette_box.currentText(), PALETTES[DEFAULT_PALETTE])
        self.image = compose(temps, palette, lo, hi, markers, unit=unit)
        self.view.set_image(self.image, w, h)

        self.max_label.setText(format_temp(temps[hot_y, hot_x], unit))
        self.min_label.setText(format_temp(temps[cold_y, cold_x], unit))
        self.center_label.setText(format_temp(temps[h // 2, w // 2], unit))
        self._update_cursor()
        if self.points:
            self.points_label.setText("\n".join(
                f"P{i}  ({x}, {y}):  {format_temp(temps[y, x], unit)}" for i, (x, y) in enumerate(self.points, 1)))
        else:
            self.points_label.setText("No pinned points - left-click the image.")
        if self.auto_range.isChecked():
            for box, value in ((self.range_min, lo), (self.range_max, hi)):
                box.blockSignals(True)
                box.setValue(to_display(value, unit))
                box.blockSignals(False)

        if self.recorder is not None:
            self.recorder.add(qimage_to_rgb(self.image))

    def _update_cursor(self):
        if self.hover and self.temps is not None:
            x, y = self.hover
            h, w = self.temps.shape
            if x < w and y < h:
                text = format_temp(self.temps[y, x], self._unit)
                self.cursor_label.setText(text)
                self.view.cursor_text = text
                return
        self.cursor_label.setText("--")
        self.view.cursor_text = ""

    def _setting_changed(self, *args):
        self.refresh()

    def _auto_range_toggled(self, auto: bool):
        self.range_min.setEnabled(not auto)
        self.range_max.setEnabled(not auto)
        if not auto:
            self._show_range()
        self.refresh()

    def _update_status(self):
        parts = [self._camera_text]
        if len(self._frame_times) > 1:
            span = self._frame_times[-1] - self._frame_times[0]
            if span > 0 and time.monotonic() - self._frame_times[-1] < 1.0:
                parts.append(f"{(len(self._frame_times) - 1) / span:.0f} fps")
        if self.frozen:
            parts.append("FROZEN")
        if time.monotonic() < self.hold_until:
            parts.append("calibrating...")
        self.camera_label.setText("  |  ".join(parts))
        if self.recorder is not None:
            secs = int(self.recorder.elapsed)
            self.rec_label.setText(f"● REC {secs // 60:02d}:{secs % 60:02d}")
        else:
            self.rec_label.setText("")

    # -- interaction ------------------------------------------------------------------

    def on_hover(self, pos):
        self.hover = pos
        self._update_cursor()

    def on_click(self, x: int, y: int, button):
        if button == Qt.MouseButton.LeftButton:
            if len(self.points) >= MAX_POINTS:
                self.statusBar().showMessage(f"At most {MAX_POINTS} points - right-click one to remove it", 5000)
                return
            self.points.append((x, y))
        elif button == Qt.MouseButton.RightButton and self.points:
            nearest = min(self.points, key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2)
            if (nearest[0] - x) ** 2 + (nearest[1] - y) ** 2 <= 8 ** 2:
                self.points.remove(nearest)
        self.refresh()

    def clear_points(self):
        self.points.clear()
        self.refresh()

    def set_frozen(self, frozen: bool):
        self.frozen = frozen
        self.freeze_btn.setText("Resume  [Space]" if frozen else "Freeze  [Space]")
        self._update_status()

    def rotate(self):
        if self.recorder is not None:
            self.statusBar().showMessage("Stop recording before rotating", 5000)
            return
        self.rotation = (self.rotation + 90) % 360
        self.points.clear()
        if self.raw is not None:
            self.raw = np.rot90(self.raw, k=-1)
        self.refresh()

    def snapshot(self):
        if self.image is None or self.temps is None:
            self.statusBar().showMessage("No image yet", 3000)
            return
        base = _unique_path(PICTURES_DIR, datetime.now().strftime("thermal_%Y%m%d_%H%M%S"), ".png", ".csv")
        png, csv = base.with_name(base.name + ".png"), base.with_name(base.name + ".csv")
        if not self.image.save(str(png)):
            self.statusBar().showMessage(f"Could not save {png}", 8000)
            return
        h, w = self.temps.shape
        np.savetxt(csv, self.temps, fmt="%.2f", delimiter=",",
                   header=f"Temperatures in degC, {h} rows x {w} columns, emissivity {self.emissivity.value():.2f}")
        self.statusBar().showMessage(f"Saved {png} (+ .csv with all temperatures)", 8000)

    def toggle_record(self):
        if self.recorder is not None:
            recorder, self.recorder = self.recorder, None
            self.rec_btn.setText("Record  [R]")
            self.rec_btn.setStyleSheet("")
            self.statusBar().showMessage("Finishing video...")
            QApplication.processEvents()
            duration = recorder.stop()
            self.statusBar().showMessage(f"Saved {recorder.path} ({duration:.0f} s)", 8000)
            self._update_status()
            return
        if self.image is None:
            self.statusBar().showMessage("No image yet", 3000)
            return
        base = _unique_path(VIDEOS_DIR, datetime.now().strftime("thermal_%Y%m%d_%H%M%S"), ".mp4")
        path = str(base.with_name(base.name + ".mp4"))
        try:
            self.recorder = VideoRecorder(path, (self.image.width(), self.image.height()))
        except RuntimeError as e:
            self.statusBar().showMessage(str(e), 8000)
            return
        self.recorder.add(qimage_to_rgb(self.image))
        self.rec_btn.setText("Stop recording  [R]")
        self.rec_btn.setStyleSheet("background-color: #b02020; color: white; font-weight: bold;")
        self.statusBar().showMessage(f"Recording to {path}", 5000)
        self._update_status()

    def calibrate(self):
        vendor = self.camera.vendor
        if vendor is None or not self.cal_btn.isEnabled() or time.monotonic() < self.hold_until:
            return
        self.hold_until = time.monotonic() + 3.5   # shutter closed ~1.5 s + ~1 s of stream latency
        self.statusBar().showMessage("Calibrating (shutter closed)...", 4000)
        self._update_status()

        def work():
            try:
                vendor.calibrate()
                self.message.emit("Calibration done")
            except Exception as e:
                self.message.emit(f"Calibration failed: {e}")

        threading.Thread(target=work, name="calibrate", daemon=True).start()

    def open_folder(self):
        PICTURES_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(PICTURES_DIR)))

    def closeEvent(self, event):
        if self.recorder is not None:
            self.toggle_record()
        self._save_settings()
        self.camera.stop()
        super().closeEvent(event)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="thermal-imaging-app", description="Viewer for InfiRay Tiny1-C based USB thermal cameras")
    parser.add_argument("--device", help="video device to use, e.g. /dev/video0 (default: auto-detect)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Thermal Imaging")
    app.setDesktopFileName("thermal-imaging-app")
    window = MainWindow(args.device)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
