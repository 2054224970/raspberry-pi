"""Raspberry Pi IoT publisher — connects to AWS IoT Core via MQTT (TLS/X.509)
and continuously publishes sensor readings from Sense HAT.

Run:
    python main.py

Environment overrides (optional):
    AWS_IOT_ENDPOINT   – IoT Core endpoint URL
    DEVICE_CLIENT_ID   – MQTT client ID / device identifier
    THING_NAME         – IoT Thing name (for Device Shadow)
    PUBLISH_INTERVAL   – seconds between publishes (default 5)
    USE_REAL_SENSE_HAT – set to 1 to prefer physical hardware
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import time

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("device.main")

from config import (  # noqa: E402
    CA_PATH, CERT_PATH, CLIENT_ID, ENDPOINT, KEY_PATH,
    PUBLISH_INTERVAL, SHADOW_DELTA, SHADOW_UPDATE,
    THING_NAME, TOPIC_COMMANDS, TOPIC_READINGS,
)
from sensor import SensorReader  # noqa: E402
from shadow import DeviceShadow  # noqa: E402


def on_command(topic: str, payload: bytes, **_) -> None:
    """Handle remote commands published to the commands topic."""
    try:
        data = json.loads(payload)
        logger.info("Command received: %s", data)
    except Exception as exc:
        logger.warning("Bad command payload: %s", exc)


def build_connection():
    """Create an MQTT connection using device X.509 certificates."""
    from awscrt import mqtt  # type: ignore  # noqa: F401
    from awsiot import mqtt_connection_builder  # type: ignore

    return mqtt_connection_builder.mtls_from_path(
        endpoint=ENDPOINT,
        cert_filepath=CERT_PATH,
        pri_key_filepath=KEY_PATH,
        ca_filepath=CA_PATH,
        client_id=CLIENT_ID,
        clean_session=False,
        keep_alive_secs=30,
        on_connection_interrupted=lambda conn, error, **kw: logger.warning("Connection interrupted: %s", error),
        on_connection_resumed=lambda conn, return_code, session_present, **kw: logger.info("Connection resumed"),
    )


def main() -> None:
    sensor = SensorReader()
    logger.info("Sensor backend: %s", sensor.backend)

    connection = build_connection()

    logger.info("Connecting to %s as %s …", ENDPOINT, CLIENT_ID)
    connection.connect().result()
    logger.info("Connected to AWS IoT Core")

    shadow = DeviceShadow(connection, THING_NAME, SHADOW_UPDATE, SHADOW_DELTA)

    from awscrt import mqtt  # type: ignore
    sub_future, _ = connection.subscribe(
        topic=TOPIC_COMMANDS,
        qos=mqtt.QoS.AT_LEAST_ONCE,
        callback=on_command,
    )
    sub_future.result()
    logger.info("Subscribed to commands topic: %s", TOPIC_COMMANDS)

    def _shutdown(signum, frame):
        logger.info("Shutdown signal received, disconnecting …")
        connection.disconnect().result()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    logger.info("Publishing to %s every %.0fs", TOPIC_READINGS, PUBLISH_INTERVAL)

    while True:
        try:
            reading = sensor.read()
            warnings = shadow.check_warnings(reading)
            sensor.show_warning(bool(warnings))

            payload = {
                "device_id": CLIENT_ID,
                "timestamp": reading["timestamp"],
                "temperature": reading["temperature"],
                "humidity": reading["humidity"],
                "pressure": reading["pressure"],
                "sensor_backend": reading["sensor_backend"],
                "warning_active": bool(warnings),
                "warnings": warnings,
            }

            pub_future, _ = connection.publish(
                topic=TOPIC_READINGS,
                payload=json.dumps(payload),
                qos=mqtt.QoS.AT_LEAST_ONCE,
            )
            pub_future.result()
            logger.info(
                "Published → T=%.1f°C H=%.1f%% P=%.1fhPa warnings=%s",
                reading["temperature"], reading["humidity"], reading["pressure"],
                warnings or "none",
            )

        except Exception as exc:
            logger.error("Publish error: %s", exc)

        time.sleep(PUBLISH_INTERVAL)


if __name__ == "__main__":
    main()
