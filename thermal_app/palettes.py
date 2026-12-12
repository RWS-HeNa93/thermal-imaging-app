"""Colour palettes as 256-entry RGB lookup tables."""

import cv2
import numpy as np


def _from_stops(stops) -> np.ndarray:
    pos = np.array([s[0] for s in stops], dtype=np.float64)
    rgb = np.array([s[1] for s in stops], dtype=np.float64)
    x = np.linspace(0.0, 1.0, 256)
    return np.stack([np.interp(x, pos, rgb[:, c]) for c in range(3)], axis=1).round().astype(np.uint8)


def _from_opencv(cmap) -> np.ndarray:
    bgr = cv2.applyColorMap(np.arange(256, dtype=np.uint8).reshape(256, 1), cmap)
    return np.ascontiguousarray(bgr[:, 0, ::-1])


_IRON = [
    (0.00, (0, 0, 0)),
    (0.12, (28, 0, 92)),
    (0.26, (98, 0, 150)),
    (0.40, (178, 18, 132)),
    (0.55, (228, 66, 52)),
    (0.70, (250, 138, 0)),
    (0.85, (255, 208, 36)),
    (1.00, (255, 255, 232)),
]

_GRAY = np.repeat(np.arange(256, dtype=np.uint8)[:, None], 3, axis=1)

PALETTES: dict[str, np.ndarray] = {
    "Iron": _from_stops(_IRON),
    "Rainbow": _from_opencv(cv2.COLORMAP_TURBO),
    "Inferno": _from_opencv(cv2.COLORMAP_INFERNO),
    "White hot": _GRAY,
    "Black hot": np.ascontiguousarray(_GRAY[::-1]),
}

DEFAULT_PALETTE = "Iron"
