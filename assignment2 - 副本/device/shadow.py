"""AWS IoT Device Shadow management.

The Device Shadow stores the desired threshold configuration so that
settings changed from the cloud UI are automatically synced to the
Raspberry Pi even if it was offline when the change was made.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_THRESHOLDS: dict[str, float] = {
    "temperature_min": 15.0,
    "temperature_max": 30.0,
    "humidity_min": 50.0,
    "humidity_max": 85.0,
    "pressure_min": 980.0,
    "pressure_max": 1030.0,
}


class DeviceShadow:
    """Manages local threshold state and shadow synchronisation."""

    def __init__(self, connection, thing_name: str, shadow_update_topic: str, shadow_delta_topic: str) -> None:
        self._connection = connection
        self._thing_name = thing_name
        self._shadow_update = shadow_update_topic
        self._shadow_delta = shadow_delta_topic
        self._thresholds: dict[str, float] = dict(DEFAULT_THRESHOLDS)
        self._subscribe()

    def _subscribe(self) -> None:
        from awscrt import mqtt  # type: ignore
        future, _ = self._connection.subscribe(
            topic=self._shadow_delta,
            qos=mqtt.QoS.AT_LEAST_ONCE,
            callback=self._on_delta,
        )
        future.result()
        logger.info("Subscribed to shadow delta topic")
        self._request_current()

    def _request_current(self) -> None:
        """Ask IoT Core for the current shadow document on startup."""
        from awscrt import mqtt  # type: ignore
        get_topic = f"$aws/things/{self._thing_name}/shadow/get"
        self._connection.publish(
            topic=get_topic,
            payload="{}",
            qos=mqtt.QoS.AT_LEAST_ONCE,
        )

    def _on_delta(self, topic: str, payload: bytes, **_: Any) -> None:
        """Handle desired-state changes pushed from the cloud."""
        try:
            data = json.loads(payload)
            state = data.get("state", {})
            updated = {k: float(v) for k, v in state.items() if k in DEFAULT_THRESHOLDS}
            if updated:
                self._thresholds.update(updated)
                logger.info("Shadow delta applied: %s", updated)
                self._report_accepted(updated)
        except Exception as exc:
            logger.error("Shadow delta error: %s", exc)

    def _report_accepted(self, reported: dict[str, float]) -> None:
        """Mark desired state as reported to clear the delta."""
        from awscrt import mqtt  # type: ignore
        payload = json.dumps({"state": {"reported": reported}})
        self._connection.publish(
            topic=self._shadow_update,
            payload=payload,
            qos=mqtt.QoS.AT_LEAST_ONCE,
        )

    def get_thresholds(self) -> dict[str, float]:
        return dict(self._thresholds)

    def check_warnings(self, reading: dict[str, Any]) -> list[str]:
        """Return list of threshold-violation messages for a reading."""
        warnings: list[str] = []
        t = self._thresholds
        if not (t["temperature_min"] <= reading["temperature"] <= t["temperature_max"]):
            warnings.append(
                f"Temperature {reading['temperature']}°C out of range "
                f"[{t['temperature_min']}, {t['temperature_max']}]"
            )
        if not (t["humidity_min"] <= reading["humidity"] <= t["humidity_max"]):
            warnings.append(
                f"Humidity {reading['humidity']}% out of range "
                f"[{t['humidity_min']}, {t['humidity_max']}]"
            )
        if not (t["pressure_min"] <= reading["pressure"] <= t["pressure_max"]):
            warnings.append(
                f"Pressure {reading['pressure']} hPa out of range "
                f"[{t['pressure_min']}, {t['pressure_max']}]"
            )
        return warnings
