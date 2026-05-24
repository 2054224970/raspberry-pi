"""Lambda: unified REST API handler (API Gateway HTTP API v2).

Routes (Cognito JWT authorizer on all except OPTIONS):
    GET  /api/readings   – recent readings (query ?device_id=&limit=120)
    GET  /api/status     – latest reading + thresholds + analysis
    GET  /api/settings   – current thresholds
    POST /api/settings   – update thresholds + push Device Shadow update
    GET  /api/alerts     – recent alert events
    GET  /api/export     – CSV download of all readings

Environment variables:
    READINGS_TABLE   – DynamoDB readings table
    SETTINGS_TABLE   – DynamoDB settings table
    ALERTS_TABLE     – DynamoDB alerts table
    IOT_ENDPOINT     – IoT Core endpoint for shadow updates
    THING_NAME       – IoT Thing name
    DEFAULT_DEVICE   – fallback device_id when none supplied
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

READINGS_TABLE = os.environ["READINGS_TABLE"]
SETTINGS_TABLE = os.environ["SETTINGS_TABLE"]
ALERTS_TABLE = os.environ["ALERTS_TABLE"]
IOT_ENDPOINT = os.environ.get("IOT_ENDPOINT", "")
THING_NAME = os.environ.get("THING_NAME", "EnvMonitor")
DEFAULT_DEVICE = os.environ.get("DEFAULT_DEVICE", "env-monitor-pi")
REGION = os.environ.get("AWS_REGION", "us-east-1")

_dynamodb = boto3.resource("dynamodb", region_name=REGION)
_iot_data = boto3.client("iot-data", endpoint_url=f"https://{IOT_ENDPOINT}", region_name=REGION) if IOT_ENDPOINT else None

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type,Authorization",
    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
    "Content-Type": "application/json",
}

DEFAULT_THRESHOLDS: dict[str, float] = {
    "temperature_min": 15.0,
    "temperature_max": 30.0,
    "humidity_min": 50.0,
    "humidity_max": 85.0,
    "pressure_min": 980.0,
    "pressure_max": 1030.0,
}


# ── Helpers ────────────────────────────────────────────────────

def _ok(body: Any, status: int = 200) -> dict:
    return {"statusCode": status, "headers": CORS_HEADERS, "body": json.dumps(body, default=str)}


def _err(message: str, status: int = 400) -> dict:
    return {"statusCode": status, "headers": CORS_HEADERS, "body": json.dumps({"error": message})}


def _float(val: Any) -> float:
    return float(val) if isinstance(val, Decimal) else float(val)


def _get_thresholds(device_id: str) -> dict[str, float]:
    table = _dynamodb.Table(SETTINGS_TABLE)
    try:
        resp = table.get_item(Key={"device_id": device_id})
        item = resp.get("Item")
        if item:
            return {k: _float(item[k]) for k in DEFAULT_THRESHOLDS if k in item}
    except ClientError:
        pass
    return dict(DEFAULT_THRESHOLDS)


def _calc_vpd(temperature: float, humidity: float) -> float:
    """Vapour Pressure Deficit in kPa — key metric for plant transpiration."""
    svp = 0.6108 * math.exp(17.27 * temperature / (temperature + 237.3))
    return round(svp * (1.0 - humidity / 100.0), 3)


def _vpd_status(vpd: float) -> str:
    if vpd < 0.4:
        return "Too Humid — Mould risk high"
    if vpd < 0.8:
        return "Low — Good for seedlings / propagation"
    if vpd < 1.2:
        return "Optimal — Vegetative growth"
    if vpd < 1.5:
        return "Good — Flowering / fruiting"
    if vpd < 2.0:
        return "High — Heat stress risk"
    return "Critical — Severe plant stress"


def _analyze_greenhouse(readings: list[dict]) -> dict:
    result: dict[str, Any] = {
        "vpd": None,
        "vpd_status": "No data",
        "temperature_trend": "insufficient_data",
        "humidity_trend": "insufficient_data",
        "pressure_trend": "stable",
        "weather_prediction": "Insufficient data",
        "slope_per_minute": 0.0,
        "sudden_change": "none",
        "minutes_to_threshold": "Insufficient data",
        "mold_risk": "Low",
        "heat_stress": "Low",
    }

    if not readings:
        return result

    latest = readings[-1]
    t_now = _float(latest["temperature"])
    h_now = _float(latest["humidity"])
    result["vpd"] = _calc_vpd(t_now, h_now)
    result["vpd_status"] = _vpd_status(result["vpd"])

    if len(readings) < 3:
        return result

    temps = [_float(r["temperature"]) for r in readings]
    humids = [_float(r["humidity"]) for r in readings]
    pressures = [_float(r["pressure"]) for r in readings]
    timestamps = [r["timestamp"] for r in readings]

    # Temperature sudden-change detection
    delta_t = temps[-1] - temps[-2]
    if delta_t >= 3.0:
        result["sudden_change"] = f"sudden_spike(+{delta_t:.1f}°C)"
    elif delta_t <= -3.0:
        result["sudden_change"] = f"sudden_drop({delta_t:.1f}°C)"

    # Slope over rolling window
    window = min(12, len(temps))
    try:
        t0 = datetime.fromisoformat(timestamps[-window])
        t1 = datetime.fromisoformat(timestamps[-1])
        minutes = max((t1 - t0).total_seconds() / 60.0, 0.1)
    except ValueError:
        minutes = 1.0

    t_slope = (temps[-1] - temps[-window]) / minutes
    h_slope = (humids[-1] - humids[-window]) / minutes
    result["slope_per_minute"] = round(t_slope, 4)
    result["temperature_trend"] = "rising" if t_slope > 0.08 else ("falling" if t_slope < -0.08 else "stable")
    result["humidity_trend"] = "rising" if h_slope > 0.2 else ("falling" if h_slope < -0.2 else "stable")

    # Mould risk from sustained high humidity
    recent_h = humids[-min(6, len(humids)):]
    avg_h = sum(recent_h) / len(recent_h)
    if avg_h >= 85:
        result["mold_risk"] = "High — Ventilate immediately"
    elif avg_h >= 75:
        result["mold_risk"] = "Moderate — Monitor closely"
    else:
        result["mold_risk"] = "Low"

    # Heat stress from sustained high temperature
    recent_t = temps[-min(6, len(temps)):]
    avg_t = sum(recent_t) / len(recent_t)
    if avg_t >= 32:
        result["heat_stress"] = "High — Cool immediately"
    elif avg_t >= 28:
        result["heat_stress"] = "Moderate — Increase ventilation"
    else:
        result["heat_stress"] = "Low"

    # Barometric pressure trend → weather prediction
    if len(pressures) >= 6:
        p_window = min(12, len(pressures))
        try:
            p_t0 = datetime.fromisoformat(timestamps[-p_window])
            p_t1 = datetime.fromisoformat(timestamps[-1])
            p_minutes = max((p_t1 - p_t0).total_seconds() / 60.0, 0.1)
        except ValueError:
            p_minutes = 1.0
        p_slope_per_hour = (pressures[-1] - pressures[-p_window]) / p_minutes * 60.0
        if p_slope_per_hour >= 1.5:
            result["pressure_trend"] = "rising"
            result["weather_prediction"] = "Clearing — Good conditions for venting"
        elif p_slope_per_hour <= -2.0:
            result["pressure_trend"] = "falling fast"
            result["weather_prediction"] = "Storm approaching — Close greenhouse vents"
        elif p_slope_per_hour <= -1.0:
            result["pressure_trend"] = "falling"
            result["weather_prediction"] = "Rain likely — Monitor humidity"
        else:
            result["pressure_trend"] = "stable"
            result["weather_prediction"] = "Settled conditions"

    return result


# ── Route handlers ──────────────────────────────────────────────

def get_readings(event: dict) -> dict:
    params = event.get("queryStringParameters") or {}
    device_id = params.get("device_id", DEFAULT_DEVICE)
    limit = min(int(params.get("limit", 120)), 1000)

    table = _dynamodb.Table(READINGS_TABLE)
    try:
        resp = table.query(
            KeyConditionExpression=Key("device_id").eq(device_id),
            ScanIndexForward=False,
            Limit=limit,
        )
        items = list(reversed(resp.get("Items", [])))
        cleaned = [
            {
                "timestamp": r["timestamp"],
                "temperature": _float(r["temperature"]),
                "humidity": _float(r["humidity"]),
                "pressure": _float(r["pressure"]),
            }
            for r in items
        ]
        return _ok({"count": len(cleaned), "items": cleaned})
    except ClientError as exc:
        logger.error("get_readings error: %s", exc)
        return _err("Failed to fetch readings", 500)


def get_status(event: dict) -> dict:
    params = event.get("queryStringParameters") or {}
    device_id = params.get("device_id", DEFAULT_DEVICE)

    table = _dynamodb.Table(READINGS_TABLE)
    try:
        resp = table.query(
            KeyConditionExpression=Key("device_id").eq(device_id),
            ScanIndexForward=False,
            Limit=60,
        )
        readings = list(reversed(resp.get("Items", [])))
    except ClientError as exc:
        logger.error("status query error: %s", exc)
        return _err("Failed to fetch status", 500)

    if not readings:
        return _ok({"latest": None, "thresholds": DEFAULT_THRESHOLDS, "warnings": [], "analysis": {}})

    latest = readings[-1]
    thresholds = _get_thresholds(device_id)
    analysis = _analyze_greenhouse(readings)

    warnings: list[str] = []
    for metric, lo_k, hi_k, unit in [
        ("temperature", "temperature_min", "temperature_max", "°C"),
        ("humidity", "humidity_min", "humidity_max", "%"),
        ("pressure", "pressure_min", "pressure_max", " hPa"),
    ]:
        val = _float(latest[metric])
        if not (thresholds[lo_k] <= val <= thresholds[hi_k]):
            warnings.append(f"{metric.capitalize()} {val}{unit} out of threshold")

    # Time-to-threshold prediction using current temperature slope
    slope = analysis["slope_per_minute"]
    t_now = _float(latest["temperature"])
    if abs(slope) > 0.01:
        if slope > 0:
            gap = thresholds["temperature_max"] - t_now
            if gap > 0:
                mins = round(gap / slope, 1)
                analysis["minutes_to_threshold"] = (
                    f"Temperature will reach {thresholds['temperature_max']}°C in ~{mins} min"
                )
            else:
                analysis["minutes_to_threshold"] = "Already above maximum threshold"
        else:
            gap = t_now - thresholds["temperature_min"]
            if gap > 0:
                mins = round(gap / abs(slope), 1)
                analysis["minutes_to_threshold"] = (
                    f"Temperature will drop to {thresholds['temperature_min']}°C in ~{mins} min"
                )
            else:
                analysis["minutes_to_threshold"] = "Already below minimum threshold"
    else:
        analysis["minutes_to_threshold"] = "Stable — no threshold crossing predicted"

    return _ok({
        "latest": {
            "timestamp": latest["timestamp"],
            "temperature": _float(latest["temperature"]),
            "humidity": _float(latest["humidity"]),
            "pressure": _float(latest["pressure"]),
            "vpd": analysis.get("vpd"),
        },
        "thresholds": thresholds,
        "warnings": warnings,
        "warning_active": bool(warnings),
        "analysis": analysis,
    })


def get_settings(event: dict) -> dict:
    params = event.get("queryStringParameters") or {}
    device_id = params.get("device_id", DEFAULT_DEVICE)
    return _ok({"device_id": device_id, "thresholds": _get_thresholds(device_id)})


def update_settings(event: dict) -> dict:
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return _err("Invalid JSON body")

    device_id = body.get("device_id", DEFAULT_DEVICE)
    required = list(DEFAULT_THRESHOLDS.keys())
    clean: dict[str, float] = {}

    for key in required:
        if key not in body:
            return _err(f"Missing field: {key}")
        try:
            clean[key] = float(body[key])
        except (TypeError, ValueError):
            return _err(f"Non-numeric value for {key}")

    # Logical validation
    for metric in ("temperature", "humidity", "pressure"):
        if clean[f"{metric}_min"] >= clean[f"{metric}_max"]:
            return _err(f"{metric}_min must be less than {metric}_max")

    table = _dynamodb.Table(SETTINGS_TABLE)
    try:
        item = {"device_id": device_id, "updated_at": datetime.now(timezone.utc).isoformat(), **{k: Decimal(str(v)) for k, v in clean.items()}}
        table.put_item(Item=item)
    except ClientError as exc:
        logger.error("update_settings error: %s", exc)
        return _err("Failed to save settings", 500)

    # Push to Device Shadow so the Pi receives the update
    if _iot_data:
        try:
            shadow_payload = json.dumps({"state": {"desired": clean}})
            _iot_data.update_thing_shadow(thingName=THING_NAME, payload=shadow_payload)
        except Exception as exc:
            logger.warning("Shadow update failed (non-fatal): %s", exc)

    return _ok({"saved": True, "thresholds": clean})


def get_alerts(event: dict) -> dict:
    params = event.get("queryStringParameters") or {}
    device_id = params.get("device_id", DEFAULT_DEVICE)
    limit = min(int(params.get("limit", 20)), 100)

    table = _dynamodb.Table(ALERTS_TABLE)
    try:
        resp = table.query(
            KeyConditionExpression=Key("device_id").eq(device_id),
            ScanIndexForward=False,
            Limit=limit,
        )
        return _ok({"items": resp.get("Items", [])})
    except ClientError as exc:
        logger.error("get_alerts error: %s", exc)
        return _err("Failed to fetch alerts", 500)


def export_csv(event: dict) -> dict:
    params = event.get("queryStringParameters") or {}
    device_id = params.get("device_id", DEFAULT_DEVICE)

    table = _dynamodb.Table(READINGS_TABLE)
    items: list[dict] = []
    kwargs: dict = {
        "KeyConditionExpression": Key("device_id").eq(device_id),
        "ScanIndexForward": True,
    }
    try:
        while True:
            resp = table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
    except ClientError as exc:
        logger.error("export_csv error: %s", exc)
        return _err("Failed to export data", 500)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["timestamp", "temperature", "humidity", "pressure"])
    for row in items:
        writer.writerow([
            row["timestamp"],
            _float(row["temperature"]),
            _float(row["humidity"]),
            _float(row["pressure"]),
        ])

    return {
        "statusCode": 200,
        "headers": {
            **CORS_HEADERS,
            "Content-Type": "text/csv",
            "Content-Disposition": f'attachment; filename="{device_id}-readings.csv"',
        },
        "body": output.getvalue(),
    }


# ── Router ─────────────────────────────────────────────────────

def handler(event: dict, context: Any) -> dict:
    logger.info("API event: method=%s path=%s",
                event.get("requestContext", {}).get("http", {}).get("method"),
                event.get("rawPath"))

    method = event.get("requestContext", {}).get("http", {}).get("method", "GET").upper()
    path = event.get("rawPath", "")

    # CORS pre-flight
    if method == "OPTIONS":
        return {"statusCode": 204, "headers": CORS_HEADERS, "body": ""}

    routes: dict[tuple[str, str], Any] = {
        ("GET", "/api/readings"): get_readings,
        ("GET", "/api/status"): get_status,
        ("GET", "/api/settings"): get_settings,
        ("POST", "/api/settings"): update_settings,
        ("GET", "/api/alerts"): get_alerts,
        ("GET", "/api/export"): export_csv,
    }

    handler_fn = routes.get((method, path))
    if handler_fn is None:
        return _err("Not found", 404)

    try:
        return handler_fn(event)
    except Exception as exc:
        logger.exception("Unhandled error: %s", exc)
        return _err("Internal server error", 500)
