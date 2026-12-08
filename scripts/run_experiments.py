"""Live experiment driver for Prometheus -> Yandex Monium + CNS -> YMQ verification.

Supports:
  - exp1-cutover: baseline traffic + latency/500 fault injection (new error signature) + YMQ poll
  - exp2-guard: cardinality bomb (>30 labels, UUID path, NaN) + PII leak trigger
  - exp3-dlq: forces maxReceiveCount failures on YMQ consumer to verify redrive into sre-alerts-dlq
"""

from __future__ import annotations

import argparse
import json
import os
import uuid
from typing import Any

import boto3
import requests

YMQ_REGION = "ru-central1"
YMQ_ENDPOINT_URL = "https://message-queue.api.cloud.yandex.net/"


def create_ymq_client(
    access_key: str | None = None,
    secret_key: str | None = None,
    region: str = YMQ_REGION,
    endpoint_url: str = YMQ_ENDPOINT_URL,
) -> Any:
    kwargs: dict[str, Any] = {
        "service_name": "sqs",
        "region_name": region,
        "endpoint_url": endpoint_url,
    }
    ak = access_key or os.getenv("YMQ_ACCESS_KEY_ID") or os.getenv("AWS_ACCESS_KEY_ID")
    sk = secret_key or os.getenv("YMQ_SECRET_ACCESS_KEY") or os.getenv("AWS_SECRET_ACCESS_KEY")
    if ak and sk:
        kwargs["aws_access_key_id"] = ak
        kwargs["aws_secret_access_key"] = sk
    return boto3.client(**kwargs)


def run_exp1_cutover(
    order_api_url: str,
    *,
    normal_requests: int = 10,
    fault_requests: int = 8,
    error_code: str = "ERR_GATEWAY_TIMEOUT_V2",
    latency_ms: int = 850,
    http_session: Any = None,
) -> dict[str, Any]:
    session = http_session or requests.Session()
    base = order_api_url.rstrip("/")

    ok_count = 0
    for _ in range(normal_requests):
        resp = session.post(f"{base}/orders/{uuid.uuid4()}", params={"amount": 120.0}, timeout=10)
        if resp.status_code == 200:
            ok_count += 1

    fault_5xx = 0
    for _ in range(fault_requests):
        resp = session.post(
            f"{base}/fault/latency-500",
            params={"error_code": error_code, "latency_ms": latency_ms},
            timeout=15,
        )
        if resp.status_code >= 500:
            fault_5xx += 1

    return {
        "experiment": "exp1-cutover",
        "normal_200": ok_count,
        "fault_5xx": fault_5xx,
        "error_code": error_code,
    }


def run_exp2_cardinality_and_pii(
    order_api_url: str,
    *,
    series_count: int = 5,
    http_session: Any = None,
) -> dict[str, Any]:
    session = http_session or requests.Session()
    base = order_api_url.rstrip("/")

    bomb_resp = session.post(f"{base}/fault/cardinality-bomb", params={"series_count": series_count}, timeout=10)
    bomb_resp.raise_for_status()
    pii_resp = session.post(f"{base}/fault/pii-leak", timeout=10)
    pii_resp.raise_for_status()

    return {
        "experiment": "exp2-guard",
        "cardinality_bomb": bomb_resp.json(),
        "pii_leak": pii_resp.json(),
    }


def _parse_ymq_message_body(body_raw: str) -> dict[str, Any]:
    cleaned = body_raw.lstrip("\ufeff")
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        return {"raw": body_raw}

    # Support both raw Yandex CNS JSON and optional AWS SNS envelope {"TopicArn": ..., "Message": "..."}
    if (
        isinstance(payload, dict)
        and isinstance(payload.get("Message"), str)
        and ("TopicArn" in payload or payload.get("Type") == "Notification")
    ):
        try:
            inner = json.loads(payload["Message"].lstrip("\ufeff"))
            if isinstance(inner, dict):
                return inner
        except json.JSONDecodeError:
            pass
    return payload if isinstance(payload, dict) else {"value": payload}


def poll_ymq_messages(
    queue_url: str,
    *,
    max_messages: int = 5,
    wait_seconds: int = 5,
    delete_after_read: bool = False,
    sqs_client: Any = None,
) -> list[dict[str, Any]]:
    client = sqs_client or create_ymq_client()
    resp = client.receive_message(
        QueueUrl=queue_url,
        MaxNumberOfMessages=max_messages,
        WaitTimeSeconds=wait_seconds,
        MessageAttributeNames=["All"],
    )
    messages = resp.get("Messages", [])
    parsed: list[dict[str, Any]] = []
    for msg in messages:
        body_raw = msg.get("Body", "")
        body = _parse_ymq_message_body(body_raw)
        parsed.append({"message_id": msg.get("MessageId"), "body": body})
        if delete_after_read and msg.get("ReceiptHandle"):
            client.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])
    return parsed


def run_exp3_dlq_redrive(
    queue_url: str,
    dlq_url: str,
    *,
    attempts: int = 4,
    sqs_client: Any = None,
) -> dict[str, Any]:
    """Simulates a failing YMQ consumer by forcing visibility timeout=0 without deleting messages.

    Default attempts=4 corresponds to maxReceiveCount + 1 (3 + 1) so the message is redriven to DLQ.
    """
    client = sqs_client or create_ymq_client()
    rejected_ids: list[str] = []

    for _ in range(attempts):
        resp = client.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=1, WaitTimeSeconds=2)
        for msg in resp.get("Messages", []):
            rejected_ids.append(msg.get("MessageId", ""))
            # Immediately release visibility so next receive increments ApproximateReceiveCount
            client.change_message_visibility(
                QueueUrl=queue_url,
                ReceiptHandle=msg["ReceiptHandle"],
                VisibilityTimeout=0,
            )

    dlq_messages = poll_ymq_messages(dlq_url, max_messages=5, wait_seconds=5, delete_after_read=False, sqs_client=client)
    return {
        "experiment": "exp3-dlq",
        "simulated_failures": len(rejected_ids),
        "dlq_message_count": len(dlq_messages),
        "dlq_messages": dlq_messages,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run verification experiments for Prometheus -> Monium + CNS.")
    parser.add_argument("experiment", choices=("exp1-cutover", "exp2-guard", "exp3-dlq", "poll-ymq"))
    parser.add_argument("--order-api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--ymq-queue-url", default="")
    parser.add_argument("--ymq-dlq-url", default="")
    parser.add_argument("--error-code", default="ERR_GATEWAY_TIMEOUT_V2")
    parser.add_argument("--attempts", type=int, default=4, help="Receive attempts for exp3-dlq (maxReceiveCount + 1).")
    args = parser.parse_args()

    if args.experiment == "exp1-cutover":
        result = run_exp1_cutover(args.order_api_url, error_code=args.error_code)
    elif args.experiment == "exp2-guard":
        result = run_exp2_cardinality_and_pii(args.order_api_url)
    elif args.experiment == "poll-ymq":
        if not args.ymq_queue_url:
            raise SystemExit("--ymq-queue-url is required")
        result = {"messages": poll_ymq_messages(args.ymq_queue_url)}
    else:
        if not args.ymq_queue_url or not args.ymq_dlq_url:
            raise SystemExit("--ymq-queue-url and --ymq-dlq-url are required")
        result = run_exp3_dlq_redrive(args.ymq_queue_url, args.ymq_dlq_url, attempts=args.attempts)

    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
