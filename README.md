# Thermal Imaging App

A simple desktop app for the USB thermal camera `0bda:5840` ("Realtek USB Camera"),
which is an **InfiRay Tiny1-C** 256×192 thermal core. It is built for motherboard
diagnostics on Debian 13. The same core is in the InfiRay P2 Pro, TOPDON TC001 and
rebrands (`0bda:5830`), which are supported too.

![screenshot](docs/screenshot.png)

## Features

- **Live thermal view** with proper palettes: Iron, Rainbow, Inferno, White hot, Black hot
- **Temperature anywhere**: hover over the image for an instant °C reading. Left-click
  pins up to 9 measurement points (P1, P2, ...) and right-click removes one.
- **Hottest / coldest spot** tracked automatically. This finds a shorted component fast.
- **Snapshots** (`S`): a PNG of exactly what you see (markers and scale bar included),
  plus a CSV with all 49,152 temperatures for analysis in a spreadsheet.
- **Video recording** (`R`): an H.264 MP4 of the annotated view, in real time.
- **Freeze** (`Space`): stop the picture and probe temperatures at leisure.
- **Manual range lock**: fix the colour scale (e.g. 25–60 °C) to compare boards or
  watch a part heat up. Untick "Auto range".
- **Emissivity** correction (default 0.95, right for PCBs, chips and plastics)
- **Calibrate** (`C`): closes the camera's shutter and re-runs its flat-field
  correction on demand.
- **Rotate 90°**, for the camera on a stand or arm
- Settings are remembered between runs.

## Install

This needs Debian 12 or 13 with a desktop (tested on Debian 13.8). Recent Ubuntu should
work too. Run these steps as your normal user; the installer asks for `sudo` itself when
it needs it.

```bash
git clone https://github.com/RWS-HeNa93/thermal-imaging-app.git ~/thermal-imaging-app
cd ~/thermal-imaging-app
./install.sh
```

`install.sh` does four things:
1. It installs the Debian packages `python3-pyqt6 python3-opencv python3-numpy python3-usb`.
   It records which packages it newly installed, so uninstalling can remove exactly
   those.
2. It installs the udev rule `packaging/60-thermal-camera.rules`, which gives your user
   access to the camera's command channel (needed for *Calibrate*).
3. It adds a **Thermal Imaging** entry to the applications menu and a
   `thermal-imaging-app` command in `~/.local/bin`.
4. It adds you to the `video` group if needed. If it does, log out and back in.

The app runs from the folder you cloned, so keep that folder and don't move it. If you
do move it, run `./install.sh` again from the new location. Running the installer again
is always safe.

Run it from the menu or with `thermal-imaging-app`. You can also run `./thermal-imaging-app`
or `python3 -m thermal_app` from the repo. Use `--device /dev/videoN` to choose a camera
manually.

### Update

```bash
cd ~/thermal-imaging-app
git pull
./install.sh      # only needed if the update says so; harmless otherwise
```

The next start of the app runs the new version.

### Uninstall

```bash
cd ~/thermal-imaging-app
./uninstall.sh          # asks before removing packages and the folder
./uninstall.sh -y       # same, without asking (for scripts)
```

`uninstall.sh` always removes the menu entry, the `thermal-imaging-app` command, the udev
rule and the app's saved settings. It then asks about two more things:
- **Debian packages:** it offers to remove only the packages `install.sh` added on this
  machine, never ones that were there before. It also keeps any package that software
  installed since then depends on.
- **The app folder:** it offers to delete it. It warns you if the folder has
  uncommitted changes, and `-y` never deletes a folder that has them.

Your snapshots and videos in `~/Pictures/Thermal` and `~/Videos/Thermal` are never
deleted. Your membership of the `video` group is also kept, since other cameras use it.

The camera needs about 4 s after the stream starts before it sends data. It then runs a
couple of automatic shutter calibrations, so the picture may look streaky for the first
few seconds.

## Keyboard and mouse

| Input | Action |
|---|---|
| Hover | read the temperature under the cursor |
| Left click | pin a measurement point |
| Right click | remove the nearest pinned point |
| `S` | snapshot (PNG + CSV) to `~/Pictures/Thermal` |
| `R` | start / stop recording (MP4) to `~/Videos/Thermal` |
| `Space` | freeze / resume |
| `C` | calibrate (shutter / flat-field) |
| `Delete` | clear pinned points |
| `Ctrl+Q` | quit |

