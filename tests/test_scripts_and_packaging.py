from __future__ import annotations

import base64
import json
import sys
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import hcl2
import pytest
from moto import mock_aws

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from scripts.cleanup_cns import cleanup_cns_topic  # noqa: E402
from scripts.package_function import build_function_zip  # noqa: E402
from scripts.run_experiments import (  # noqa: E402
    poll_ymq_messages,
    run_exp1_cutover,
    run_exp2_cardinality_and_pii,
    run_exp3_dlq_redrive,
)
from scripts.setup_cns import setup_cns_fanout  # noqa: E402
from scripts.upload_prom_rules import (  # noqa: E402
    cleanup_rules_and_alertmanager,
    upload_rules_and_alertmanager,
    validate_alertmanager_has_channel,
)


def test_package_function_zip_is_deterministic(tmp_path: Path) -> None:
    z1 = tmp_path / "router1.zip"
    z2 = tmp_path / "router2.zip"
    r1 = build_function_zip(out_zip=z1)
    r2 = build_function_zip(out_zip=z2)

    assert r1["sha256_base64"] == r2["sha256_base64"]
    with zipfile.ZipFile(z1, "r") as zf:
        assert sorted(zf.namelist()) == ["index.py", "requirements.txt"]


def test_setup_cns_enforces_mandatory_sqs_service_account_id() -> None:
    fake_sns = MagicMock()
    fake_sns.create_topic.return_value = {"TopicArn": "arn:aws:sns:ru-central1:000:prom2monium-sre-alerts"}
    fake_sns.subscribe.side_effect = [
        {"SubscriptionArn": "arn:aws:sns:ru-central1:000:prom2monium-sre-alerts:sub-sqs"},
        {"SubscriptionArn": "arn:aws:sns:ru-central1:000:prom2monium-sre-alerts:sub-sms"},
    ]

    res = setup_cns_fanout(
        topic_name="prom2monium-sre-alerts",
        sqs_service_account_id="ajesa1234567890",
        ymq_queue_url="https://message-queue.api.cloud.yandex.net/b1g.../dj6.../prom2monium-sre-alerts-queue",
        sms_phone="+79991112233",
        logging_path="b1gfolder/e23loggroup",
        sns_client=fake_sns,
    )

    fake_sns.create_topic.assert_called_once_with(
        Name="prom2monium-sre-alerts",
        Attributes={
            "SQSServiceAccountId": "ajesa1234567890",
            "LoggingPath": "b1gfolder/e23loggroup",
        },
    )
    assert res["sqs_subscription_arn"].endswith(":sub-sqs")
    assert res["sms_subscription_arn"].endswith(":sub-sms")

    with pytest.raises(ValueError, match="sqs_service_account_id"):
        setup_cns_fanout(
            topic_name="prom2monium-sre-alerts",
            sqs_service_account_id="",
            ymq_queue_url="https://message-queue.api.cloud.yandex.net/q",
            sns_client=fake_sns,
        )


@mock_aws
def test_cleanup_cns_removes_subscriptions_and_topic() -> None:
    sns = boto3.client("sns", region_name="us-east-1")
    sqs = boto3.client("sqs", region_name="us-east-1")
    topic_arn = sns.create_topic(Name="test-cleanup-topic")["TopicArn"]
    q_url = sqs.create_queue(QueueName="test-q")["QueueUrl"]
    q_arn = sqs.get_queue_attributes(QueueUrl=q_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=q_arn)

    out = cleanup_cns_topic(topic_arn, sns_client=sns)
    assert out["deleted_topic_arn"] == topic_arn
    assert len(out["removed_subscriptions"]) == 1
    assert sns.list_topics()["Topics"] == []


