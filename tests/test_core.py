"""Hardware-free tests. Run with: python3 -m unittest discover -s tests"""

import os
import struct
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PyQt6.QtGui import QGuiApplication

from thermal_app import camera, measure, render, tiny1c
from thermal_app.palettes import PALETTES
from thermal_app.recorder import VideoRecorder

_app = QGuiApplication.instance() or QGuiApplication([])


def fake_frame(raw: np.ndarray) -> np.ndarray:
    """A 256x384 YUYV frame as OpenCV returns it (CONVERT_RGB off), with `raw` in the bottom half."""
    top = np.zeros((192, 256, 2), np.uint8)
    bottom = raw.astype("<u2").view(np.uint8).reshape(192, 256, 2)
    return np.concatenate([top, bottom])


class MeasureTest(unittest.TestCase):
    def test_decode(self):
        raw = np.full((192, 256), int((25.0 + 273.15) * 64), np.uint16)
        raw[10, 20] = int((80.0 + 273.15) * 64)
        temps = measure.raw_to_celsius(measure.split_frame(fake_frame(raw)))
        self.assertEqual(temps.shape, (192, 256))
        self.assertAlmostEqual(float(temps[0, 0]), 25.0, delta=0.02)
        self.assertAlmostEqual(float(temps[10, 20]), 80.0, delta=0.02)

    def test_display_units(self):
        self.assertAlmostEqual(measure.to_display(100.0, measure.UNIT_C), 100.0)
        self.assertAlmostEqual(measure.to_display(100.0, measure.UNIT_F), 212.0)
        self.assertAlmostEqual(measure.from_display(212.0, measure.UNIT_F), 100.0)
        self.assertAlmostEqual(measure.from_display(-40.0, measure.UNIT_F), -40.0)
        np.testing.assert_allclose(measure.to_display(np.array([0.0, 20.0]), measure.UNIT_F), [32.0, 68.0])
        self.assertAlmostEqual(measure.to_display(0.0, measure.UNIT_K), 273.15)
        self.assertAlmostEqual(measure.to_display(100.0, measure.UNIT_K), 373.15)
        self.assertAlmostEqual(measure.from_display(273.15, measure.UNIT_K), 0.0)
        self.assertAlmostEqual(measure.from_display(300.0, measure.UNIT_K), 26.85)
        np.testing.assert_allclose(measure.to_display(np.array([-40.0, 20.0]), measure.UNIT_K), [233.15, 293.15])
        self.assertEqual(measure.unit_symbol(measure.UNIT_C), "°C")
        self.assertEqual(measure.unit_symbol(measure.UNIT_F), "°F")
        self.assertEqual(measure.unit_symbol(measure.UNIT_K), "K")

    def test_bad_frame_size(self):
        with self.assertRaises(ValueError):
            measure.split_frame(np.zeros((192, 256, 2), np.uint8))

    def test_startup_sentinel(self):
        raw = np.full((192, 256), 0x8000, np.uint16)
        self.assertTrue(measure.is_startup_frame(raw))
        raw[5, 5] = 19000
        self.assertFalse(measure.is_startup_frame(raw))

    def test_emissivity(self):
        t = np.array([[25.0, 60.0, 100.0]], np.float32)
        np.testing.assert_array_equal(measure.apply_emissivity(t, 1.0), t)
        corrected = measure.apply_emissivity(t, 0.9)
        self.assertAlmostEqual(float(corrected[0, 0]), 25.0, places=3)  # at the reflected temperature: no change
        self.assertGreater(corrected[0, 1], 60.0)                        # hotter than background reads too low
        self.assertLess(corrected[0, 1], 66.0)
        self.assertGreater(corrected[0, 2] - 100.0, corrected[0, 1] - 60.0)


class Tiny1CTest(unittest.TestCase):
    class FakeDev:
        def __init__(self):
            self.calls = []

        def ctrl_transfer(self, rtype, req, value, index, data_or_len):
            self.calls.append((rtype, req, value, index, data_or_len))
            if rtype == 0xC1:
                if index == 0x200:
                    return [0]          # idle
                return bytes(b"Tiny1_C256\x00".ljust(data_or_len, b"\x00"))[:data_or_len]
            return len(data_or_len)

    def test_headers(self):
        self.assertEqual(tiny1c.short_header(0x420C, 1), bytes.fromhex("0c42010000000000"))
        self.assertEqual(tiny1c.short_header(0x8405, 7, 16), bytes.fromhex("0584070000000010"))
        self.assertEqual(tiny1c.long_header(0x8514, 5), bytes.fromhex("1485000500000000"))

    def test_shutter_and_info(self):
        dev = self.FakeDev()
        cam = tiny1c.Tiny1C(dev)
        cam.set_shutter(True)
        self.assertEqual(dev.calls[0], (0x41, 0x45, 0x78, 0x1D00, bytes.fromhex("0c42010000000000")))
        self.assertEqual(dev.calls[1][3], 0x200)  # polled for completion
        info = cam.device_info()
        self.assertEqual(info["part_number"], "Tiny1_C256")

    def test_error_status(self):
        dev = self.FakeDev()
        dev.ctrl_transfer = lambda rtype, req, value, index, d: [0x08] if index == 0x200 else 8
        with self.assertRaises(tiny1c.Tiny1CError):
            tiny1c.Tiny1C(dev).set_shutter(False)


