from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "functions" / "alert_router"))

import index as alert_router  # noqa: E402


SAMPLE_MONIUM_ALARM = {
    "alertId": "alrt-composite-001",
    "alertName": "PaymentWorkerCompositeDegradation",
    "labels": {"service": "payment-worker", "env": "lab"},
    "folderId": "",  # Explicitly empty per Monium Cloud Function contract
    "alertStatus": "ALARM",
    "annotations": {
        "summary": "Payment error ratio > 5% and new error signatures detected",
        "runbook": "Check Monium Traces critical path",
    },
}


def test_build_incident_card_uses_env_folder_id_when_payload_folder_empty() -> None:
    card = alert_router.build_incident_card(
        SAMPLE_MONIUM_ALARM,
        folder_id="b1g86q4m5vej12345678",
        monium_base_url="https://monium.yandex.cloud",
    )
    assert card["folder_id"] == "b1g86q4m5vej12345678"
    assert card["event_type"] == "INCIDENT"
    assert card["severity"] == "CRITICAL"
    assert card["service"] == "payment-worker"
    assert card["monium_url"] == (
        "https://monium.yandex.cloud/folders/b1g86q4m5vej12345678/alerting/alerts/alrt-composite-001"
    )
    assert len(card["idempotency_key"]) == 32


def test_idempotency_key_is_deterministic_across_label_order() -> None:
    k1 = alert_router.build_idempotency_key("a1", "ALARM", {"b": "2", "a": "1"})
    k2 = alert_router.build_idempotency_key("a1", "ALARM", {"a": "1", "b": "2"})
    k3 = alert_router.build_idempotency_key("a1", "OK", {"a": "1", "b": "2"})
    assert k1 == k2
    assert k1 != k3


def test_default_sns_client_enforces_ru_central1_and_cns_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CNS_REGION", raising=False)
    monkeypatch.delenv("CNS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("CNS_ACCESS_KEY_ID", "YCAJE-test")
    monkeypatch.setenv("CNS_SECRET_ACCESS_KEY", "YCM-secret-test")

    with patch.object(alert_router.boto3, "client", return_value=MagicMock()) as mock_client:
        alert_router._create_sns_client()
        mock_client.assert_called_once_with(
            service_name="sns",
            region_name="ru-central1",
            endpoint_url="https://notifications.yandexcloud.net/",
            aws_access_key_id="YCAJE-test",
            aws_secret_access_key="YCM-secret-test",
        )


@mock_aws
def test_handler_end_to_end_sns_to_sqs_fanout(monkeypatch: pytest.MonkeyPatch) -> None:
    sns = boto3.client("sns", region_name="us-east-1")
    sqs = boto3.client("sqs", region_name="us-east-1")

    topic_arn = sns.create_topic(Name="prom2monium-sre-alerts")["TopicArn"]
    queue_url = sqs.create_queue(QueueName="prom2monium-sre-alerts-queue")["QueueUrl"]
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=queue_arn)

    monkeypatch.setenv("FOLDER_ID", "b1gfolder123456")
    monkeypatch.setenv("CNS_TOPIC_ARN", topic_arn)
    monkeypatch.setenv("PUBLISH_OK_STATUS", "true")

    result = alert_router.handler(SAMPLE_MONIUM_ALARM, sns_client=sns)
    assert result["statusCode"] == 200
    assert result["severity"] == "CRITICAL"
    assert result["event_type"] == "INCIDENT"
    assert result["monium_url"].endswith("/folders/b1gfolder123456/alerting/alerts/alrt-composite-001")

    msgs = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=1).get("Messages", [])
    assert len(msgs) == 1
    sns_envelope = json.loads(msgs[0]["Body"])
    card = json.loads(sns_envelope["Message"])
    assert card["alert_id"] == "alrt-composite-001"
    assert card["folder_id"] == "b1gfolder123456"
    assert card["idempotency_key"] == result["idempotency_key"]