def test_upload_and_cleanup_prom_rules_base64_contract() -> None:
    fake_session = MagicMock()
    put_resp = MagicMock(status_code=204)
    put_resp.raise_for_status.return_value = None
    fake_session.put.return_value = put_resp
    fake_session.delete.return_value = MagicMock(status_code=204)

    res = upload_rules_and_alertmanager(
        workspace_id="monw12345",
        iam_token="t1.fake-token",
        rules_dir=PROJECT_ROOT / "rules",
        http_session=fake_session,
    )
    assert res["rules"] == {"recording_rules.yml": 204, "alerting_rules.yml": 204}
    assert res["alertmanager"] == 204
    assert fake_session.put.call_count == 3

    # Verify Base64 payload of alertmanager PUT
    am_call = fake_session.put.call_args_list[2]
    assert am_call.args[0].endswith("/prometheus/workspaces/monw12345/extensions/v1/alertmanager")
    decoded = base64.b64decode(am_call.kwargs["json"]["content"]).decode("utf-8")
    assert "yandex_monitoring_configs" in decoded

    del_res = cleanup_rules_and_alertmanager("monw12345", "t1.fake-token", http_session=fake_session)
    assert del_res["deleted_alertmanager"] == 204

    # 404 is tolerated during cleanup, while 401/500 must fail loudly
    not_found = MagicMock(status_code=404)
    fake_session.delete.return_value = not_found
    del_404 = cleanup_rules_and_alertmanager("monw12345", "t1.fake-token", http_session=fake_session)
    assert del_404["deleted_alertmanager"] == 404

    unauth = MagicMock(status_code=401)
    unauth.raise_for_status.side_effect = RuntimeError("401 Unauthorized")
    fake_session.delete.return_value = unauth
    with pytest.raises(RuntimeError, match="401"):
        cleanup_rules_and_alertmanager("monw12345", "t1.fake-token", http_session=fake_session)

    with pytest.raises(ValueError, match="channel_names"):
        validate_alertmanager_has_channel("receivers:\n  - name: empty\n    yandex_monitoring_configs:\n      - channel_names: []\n")


@mock_aws
def test_run_experiments_drivers_and_dlq_redrive() -> None:
    fake_http = MagicMock()

    def _post(url: str, **kwargs):
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        if "/orders/" in url:
            resp.status_code = 200
        elif "/fault/latency-500" in url:
            resp.status_code = 500
        elif "/fault/cardinality-bomb" in url:
            resp.status_code = 200
            resp.json.return_value = {"injected_series": 5, "labels_per_series": 35, "nan_injected": True}
        elif "/fault/pii-leak" in url:
            resp.status_code = 200
            resp.json.return_value = {"pii_emitted": True}
        return resp

    fake_http.post.side_effect = _post

    r1 = run_exp1_cutover("http://127.0.0.1:8000", normal_requests=3, fault_requests=2, http_session=fake_http)
    assert r1["normal_200"] == 3
    assert r1["fault_5xx"] == 2

    r2 = run_exp2_cardinality_and_pii("http://127.0.0.1:8000", series_count=5, http_session=fake_http)
    assert r2["cardinality_bomb"]["labels_per_series"] == 35
    assert r2["pii_leak"]["pii_emitted"] is True

    # Simulate YMQ redrive policy into DLQ with real maxReceiveCount=3 and default attempts=4
    sqs = boto3.client("sqs", region_name="us-east-1")
    dlq_url = sqs.create_queue(QueueName="sre-alerts-dlq", Attributes={"VisibilityTimeout": "0"})["QueueUrl"]
    dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    main_url = sqs.create_queue(
        QueueName="sre-alerts-queue",
        Attributes={"RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"})},
    )["QueueUrl"]
    sqs.send_message(QueueUrl=main_url, MessageBody=json.dumps({"alert_id": "alrt-1", "severity": "CRITICAL"}))

    r3 = run_exp3_dlq_redrive(main_url, dlq_url, sqs_client=sqs)
    assert r3["simulated_failures"] == 3
    assert r3["dlq_message_count"] == 1
    assert r3["dlq_messages"][0]["body"]["alert_id"] == "alrt-1"

    polled = poll_ymq_messages(dlq_url, wait_seconds=1, delete_after_read=True, sqs_client=sqs)
    assert len(polled) == 1

    # Verify poll_ymq_messages supports both raw CNS JSON (with BOM) and AWS SNS envelope
    sqs.send_message(QueueUrl=dlq_url, MessageBody="\ufeff" + json.dumps({"alert_id": "raw-bom-1", "severity": "HIGH"}))
    sns_wrapped = json.dumps(
        {
            "Type": "Notification",
            "TopicArn": "arn:aws:sns:ru-central1:000:prom2monium-sre-alerts",
            "Message": json.dumps({"alert_id": "sns-env-2", "severity": "CRITICAL"}),
        }
    )
    sqs.send_message(QueueUrl=dlq_url, MessageBody=sns_wrapped)

    both = poll_ymq_messages(dlq_url, max_messages=5, wait_seconds=1, delete_after_read=True, sqs_client=sqs)
    alert_ids = {m["body"]["alert_id"] for m in both}
    assert alert_ids == {"raw-bom-1", "sns-env-2"}


