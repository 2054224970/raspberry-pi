"""Device configuration for AWS IoT Core connection."""

from __future__ import annotations

import os
from pathlib import Path

# ── AWS IoT Core ──────────────────────────────────────────────
ENDPOINT = os.getenv(
    "AWS_IOT_ENDPOINT",
    "ak93cgfzdmukd-ats.iot.us-east-1.amazonaws.com",
)
CLIENT_ID = os.getenv("DEVICE_CLIENT_ID", "env-monitor-pi")
THING_NAME = os.getenv("THING_NAME", "EnvMonitor")

# ── Certificate paths ─────────────────────────────────────────
CERT_DIR = Path(__file__).resolve().parent / "certs"
CA_PATH = str(CERT_DIR / "AmazonRootCA1.pem")
CERT_PATH = str(CERT_DIR / "device-certificate.pem.crt")
KEY_PATH = str(CERT_DIR / "private.pem.key")

# ── MQTT Topics ───────────────────────────────────────────────
TOPIC_READINGS = f"sensing/{CLIENT_ID}/readings"
TOPIC_COMMANDS = f"sensing/{CLIENT_ID}/commands"
SHADOW_UPDATE = f"$aws/things/{THING_NAME}/shadow/update"
SHADOW_DELTA = f"$aws/things/{THING_NAME}/shadow/update/delta"

# ── Operational settings ──────────────────────────────────────
PUBLISH_INTERVAL = float(os.getenv("PUBLISH_INTERVAL", "5"))
