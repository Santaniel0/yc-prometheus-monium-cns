"""Provisions Yandex Cloud Notification Service (CNS) topic and fan-out subscriptions.

Mandatory requirement:
  Creating a CNS topic that delivers to Yandex Message Queue (YMQ) MUST include
  the `SQSServiceAccountId` attribute pointing to a service account with the
  `ymq.writer` role on the target folder.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

import boto3

CNS_REGION = "ru-central1"
CNS_ENDPOINT_URL = "https://notifications.yandexcloud.net/"


def create_cns_client(
    access_key: str | None = None,
    secret_key: str | None = None,
    region: str = CNS_REGION,
    endpoint_url: str = CNS_ENDPOINT_URL,
) -> Any:
    kwargs: dict[str, Any] = {
        "service_name": "sns",
        "region_name": region,
        "endpoint_url": endpoint_url,
    }
    ak = access_key or os.getenv("AWS_ACCESS_KEY_ID") or os.getenv("CNS_ACCESS_KEY_ID")
    sk = secret_key or os.getenv("AWS_SECRET_ACCESS_KEY") or os.getenv("CNS_SECRET_ACCESS_KEY")
    if ak and sk:
        kwargs["aws_access_key_id"] = ak
        kwargs["aws_secret_access_key"] = sk
    return boto3.client(**kwargs)


def setup_cns_fanout(
    topic_name: str,
    sqs_service_account_id: str,
    ymq_queue_url: str,
    *,
    sms_phone: str | None = None,
    logging_path: str | None = None,
    sns_client: Any = None,
) -> dict[str, Any]:
    if not topic_name.strip():
        raise ValueError("topic_name must not be empty")
    if not sqs_service_account_id.strip():
        raise ValueError("sqs_service_account_id is mandatory for CNS -> YMQ delivery")
    if not ymq_queue_url.strip():
        raise ValueError("ymq_queue_url must not be empty")

    client = sns_client or create_cns_client()

    attributes: dict[str, str] = {
        "SQSServiceAccountId": sqs_service_account_id.strip(),
    }
    if logging_path:
        attributes["LoggingPath"] = logging_path.strip()

    topic_resp = client.create_topic(Name=topic_name.strip(), Attributes=attributes)
    topic_arn = topic_resp["TopicArn"]

    # For YMQ subscriptions in Yandex CNS, Endpoint MUST be the Queue URL (not ARN).
    sqs_sub = client.subscribe(
        TopicArn=topic_arn,
        Protocol="sqs",
        Endpoint=ymq_queue_url.strip(),
        ReturnSubscriptionArn=True,
    )

    result: dict[str, Any] = {
        "topic_name": topic_name.strip(),
        "topic_arn": topic_arn,
        "sqs_service_account_id": sqs_service_account_id.strip(),
        "ymq_queue_url": ymq_queue_url.strip(),
        "sqs_subscription_arn": sqs_sub.get("SubscriptionArn", ""),
        "logging_path": logging_path or "",
    }

    if sms_phone:
        sms_sub = client.subscribe(
            TopicArn=topic_arn,
            Protocol="sms",
            Endpoint=sms_phone.strip(),
            ReturnSubscriptionArn=True,
        )
        result["sms_subscription_arn"] = sms_sub.get("SubscriptionArn", "")

    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Create Yandex CNS topic with SQSServiceAccountId and YMQ subscription.")
    parser.add_argument("--topic-name", default="prom2monium-sre-alerts", help="CNS topic name.")
    parser.add_argument("--sqs-service-account-id", required=True, help="SA ID with ymq.writer role (mandatory for YMQ).")
    parser.add_argument("--ymq-queue-url", required=True, help="Target YMQ Queue URL (from terraform output -raw ymq_queue_url).")
    parser.add_argument("--sms-phone", default=None, help="Optional E.164 phone number verified in CNS SMS Sandbox.")
    parser.add_argument("--logging-path", default=None, help="Optional Cloud Logging path '<folder_id>' or '<folder_id>/<log_group_id>'.")
    args = parser.parse_args()

    result = setup_cns_fanout(
        topic_name=args.topic_name,
        sqs_service_account_id=args.sqs_service_account_id,
        ymq_queue_url=args.ymq_queue_url,
        sms_phone=args.sms_phone,
        logging_path=args.logging_path,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