## Tips for motherboard diagnostics

- **Finding a short:** with the board otherwise unpowered, feed the shorted rail from a
  current-limited bench supply. Set the voltage no higher than the rail's normal voltage
  (often about 1 V) and limit the current to 1–3 A. Leave *Mark hottest spot* on: the
  shorted capacitor, MOSFET or chip shows up as the red marker within seconds.
- **Compare against a good board** (or the good half of a symmetrical circuit). Untick
  *Auto range* and set the same range for both, so the same colour means the same
  temperature.
- **Let the camera warm up** for 5–10 minutes for best absolute accuracy, then press
  **Calibrate** before important measurements. Relative differences (the hot spot) are
  reliable straight away.
- **Shiny metal** (bare copper, solder, heatsinks, inductor cans) reflects heat and
  reads far too low whatever the emissivity setting. Put a small piece of Kapton or
  electrical tape on it and measure the tape (emissivity about 0.95).
- **Range:** the camera runs in high-gain mode, about -20 to 150 °C, which covers
  electronics. Anything at the top of that range is already a problem.
- **Accuracy** is about ±2 °C or ±2 %, typical for this sensor class.

## How it works / driver notes

- **Video:** the camera is a standard UVC device, handled by the **stock Linux
  `uvcvideo` driver**. No kernel driver changes are needed, and none were made.
  It offers YUYV 256×192 and 256×384 at 25 fps. In the 256×384 mode, the top half is
  the camera's own processed image and the bottom half is radiometric data: one
  little-endian 16-bit value per pixel in units of 1/64 Kelvin
  (`°C = raw / 64 - 273.15`). The app reads that bottom half, so every temperature comes
  from the camera's own radiometric output.
- **Camera control:** shutter, gain and similar settings live behind a USB vendor
  command channel that `uvcvideo` doesn't expose. `thermal_app/tiny1c.py` is a small
  userspace driver for it, using pyusb. The transport was reverse-engineered by
  [LeoDJ/P2Pro-Viewer](https://github.com/LeoDJ/P2Pro-Viewer), with opcodes from
  InfiRay's SDK. It only uses read commands and the shutter switch. Commands that change
  the camera's mode can leave it in a broken state until it is replugged, so they are
  deliberately not implemented. Nothing is written to the camera's flash.
- **Access:** vendor requests go through `/dev/bus/usb/...`, which is root-only by
  default. The udev rule grants access to the logged-in user and the `plugdev` group.
  Without it, everything works except *Calibrate*.
- **Emissivity:** the camera reports blackbody temperatures (its internal emissivity is
  1.0). The app corrects them with `T = ((Tm⁴ - (1-ε)·Tr⁴) / ε)^¼`, assuming a reflected
  temperature `Tr` of 25 °C.

Verified with: `0bda:5840`, part `Tiny1_C25603211XSWRXX`, firmware `Tiny_V3.17`,
Debian 13.8, kernel 6.12.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "No thermal camera found" | Check `lsusb` shows `0bda:5840`. On a VM, pass the USB device through. |
| "No permission for /dev/videoN" | `sudo usermod -aG video $USER`, then log out and in |
| "Cannot open /dev/videoN" | Another program (browser, OBS, cheese, ...) is using the camera |
| *Calibrate* greyed out | Hover it for the reason. Usually the udev rule is missing: run `./install.sh` |
| Low frame rate in a VM | USB passthrough costs a few fps (about 19 fps instead of 25). It's fine on bare metal. |

## Development

```
thermal_app/
  app.py       GUI (PyQt6): main window, view widget, snapshot / record / calibrate
  camera.py    device discovery (sysfs) and the capture thread (OpenCV V4L2)
  measure.py   raw -> °C, emissivity correction
  tiny1c.py    userspace driver for the camera's vendor command channel
  render.py    colouring, markers and scale bar (shared by screen, PNG and MP4)
  recorder.py  MP4 writer thread
  palettes.py  colour palettes
```

Tests:

```bash
python3 -m unittest discover -s tests      # no hardware needed
python3 tests/hw_smoke.py /tmp/thermal-smoke  # drives the real GUI with the camera attached
```