class DiscoveryTest(unittest.TestCase):
    def test_find_cameras(self):
        with tempfile.TemporaryDirectory() as root:
            usb_dev = os.path.join(root, "devices", "1-3")
            for name, value in (("idVendor", "0bda"), ("idProduct", "5840"), ("busnum", "1"), ("devnum", "3")):
                os.makedirs(usb_dev, exist_ok=True)
                with open(os.path.join(usb_dev, name), "w") as f:
                    f.write(value + "\n")
            cls = os.path.join(root, "class")
            for node, index in (("video0", "0"), ("video1", "1")):
                intf = os.path.join(usb_dev, f"1-3:1.{index}")
                os.makedirs(intf)
                os.makedirs(os.path.join(cls, node))
                os.symlink(intf, os.path.join(cls, node, "device"))
                with open(os.path.join(cls, node, "index"), "w") as f:
                    f.write(index)
            cams = camera.find_cameras(cls)
        self.assertEqual(len(cams), 1)
        self.assertEqual((cams[0].path, cams[0].usb_id, cams[0].bus, cams[0].address), ("/dev/video0", "0bda:5840", 1, 3))


class RenderTest(unittest.TestCase):
    def test_palettes(self):
        for name, lut in PALETTES.items():
            self.assertEqual(lut.shape, (256, 3), name)
            self.assertEqual(lut.dtype, np.uint8, name)
            self.assertGreater(len(np.unique(lut, axis=0)), 200, name)

    def test_format_temp_units(self):
        self.assertEqual(render.format_temp(60.0), "60.0 °C")
        self.assertEqual(render.format_temp(60.0, measure.UNIT_C), "60.0 °C")
        self.assertEqual(render.format_temp(60.0, measure.UNIT_F), "140.0 °F")
        self.assertEqual(render.format_temp(60.0, measure.UNIT_K), "333.1 K")

    def test_compose(self):
        temps = np.linspace(20, 60, 192 * 256, dtype=np.float32).reshape(192, 256)
        (cx, cy), (hx, hy) = render.extremes(temps)
        self.assertEqual((cx, cy, hx, hy), (0, 0, 255, 191))
        markers = [render.Marker(hx, hy, "60.0 °C", "hot"), render.Marker(10, 10, "P1", "point")]
        image = compose = render.compose(temps, PALETTES["Iron"], 20, 60, markers)
        self.assertEqual((image.width(), image.height()), (256 * render.SCALE + render.BAR_W, 192 * render.SCALE))
        rgb = render.qimage_to_rgb(compose)
        self.assertEqual(rgb.shape, (576, 864, 3))
        image_f = render.compose(temps, PALETTES["Iron"], 20, 60, markers, unit=measure.UNIT_F)
        self.assertEqual(image_f.size(), image.size())
        image_k = render.compose(temps, PALETTES["Iron"], 20, 60, markers, unit=measure.UNIT_K)
        self.assertEqual(image_k.size(), image.size())
        # coldest corner uses the bottom of the palette, a pixel near the hot end the top
        np.testing.assert_array_equal(rgb[100, 30 * 3], PALETTES["Iron"][int((temps[33, 30] - 20) / 40 * 255)])

    def test_recorder(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.mp4")
            rec = VideoRecorder(path, (864, 576), fps=25)
            frame = np.zeros((576, 864, 3), np.uint8)
            for i in range(10):
                frame[:] = i * 20
                rec.add(frame.copy())
            rec.started -= 1.0          # pretend a second passed: stop() pads to real time
            duration = rec.stop()
            cap = cv2.VideoCapture(path)
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            cap.release()
        self.assertEqual(w, 864)
        self.assertGreaterEqual(n, 25)
        self.assertAlmostEqual(duration, n / 25, delta=0.1)


if __name__ == "__main__":
    unittest.main()