def test_handler_filters_ok_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOLDER_ID", "b1gfolder123456")
    monkeypatch.setenv("CNS_TOPIC_ARN", "arn:aws:sns:ru-central1:000:sre-alerts")
    monkeypatch.setenv("PUBLISH_OK_STATUS", "false")

    ok_event = {**SAMPLE_MONIUM_ALARM, "alertStatus": "OK"}
    fake_sns = MagicMock()
    res = alert_router.handler(ok_event, sns_client=fake_sns)
    assert res["skipped"] is True
    assert res["reason"] == "OK_STATUS_FILTERED"
    fake_sns.publish.assert_not_called()


def test_handler_maps_no_data_dead_mans_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOLDER_ID", "b1gfolder123456")
    monkeypatch.setenv("CNS_TOPIC_ARN", "arn:aws:sns:ru-central1:000:sre-alerts")

    no_data_event = {
        "alertId": "alrt-dms-001",
        "alertName": "OTelCollectorDeadMansSwitch",
        "labels": {"service": "otel-collector"},
        "folderId": "",
        "alertStatus": "NO_DATA",
        "annotations": {"summary": "No heartbeat from otel-collector for 5m"},
    }
    fake_sns = MagicMock()
    fake_sns.publish.return_value = {"MessageId": "msg-no-data-1"}

    res = alert_router.handler(json.dumps({"body": json.dumps(no_data_event)}), sns_client=fake_sns)
    assert res["severity"] == "HIGH"
    assert res["event_type"] == "INCIDENT"
    assert res["message_id"] == "msg-no-data-1"


def test_handler_requires_folder_id_and_topic_arn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FOLDER_ID", raising=False)
    monkeypatch.setenv("CNS_TOPIC_ARN", "arn:aws:sns:ru-central1:000:sre-alerts")
    with pytest.raises(ValueError, match="FOLDER_ID"):
        alert_router.handler(SAMPLE_MONIUM_ALARM, sns_client=MagicMock())

    monkeypatch.setenv("FOLDER_ID", "b1gfolder123456")
    monkeypatch.delenv("CNS_TOPIC_ARN", raising=False)
    with pytest.raises(ValueError, match="CNS_TOPIC_ARN"):
        alert_router.handler(SAMPLE_MONIUM_ALARM, sns_client=MagicMock())


def test_handler_strips_utf8_bom_in_str_bytes_body_and_base64(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOLDER_ID", "b1gfolder123456")
    monkeypatch.setenv("CNS_TOPIC_ARN", "arn:aws:sns:ru-central1:000:sre-alerts")

    raw_json = json.dumps(SAMPLE_MONIUM_ALARM)
    bom_str = "\ufeff" + raw_json
    bom_bytes = raw_json.encode("utf-8-sig")
    bom_body_event = {"body": "\ufeff" + raw_json}
    bom_b64_event = {
        "body": base64.b64encode(bom_bytes).decode("ascii"),
        "isBase64Encoded": True,
    }

    for payload in (bom_str, bom_bytes, bom_body_event, bom_b64_event):
        fake_sns = MagicMock()
        fake_sns.publish.return_value = {"MessageId": "msg-bom-ok"}
        res = alert_router.handler(payload, sns_client=fake_sns)
        assert res["statusCode"] == 200
        assert res["severity"] == "CRITICAL"
        published = json.loads(fake_sns.publish.call_args.kwargs["Message"])
        assert published["alert_id"] == "alrt-composite-001"
        assert published["alert_status"] == "ALARM"


def test_handler_sanitizes_subject_newlines_and_blank_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOLDER_ID", "b1gfolder123456")
    monkeypatch.setenv("CNS_TOPIC_ARN", "arn:aws:sns:ru-central1:000:sre-alerts")

    tricky_event = {
        **SAMPLE_MONIUM_ALARM,
        "alertName": "Payment\nDegradation\r\nAlert",
        "labels": {"service": "   "},
    }
    fake_sns = MagicMock()
    fake_sns.publish.return_value = {"MessageId": "msg-clean"}

    res = alert_router.handler(tricky_event, sns_client=fake_sns)
    assert res["statusCode"] == 200
    call_kwargs = fake_sns.publish.call_args.kwargs
    assert "\n" not in call_kwargs["Subject"]
    assert "\r" not in call_kwargs["Subject"]
    assert call_kwargs["MessageAttributes"]["service"]["StringValue"] == "unknown"
