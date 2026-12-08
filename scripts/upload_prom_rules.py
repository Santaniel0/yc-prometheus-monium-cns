"""Uploads or removes Managed Prometheus recording rules, alerting rules, and Alertmanager config.

Follows Yandex Managed Service for Prometheus REST API:
  - PUT/DELETE https://monitoring.api.cloud.yandex.net/prometheus/workspaces/<workspace_id>/extensions/v1/rules
  - PUT/DELETE https://monitoring.api.cloud.yandex.net/prometheus/workspaces/<workspace_id>/extensions/v1/alertmanager
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
from typing import Any

import requests
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RULES_DIR = PROJECT_ROOT / "rules"
DEFAULT_API_BASE = "https://monitoring.api.cloud.yandex.net"


def encode_file_base64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def validate_alertmanager_has_channel(alertmanager_yaml: str) -> list[str]:
    """Ensures alertmanager.yml defines at least one non-empty yandex_monitoring_configs channel_names entry."""
    doc = yaml.safe_load(alertmanager_yaml) or {}
    channels: list[str] = []
    for receiver in doc.get("receivers", []) or []:
        for cfg in receiver.get("yandex_monitoring_configs", []) or []:
            for name in cfg.get("channel_names", []) or []:
                if isinstance(name, str) and name.strip():
                    channels.append(name.strip())
    if not channels:
        raise ValueError(
            "alertmanager.yml must map at least one non-empty channel_names entry in "
            "yandex_monitoring_configs; otherwise PUT .../extensions/v1/alertmanager rejects the file."
        )
    return sorted(set(channels))


def build_rule_payload(rule_path: Path) -> dict[str, str]:
    return {
        "name": rule_path.name,
        "content": encode_file_base64(rule_path),
    }


def build_alertmanager_payload(alertmanager_path: Path) -> dict[str, str]:
    validate_alertmanager_has_channel(alertmanager_path.read_text(encoding="utf-8"))
    return {
        "content": encode_file_base64(alertmanager_path),
    }


def upload_rules_and_alertmanager(
    workspace_id: str,
    iam_token: str,
    rules_dir: Path = DEFAULT_RULES_DIR,
    *,
    api_base: str = DEFAULT_API_BASE,
    http_session: Any = None,
) -> dict[str, Any]:
    session = http_session or requests.Session()
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {iam_token}",
    }
    base = f"{api_base.rstrip('/')}/prometheus/workspaces/{workspace_id}/extensions/v1"
    results: dict[str, Any] = {"workspace_id": workspace_id, "rules": {}, "alertmanager": None}

    for rule_name in ("recording_rules.yml", "alerting_rules.yml"):
        rule_path = rules_dir / rule_name
        payload = build_rule_payload(rule_path)
        resp = session.put(f"{base}/rules", headers=headers, json=payload, timeout=20)
        resp.raise_for_status()
        results["rules"][rule_name] = resp.status_code

    am_path = rules_dir / "alertmanager.yml"
    am_payload = build_alertmanager_payload(am_path)
    am_resp = session.put(f"{base}/alertmanager", headers=headers, json=am_payload, timeout=20)
    am_resp.raise_for_status()
    results["alertmanager"] = am_resp.status_code
    return results


def cleanup_rules_and_alertmanager(
    workspace_id: str,
    iam_token: str,
    *,
    api_base: str = DEFAULT_API_BASE,
    http_session: Any = None,
) -> dict[str, Any]:
    session = http_session or requests.Session()
    headers = {"Authorization": f"Bearer {iam_token}"}
    base = f"{api_base.rstrip('/')}/prometheus/workspaces/{workspace_id}/extensions/v1"
    results: dict[str, Any] = {"workspace_id": workspace_id, "deleted_rules": {}, "deleted_alertmanager": None}

    for rule_name in ("recording_rules.yml", "alerting_rules.yml"):
        resp = session.delete(f"{base}/rules/{rule_name}", headers=headers, timeout=20)
        if resp.status_code not in (200, 204, 404):
            resp.raise_for_status()
        results["deleted_rules"][rule_name] = resp.status_code

    am_resp = session.delete(f"{base}/alertmanager", headers=headers, timeout=20)
    if am_resp.status_code not in (200, 204, 404):
        am_resp.raise_for_status()
    results["deleted_alertmanager"] = am_resp.status_code
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Upload or clean up Managed Prometheus rules and Alertmanager config.")
    parser.add_argument("--action", choices=("upload", "cleanup"), default="upload")
    parser.add_argument("--workspace-id", required=True, help="Managed Prometheus workspace ID.")
    parser.add_argument(
        "--iam-token",
        default=os.getenv("YC_IAM_TOKEN", ""),
        help="Deprecated CLI flag; prefer setting YC_IAM_TOKEN env var to avoid exposing tokens in process listings.",
    )
    parser.add_argument("--rules-dir", type=Path, default=DEFAULT_RULES_DIR)
    args = parser.parse_args()

    if not args.iam_token:
        raise SystemExit("Provide --iam-token or set YC_IAM_TOKEN (e.g. from `yc iam create-token`).")

    if args.action == "upload":
        out = upload_rules_and_alertmanager(args.workspace_id, args.iam_token, args.rules_dir)
    else:
        out = cleanup_rules_and_alertmanager(args.workspace_id, args.iam_token)
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
