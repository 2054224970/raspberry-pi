"""Lambda: IoT Rule → DynamoDB ingestion + threshold alerting.

Triggered by AWS IoT Rule SQL:
    SELECT *, topic(2) AS device_id
    FROM 'sensing/+/readings'

Environment variables:
    READINGS_TABLE   – DynamoDB table name for sensor readings
    SETTINGS_TABLE   – DynamoDB table name for device settings
    ALERTS_TABLE     – DynamoDB table name for alert events
    SNS_TOPIC_ARN    – SNS topic ARN for threshold alerts
    READINGS_TTL_DAYS – days to keep readings (default 30)
"""

from __future__ import annotations

import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

READINGS_TABLE = os.environ["READINGS_TABLE"]
SETTINGS_TABLE = os.environ["SETTINGS_TABLE"]
ALERTS_TABLE = os.environ["ALERTS_TABLE"]
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "")
TTL_DAYS = int(os.environ.get("READINGS_TTL_DAYS", "30"))

_dynamodb = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
_sns = boto3.client("sns", region_name=os.environ.get("AWS_REGION", "us-east-1"))

DEFAULT_THRESHOLDS: dict[str, float] = {
    "temperature_min": 15.0,
    "temperature_max": 30.0,
    "humidity_min": 50.0,
    "humidity_max": 85.0,
    "pressure_min": 980.0,
    "pressure_max": 1030.0,
}


def _to_decimal(value: Any) -> Decimal:
    return Decimal(str(round(float(value), 4)))


def _calc_vpd(temperature: float, humidity: float) -> float:
    """Vapour Pressure Deficit in kPa — stored for historical VPD trend queries."""
    svp = 0.6108 * math.exp(17.27 * temperature / (temperature + 237.3))
    return round(svp * (1.0 - humidity / 100.0), 3)


def _get_thresholds(device_id: str) -> dict[str, float]:
    table = _dynamodb.Table(SETTINGS_TABLE)
    try:
        resp = table.get_item(Key={"device_id": device_id})
        item = resp.get("Item")
        if item:
            return {k: float(item[k]) for k in DEFAULT_THRESHOLDS if k in item}
    except ClientError as exc:
        logger.warning("Failed to fetch thresholds for %s: %s", device_id, exc)
    return dict(DEFAULT_THRESHOLDS)


def _check_thresholds(
    device_id: str,
    timestamp: str,
    temperature: float,
    humidity: float,
    pressure: float,
    thresholds: dict[str, float],
) -> list[str]:
    alerts: list[str] = []
    checks = [
        ("temperature", temperature, thresholds["temperature_min"], thresholds["temperature_max"], "°C"),
        ("humidity", humidity, thresholds["humidity_min"], thresholds["humidity_max"], "%"),
        ("pressure", pressure, thresholds["pressure_min"], thresholds["pressure_max"], " hPa"),
    ]
    for metric, value, lo, hi, unit in checks:
        if not (lo <= value <= hi):
            alerts.append(
                f"{metric.capitalize()} {value}{unit} outside threshold [{lo}, {hi}]"
            )

    if alerts:
        alerts_table = _dynamodb.Table(ALERTS_TABLE)
        for message in alerts:
            try:
                alerts_table.put_item(
                    Item={
                        "device_id": device_id,
                        "timestamp": timestamp,
                        "message": message,
                        "ttl": int(
                            (datetime.now(timezone.utc) + timedelta(days=TTL_DAYS)).timestamp()
                        ),
                    }
                )
            except ClientError as exc:
                logger.error("Failed to store alert: %s", exc)

        if SNS_TOPIC_ARN:
            try:
                _sns.publish(
                    TopicArn=SNS_TOPIC_ARN,
                    Subject=f"[GreenhouseMonitor] Threshold Alert – {device_id}",
                    Message=(
                        f"Greenhouse Device: {device_id}\nTime: {timestamp}\n"
                        f"VPD: {vpd} kPa\n\n"
                        + "\n".join(f"• {a}" for a in alerts)
                    ),
                )
            except ClientError as exc:
                logger.error("SNS publish failed: %s", exc)

    return alerts


def handler(event: dict[str, Any], context: Any) -> None:
    logger.info("Ingest event: %s", json.dumps(event))

    device_id = event.get("device_id", "unknown")
    timestamp = event.get("timestamp")
    temperature = event.get("temperature")
    humidity = event.get("humidity")
    pressure = event.get("pressure")

    if any(v is None for v in [timestamp, temperature, humidity, pressure]):
        logger.error("Incomplete payload, skipping: %s", event)
        return

    try:
        temperature = float(temperature)
        humidity = float(humidity)
        pressure = float(pressure)
    except (TypeError, ValueError) as exc:
        logger.error("Non-numeric sensor values: %s", exc)
        return

    ttl_ts = int((datetime.now(timezone.utc) + timedelta(days=TTL_DAYS)).timestamp())

    vpd = _calc_vpd(temperature, humidity)

    readings_table = _dynamodb.Table(READINGS_TABLE)
    try:
        readings_table.put_item(
            Item={
                "device_id": device_id,
                "timestamp": timestamp,
                "temperature": _to_decimal(temperature),
                "humidity": _to_decimal(humidity),
                "pressure": _to_decimal(pressure),
                "vpd_kpa": _to_decimal(vpd),
                "sensor_backend": event.get("sensor_backend", "unknown"),
                "ttl": ttl_ts,
            }
        )
        logger.info("Stored reading for %s at %s", device_id, timestamp)
    except ClientError as exc:
        logger.error("DynamoDB put_item failed: %s", exc)
        raise

    thresholds = _get_thresholds(device_id)
    alerts = _check_thresholds(device_id, timestamp, temperature, humidity, pressure, thresholds)
    if alerts:
        logger.warning("Alerts triggered for %s: %s", device_id, alerts)