def _unquote(val: str) -> str:
    return val.strip('"') if isinstance(val, str) else val


def test_terraform_hcl_enforces_mandatory_iam_and_lockbox_contracts() -> None:
    with (PROJECT_ROOT / "infra" / "main.tf").open("r", encoding="utf-8") as fh:
        tf = hcl2.load(fh)

    folder_iam = {}
    lockbox_iam = {}
    sa_iam = {}
    fn_iam = {}
    resource_types = set()
    fn_block = None
    for res in tf.get("resource", []):
        for rtype, instances in res.items():
            clean_type = _unquote(rtype)
            resource_types.add(clean_type)
            if clean_type == "yandex_resourcemanager_folder_iam_member":
                for name, body in instances.items():
                    folder_iam[_unquote(name)] = body
            elif clean_type == "yandex_lockbox_secret_iam_member":
                for name, body in instances.items():
                    lockbox_iam[_unquote(name)] = body
            elif clean_type == "yandex_iam_service_account_iam_member":
                for name, body in instances.items():
                    sa_iam[_unquote(name)] = body
            elif clean_type == "yandex_function_iam_binding":
                for name, body in instances.items():
                    fn_iam[_unquote(name)] = body
            elif clean_type == "yandex_function":
                for name, body in instances.items():
                    if _unquote(name) == "alert_router_to_cns":
                        fn_block = body

    # Deprecated Monitoring v3 dashboard must not be present
    assert "yandex_monitoring_dashboard" not in resource_types

    # Folder-level IAM contracts (where Yandex Cloud IAM requires folder scope)
    assert _unquote(folder_iam["cns_to_ymq_writer"]["role"]) == "ymq.writer"
    assert _unquote(folder_iam["cns_to_ymq_invoker"]["role"]) == "functions.functionInvoker"
    assert _unquote(folder_iam["cns_publisher_role"]["role"]) == "notifications.publisher"
    assert _unquote(folder_iam["otel_otlp_writer"]["role"]) == "monium.telemetry.writer"
    assert _unquote(folder_iam["prom_remote_write_editor"]["role"]) == "monitoring.editor"
    assert _unquote(folder_iam["alert_invoker_viewer"]["role"]) == "functions.viewer"
    assert _unquote(folder_iam["ymq_provisioner_cns_admin"]["role"]) == "notifications.admin"

    # Resource-scoped least-privilege IAM contracts
    assert _unquote(lockbox_iam["cns_publisher_lockbox"]["role"]) == "lockbox.payloadViewer"
    assert _unquote(sa_iam["ymq_provisioner_sa_user"]["role"]) == "iam.serviceAccounts.user"
    assert _unquote(fn_iam["alert_invoker_invoker"]["role"]) == "functions.functionInvoker"

    # Mandatory Fix #5: Cloud Function sets FOLDER_ID env and uses Lockbox secrets + async_invocation
    assert fn_block is not None
    env = {_unquote(k): _unquote(v) for k, v in fn_block["environment"].items()}
    assert "FOLDER_ID" in env
    assert env["CNS_REGION"] == "ru-central1"
    assert env["CNS_ENDPOINT_URL"] == "https://notifications.yandexcloud.net/"
    assert len(fn_block["secrets"]) == 2
    assert len(fn_block["async_invocation"]) == 1
