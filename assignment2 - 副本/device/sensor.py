"""Sense HAT hardware/emulator adapter with greenhouse simulation fallback."""

from __future__ import annotations

from datetime import datetime, timezone
import math
import os
import random
import time
from typing import Any


class _GreenhouseSimulator:
    """Produces realistic diurnal greenhouse readings without hardware.

    Temperature follows a 24-hour sine cycle (18–26 °C, peaking at noon).
    Humidity is inversely correlated (60–80 %, lowest at peak temperature).
    Pressure drifts slowly around 1013 hPa to simulate weather systems.
    All values include small Gaussian noise to mimic real sensor jitter.
    """

    def get_temperature(self) -> float:
        hour_rad = (time.time() % 86400) / 86400 * 2 * math.pi
        return round(22.0 + 4.0 * math.sin(hour_rad - math.pi / 2) + random.gauss(0, 0.2), 1)

    def get_humidity(self) -> float:
        hour_rad = (time.time() % 86400) / 86400 * 2 * math.pi
        return round(max(30.0, min(95.0, 70.0 - 10.0 * math.sin(hour_rad - math.pi / 2) + random.gauss(0, 1.0))), 1)

    def get_pressure(self) -> float:
        # Slow 12-hour pressure wave to simulate passing weather systems
        return round(1013.0 + 5.0 * math.sin(time.time() / 43200) + random.gauss(0, 0.3), 1)

    def clear(self, *args: Any) -> None:
        pass


def create_sense_device():
    """Prefer real hardware, then emulator, then built-in greenhouse simulator."""
    use_real_first = os.getenv("USE_REAL_SENSE_HAT", "0").strip() == "1"

    if use_real_first:
        try:
            from sense_hat import SenseHat  # type: ignore
            return SenseHat(), "sense_hat"
        except Exception:
            pass
        try:
            from sense_emu import SenseHat  # type: ignore
            return SenseHat(), "sense_emu"
        except Exception:
            pass
        return _GreenhouseSimulator(), "greenhouse_sim"

    try:
        from sense_emu import SenseHat  # type: ignore
        return SenseHat(), "sense_emu"
    except Exception:
        pass
    try:
        from sense_hat import SenseHat  # type: ignore
        return SenseHat(), "sense_hat"
    except Exception:
        pass
    return _GreenhouseSimulator(), "greenhouse_sim"


class SensorReader:
    """Read sensor values and render warning state on LED matrix."""

    def __init__(self) -> None:
        self._sense, self.backend = create_sense_device()

    @staticmethod
    def _is_valid(reading: dict[str, Any]) -> bool:
        t = float(reading["temperature"])
        h = float(reading["humidity"])
        p = float(reading["pressure"])
        return -40.0 <= t <= 85.0 and 0.0 <= h <= 100.0 and 300.0 <= p <= 1200.0

    def read(self) -> dict[str, Any]:
        """Return one validated measurement snapshot (retries up to 3×)."""
        last: dict[str, Any] | None = None
        for _ in range(3):
            reading = {
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                "temperature": round(float(self._sense.get_temperature()), 1),
                "humidity": round(float(self._sense.get_humidity()), 1),
                "pressure": round(float(self._sense.get_pressure()), 1),
                "sensor_backend": self.backend,
            }
            last = reading
            if self._is_valid(reading):
                return reading
            time.sleep(0.15)
        raise RuntimeError(f"Invalid sensor values from {self.backend}: {last}")

    def show_warning(self, active: bool) -> None:
        """Red LED = warning; green LED = normal."""
        try:
            self._sense.clear(255, 0, 0) if active else self._sense.clear(0, 120, 0)
        except Exception:
            pass
