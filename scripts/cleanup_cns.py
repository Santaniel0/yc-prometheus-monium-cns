"""Cleanly removes Yandex Cloud Notification Service (CNS) subscriptions and topic."""

from __future__ import annotations

import argparse
import json
from typing import Any

try:
    from scripts.setup_cns import create_cns_client
except ImportError:  # pragma: no cover
    from setup_cns import create_cns_client


def cleanup_cns_topic(topic_arn: str, *, sns_client: Any = None) -> dict[str, Any]:
    if not topic_arn.strip():
        raise ValueError("topic_arn must not be empty")

    client = sns_client or create_cns_client()
    removed_subs: list[str] = []

    next_token: str | None = None
    while True:
        kwargs: dict[str, Any] = {"TopicArn": topic_arn.strip()}
        if next_token:
            kwargs["NextToken"] = next_token
        resp = client.list_subscriptions_by_topic(**kwargs)
        for sub in resp.get("Subscriptions", []):
            sub_arn = sub.get("SubscriptionArn", "")
            if sub_arn and sub_arn.startswith("arn:"):
                client.unsubscribe(SubscriptionArn=sub_arn)
                removed_subs.append(sub_arn)
        next_token = resp.get("NextToken")
        if not next_token:
            break

    client.delete_topic(TopicArn=topic_arn.strip())
    return {
        "deleted_topic_arn": topic_arn.strip(),
        "removed_subscriptions": removed_subs,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Unsubscribe all endpoints and delete a Yandex CNS topic.")
    parser.add_argument("--topic-arn", required=True, help="ARN of the CNS topic to delete.")
    args = parser.parse_args()

    result = cleanup_cns_topic(topic_arn=args.topic_arn)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
