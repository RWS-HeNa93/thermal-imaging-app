"""Radiometric helpers: decoding raw sensor values and emissivity correction."""

import numpy as np

SENSOR_W = 256
SENSOR_H = 192

# While the camera boots, every radiometric pixel reads 0x8000.
STARTUP_SENTINEL = 0x8000

# Reflected (background) temperature assumed by the emissivity correction.
REFLECTED_TEMP_C = 25.0


def split_frame(frame: np.ndarray) -> np.ndarray:
    """Return the radiometric half of a 256x384 YUYV frame as a 192x256 uint16 array.

    The camera sends its own processed image in the top half and the raw
    temperature data (Kelvin * 64, little endian) in the bottom half.
    """
    buf = np.ascontiguousarray(frame).reshape(-1)
    half = SENSOR_W * SENSOR_H * 2
    if buf.size != 2 * half:
        raise ValueError(f"unexpected frame size {buf.size} bytes, expected {2 * half}")
    return buf[half:].view("<u2").reshape(SENSOR_H, SENSOR_W)


def is_startup_frame(raw: np.ndarray) -> bool:
    return bool(raw[0, 0] == STARTUP_SENTINEL and np.all(raw == STARTUP_SENTINEL))


def raw_to_celsius(raw: np.ndarray) -> np.ndarray:
    return raw.astype(np.float32) / 64.0 - 273.15


UNIT_C = "C"
UNIT_F = "F"
UNIT_K = "K"


def to_display(temps_c, unit: str = UNIT_C):
    """Convert Celsius temperature(s) to the selected display unit."""
    if unit == UNIT_F:
        return temps_c * 9.0 / 5.0 + 32.0
    if unit == UNIT_K:
        return temps_c + 273.15
    return temps_c


def from_display(value: float, unit: str = UNIT_C) -> float:
    """Convert a temperature in the selected display unit back to Celsius."""
    if unit == UNIT_F:
        return (value - 32.0) * 5.0 / 9.0
    if unit == UNIT_K:
        return value - 273.15
    return value


def unit_symbol(unit: str = UNIT_C) -> str:
    return {"F": "°F", "K": "K"}.get(unit, "°C")


def apply_emissivity(temps_c: np.ndarray, emissivity: float,
                     reflected_c: float = REFLECTED_TEMP_C) -> np.ndarray:
    """Correct blackbody-equivalent temperatures for the target's emissivity.

    The camera reports temperatures assuming emissivity 1.0. For a surface with
    emissivity e, the measured radiation is e*T^4 + (1-e)*Tr^4 (Kelvin), where Tr
    is the reflected background temperature. Solve that for T.
    """
    if emissivity >= 0.999:
        return temps_c
    tm4 = (temps_c.astype(np.float64) + 273.15) ** 4
    tr4 = (reflected_c + 273.15) ** 4
    t4 = (tm4 - (1.0 - emissivity) * tr4) / emissivity
    return (np.maximum(t4, 1.0) ** 0.25 - 273.15).astype(np.float32)
