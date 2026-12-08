"""Yandex Cloud Function: alert-router-to-cns.

Receives native Yandex Monium alert payloads, builds an SRE incident card with a
deep-link (using FOLDER_ID from environment because Monium passes an empty folderId),
and publishes it to Yandex Cloud Notification Service (SNS-compatible API) for
fan-out into YMQ (+ DLQ) and optional SMS Sandbox subscribers.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

import boto3

DEFAULT_CNS_REGION = "ru-central1"
DEFAULT_CNS_ENDPOINT = "https://notifications.yandexcloud.net/"
DEFAULT_MONIUM_BASE_URL = "https://monium.yandex.cloud"

STATUS_TO_SEVERITY = {
    "ALARM": "CRITICAL",
    "NO_DATA": "HIGH",
    "WARN": "WARNING",
    "ERROR": "HIGH",
    "OK": "RESOLVED",
}

logger = logging.getLogger("alert_router_to_cns")
logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())


def _loads_json_no_bom(raw: str | bytes | bytearray) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8-sig")
    else:
        text = raw.lstrip("\ufeff")
    return json.loads(text)


def _parse_event(event: Any) -> dict[str, Any]:
    if isinstance(event, (str, bytes, bytearray)):
        event = _loads_json_no_bom(event)
    if isinstance(event, dict):
        if "body" in event and isinstance(event["body"], (str, bytes, bytearray)):
            raw_body: str | bytes | bytearray = event["body"]
            if event.get("isBase64Encoded") and isinstance(raw_body, str):
                try:
                    raw_body = base64.b64decode(raw_body).decode("utf-8-sig")
                except Exception:
                    pass
            try:
                parsed = _loads_json_no_bom(raw_body)
                if isinstance(parsed, dict) and ("alertId" in parsed or "alertName" in parsed):
                    return parsed
            except json.JSONDecodeError:
                pass
        return event
    raise ValueError(f"Unsupported event type: {type(event).__name__}")


def build_idempotency_key(alert_id: str, status: str, labels: dict[str, Any]) -> str:
    canonical_labels = json.dumps(labels, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    raw = f"{alert_id}|{status}|{canonical_labels}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def build_monium_deeplink(folder_id: str, alert_id: str, base_url: str = DEFAULT_MONIUM_BASE_URL) -> str:
    base = base_url.rstrip("/")
    if folder_id and alert_id:
        return f"{base}/folders/{folder_id}/alerting/alerts/{alert_id}"
    if folder_id:
        return f"{base}/folders/{folder_id}/alerting/alerts"
    return f"{base}/alerting/alerts"


def build_incident_card(payload: dict[str, Any], folder_id: str, monium_base_url: str) -> dict[str, Any]:
    alert_id = str(payload.get("alertId") or "unknown-alert")
    alert_name = str(payload.get("alertName") or "Unnamed Monium Alert")
    status = str(payload.get("alertStatus") or "UNKNOWN").upper()
    labels = payload.get("labels") if isinstance(payload.get("labels"), dict) else {}
    annotations = payload.get("annotations") if isinstance(payload.get("annotations"), dict) else {}

    severity = STATUS_TO_SEVERITY.get(status, "INFO")
    event_type = "RECOVERY" if status == "OK" else "INCIDENT"
    idempotency_key = build_idempotency_key(alert_id, status, labels)
    deeplink = build_monium_deeplink(folder_id, alert_id, monium_base_url)

    service_name = str(labels.get("service") or labels.get("job") or "").strip() or "unknown"
    summary = str(
        annotations.get("summary")
        or annotations.get("description")
        or f"[{status}] {alert_name} (service={service_name})"
    )

    return {
        "schema_version": "1.0",
        "source": "yandex-monium",
        "event_type": event_type,
        "severity": severity,
        "alert_id": alert_id,
        "alert_name": alert_name,
        "alert_status": status,
        "folder_id": folder_id,
        "service": service_name,
        "summary": summary,
        "labels": labels,
        "annotations": annotations,
        "monium_url": deeplink,
        "idempotency_key": idempotency_key,
        "routed_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def _create_sns_client() -> Any:
    region = os.getenv("CNS_REGION", DEFAULT_CNS_REGION)
    endpoint_url = os.getenv("CNS_ENDPOINT_URL", DEFAULT_CNS_ENDPOINT)
    access_key = os.getenv("CNS_ACCESS_KEY_ID")
    secret_key = os.getenv("CNS_SECRET_ACCESS_KEY")

    kwargs: dict[str, Any] = {
        "service_name": "sns",
        "region_name": region,
        "endpoint_url": endpoint_url,
    }
    if access_key and secret_key:
        kwargs["aws_access_key_id"] = access_key
        kwargs["aws_secret_access_key"] = secret_key

    return boto3.client(**kwargs)


def handler(event: Any, context: Any = None, *, sns_client: Any = None) -> dict[str, Any]:
    payload = _parse_event(event)

    # Mandatory fix #5: Monium sends empty "folderId" in Cloud Function payloads.
    # Always source FOLDER_ID from function environment variables (fallback only if env absent).
    folder_id = os.getenv("FOLDER_ID", "").strip() or str(payload.get("folderId") or "").strip()
    if not folder_id:
        raise ValueError("FOLDER_ID environment variable is required to build Monium deep-links")

    topic_arn = os.getenv("CNS_TOPIC_ARN", "").strip()
    if not topic_arn:
        raise ValueError("CNS_TOPIC_ARN environment variable is required")

    monium_base_url = os.getenv("MONIUM_BASE_URL", DEFAULT_MONIUM_BASE_URL)
    publish_ok = os.getenv("PUBLISH_OK_STATUS", "true").lower() in {"1", "true", "yes"}

    card = build_incident_card(payload, folder_id=folder_id, monium_base_url=monium_base_url)

    if card["alert_status"] == "OK" and not publish_ok:
        logger.info("Skipping OK recovery notification for alert_id=%s", card["alert_id"])
        return {
            "statusCode": 200,
            "skipped": True,
            "reason": "OK_STATUS_FILTERED",
            "idempotency_key": card["idempotency_key"],
        }

    subject = " ".join(f"[{card['severity']}] {card['alert_status']}: {card['alert_name']}".split())[:100]
    message_body = json.dumps(card, ensure_ascii=False)

    client = sns_client or _create_sns_client()
    response = client.publish(
        TopicArn=topic_arn,
        Subject=subject,
        Message=message_body,
        MessageAttributes={
            "alert_status": {"DataType": "String", "StringValue": card["alert_status"]},
            "severity": {"DataType": "String", "StringValue": card["severity"]},
            "event_type": {"DataType": "String", "StringValue": card["event_type"]},
            "service": {"DataType": "String", "StringValue": card["service"]},
            "idempotency_key": {"DataType": "String", "StringValue": card["idempotency_key"]},
        },
    )

    message_id = response.get("MessageId", "")
    logger.info(
        "Published alert_id=%s status=%s severity=%s message_id=%s idempotency_key=%s",
        card["alert_id"],
        card["alert_status"],
        card["severity"],
        message_id,
        card["idempotency_key"],
    )

    return {
        "statusCode": 200,
        "message_id": message_id,
        "topic_arn": topic_arn,
        "idempotency_key": card["idempotency_key"],
        "event_type": card["event_type"],
        "severity": card["severity"],
        "monium_url": card["monium_url"],
    }
