"""Lambda: SNS → alert notification processor.

Triggered when the ingest Lambda publishes to the SNS alert topic.
Responsibilities:
  1. Parse the SNS notification message.
  2. Log the alert to DynamoDB AlertEvents (enables history query).
  3. (Optional) forward to additional channels (PagerDuty, Slack, etc.).

This decouples alert delivery from data ingestion and makes the
notification pipeline independently scalable and retryable.

Environment variables:
    ALERTS_TABLE – DynamoDB alerts table name
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

ALERTS_TABLE = os.environ["ALERTS_TABLE"]
REGION = os.environ.get("AWS_REGION", "us-east-1")

_dynamodb = boto3.resource("dynamodb", region_name=REGION)


def handler(event: dict, context: Any) -> None:
    """Process each SNS record in the batch."""
    for record in event.get("Records", []):
        try:
            _process_record(record)
        except Exception as exc:
            logger.error("Failed to process record: %s | error: %s", record, exc)


def _process_record(record: dict) -> None:
    sns = record.get("Sns", {})
    subject = sns.get("Subject", "")
    message = sns.get("Message", "")
    sns_timestamp = sns.get("Timestamp", datetime.now(timezone.utc).isoformat())

    logger.info("Alert notification received: subject=%s", subject)

    # Extract device_id from subject if present (format: "[EnvMonitor] ... – {device_id}")
    device_id = "unknown"
    if " – " in subject:
        device_id = subject.split(" – ")[-1].strip()

    table = _dynamodb.Table(ALERTS_TABLE)
    try:
        table.put_item(
            Item={
                "device_id": device_id,
                "timestamp": sns_timestamp,
                "notification_type": "sns",
                "subject": subject,
                "message": message,
            }
        )
        logger.info("Alert logged to DynamoDB for device %s", device_id)
    except ClientError as exc:
        logger.error("DynamoDB put_item failed: %s", exc)
        raise
