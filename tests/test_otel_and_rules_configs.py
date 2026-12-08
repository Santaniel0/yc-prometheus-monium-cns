from __future__ import annotations

import math
import re
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HARDENED_OTEL = PROJECT_ROOT / "docker-compose" / "otel-collector-hardened.yaml"
NAIVE_OTEL = PROJECT_ROOT / "docker-compose" / "otel-collector-naive.yaml"
PROM_CFG = PROJECT_ROOT / "docker-compose" / "prometheus.yml"
COMPOSE_CFG = PROJECT_ROOT / "docker-compose" / "docker-compose.yml"
RECORDING_RULES = PROJECT_ROOT / "rules" / "recording_rules.yml"
ALERTING_RULES = PROJECT_ROOT / "rules" / "alerting_rules.yml"
ALERTMANAGER_CFG = PROJECT_ROOT / "rules" / "alertmanager.yml"


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_hardened_otel_collector_structure_and_dual_write() -> None:
    cfg = _load_yaml(HARDENED_OTEL)
    exporters = cfg["exporters"]

    # Contract #1: OTLP gRPC to Yandex Monium
    otlp = exporters["otlp/monium"]
    assert otlp["endpoint"] == "ingest.monium.yandex.cloud:443"
    assert otlp["compression"] == "zstd"
    assert otlp["headers"]["Authorization"].startswith("Api-Key ")
    assert "x-monium-project" in otlp["headers"]
    assert "x-monium-cluster" in otlp["headers"]
    assert "x-monium-service" in otlp["headers"]
    assert otlp["sending_queue"]["enabled"] is True
    assert otlp["retry_on_failure"]["enabled"] is True

    # Contract #2: Managed Prometheus Remote Write
    rw = exporters["prometheusremotewrite/managed_prom"]
    assert rw["endpoint"].startswith("https://monitoring.api.cloud.yandex.net/prometheus/workspaces/")
    assert rw["endpoint"].endswith("/api/v1/write")
    assert rw["headers"]["Authorization"].startswith("Bearer ")
    assert rw["resource_to_telemetry_conversion"]["enabled"] is False
    assert "sending_queue" not in rw
    assert rw["remote_write_queue"]["enabled"] is True
    assert rw["retry_on_failure"]["enabled"] is True

    # Pipelines include all safety processors
    metrics_pipe = cfg["service"]["pipelines"]["metrics"]
    assert "transform/cardinality_guard" in metrics_pipe["processors"]
    assert "filter/drop_invalid_metrics" in metrics_pipe["processors"]
    assert set(metrics_pipe["exporters"]) == {"otlp/monium", "prometheusremotewrite/managed_prom"}

    for pipe_name in ("traces", "logs"):
        pipe = cfg["service"]["pipelines"][pipe_name]
        assert "transform/cardinality_guard" in pipe["processors"]
        assert "transform/pii_scrubber" in pipe["processors"]
        assert pipe["exporters"] == ["otlp/monium"]

    # Heartbeat metric relabeling for Dead Man's Switch (must relabel real metric, not synthetic `up`)
    scrapes = cfg["receivers"]["prometheus"]["config"]["scrape_configs"]
    otel_job = [s for s in scrapes if s["job_name"] == "otel-collector"]
    assert len(otel_job) == 1
    relabels = otel_job[0]["metric_relabel_configs"]
    hb_rules = [r for r in relabels if r.get("replacement") == "otel_collector_heartbeat"]
    assert len(hb_rules) == 1
    assert "otelcol_process_uptime" in hb_rules[0]["regex"]
    assert not hb_rules[0]["regex"].startswith("up;")


def test_cardinality_and_pii_rules_from_hardened_yaml_actually_sanitize() -> None:
    cfg = _load_yaml(HARDENED_OTEL)

    # Extract URL normalization regex & label limit directly from hardened YAML
    cg_stmts = cfg["processors"]["transform/cardinality_guard"]["metric_statements"][0]["statements"]
    url_patterns = []
    label_limit = None
    priority_keys: list[str] = []

    for stmt in cg_stmts:
        m = re.match(r'replace_pattern\(attributes\["[^"]+"\], "([^"]+)", "([^"]+)"\)', stmt)
        if m:
            url_patterns.append((m.group(1), m.group(2)))
        m_lim = re.match(r"limit\(attributes, (\d+), \[([^\]]+)\]\)", stmt)
        if m_lim:
            label_limit = int(m_lim.group(1))
            priority_keys = [k.strip().strip('"') for k in m_lim.group(2).split(",")]

    assert url_patterns, "Expected URL normalization replace_pattern statements"
    assert label_limit is not None and label_limit < 29

    # Simulate cardinality bomb input (35 labels + UUID path + NaN)
    raw_url = "/orders/550e8400-e29b-41d4-a716-446655440000"
    norm_url = raw_url
    for pat, repl in url_patterns:
        norm_url = re.sub(pat, repl, norm_url)
    assert norm_url == "/orders/{id}"

    raw_attrs = {"service": "order-api", "http.route": norm_url, "status": "200"}
    raw_attrs.update({f"dyn_label_{i:02d}": f"v{i}" for i in range(32)})
    assert len(raw_attrs) == 35

    kept = {}
    for k in priority_keys:
        if k in raw_attrs and len(kept) < label_limit:
            kept[k] = raw_attrs[k]
    for k, v in raw_attrs.items():
        if k not in kept and len(kept) < label_limit:
            kept[k] = v
    assert len(kept) <= label_limit < 29
    assert kept["service"] == "order-api"
    assert kept["http.route"] == "/orders/{id}"

    # Verify NaN/Inf filter condition logic matches IEEE-754 rules and avoids scientific notation
    hardened_text = HARDENED_OTEL.read_text(encoding="utf-8")
    assert "1e308" not in hardened_text
    drop_exprs = cfg["processors"]["filter/drop_invalid_metrics"]["metrics"]["datapoint"]
    assert any("value_double != value_double" in e for e in drop_exprs)
    assert any("1000000000000.0" in e for e in drop_exprs)
    nan_val = float("nan")
    inf_val = float("inf")
    neg_inf_val = float("-inf")
    assert nan_val != nan_val
    assert inf_val > 1000000000000.0
    assert neg_inf_val < -1000000000000.0

    # Extract PII regexes directly from hardened YAML log_statements
    pii_stmts = cfg["processors"]["transform/pii_scrubber"]["log_statements"][0]["statements"]
    assert any('attributes["http.request.header.authorization"]' in s for s in pii_stmts)
    assert any('attributes["user.email"]' in s for s in pii_stmts)
    body_patterns = []
    for stmt in pii_stmts:
        m = re.match(r'replace_pattern\(body, "([^"]+)", "([^"]+)"\)', stmt)
        if m:
            body_patterns.append((m.group(1), m.group(2)))
    assert len(body_patterns) == 3

    sample_log = "PII leak test Bearer sk-live-9988776655 card 4111-1111-1111-1234 alice.sre@example.com"
    scrubbed = sample_log
    for pat, repl in body_patterns:
        # Unescape OTTL double-quoted string literals (e.g. \\s -> \s) before regex evaluation
        ottl_regex = pat.replace("\\\\", "\\")
        scrubbed = re.sub(ottl_regex, repl, scrubbed)

    assert "sk-live-9988776655" not in scrubbed
    assert "4111-1111-1111-1234" not in scrubbed
    assert "alice.sre@example.com" not in scrubbed
    assert "[REDACTED]" in scrubbed
    assert math.isfinite(1.0)


def test_naive_otel_collector_is_unprotected_baseline() -> None:
    cfg = _load_yaml(NAIVE_OTEL)
    assert "transform/cardinality_guard" not in cfg["processors"]
    assert "transform/pii_scrubber" not in cfg["processors"]
    assert cfg["exporters"]["otlp/monium"]["sending_queue"]["enabled"] is False
    assert cfg["exporters"]["prometheusremotewrite/managed_prom"]["remote_write_queue"]["enabled"] is False
    assert cfg["exporters"]["prometheusremotewrite/managed_prom"]["resource_to_telemetry_conversion"]["enabled"] is True


def test_prometheus_and_rules_and_compose_yaml_valid() -> None:
    prom = _load_yaml(PROM_CFG)
    jobs = {j["job_name"] for j in prom["scrape_configs"]}
    assert jobs == {"order-api", "payment-worker"}

    compose = _load_yaml(COMPOSE_CFG)
    assert {"order-api", "payment-worker", "legacy-prometheus", "otel-collector"} <= set(compose["services"].keys())
    otel_ports = compose["services"]["otel-collector"]["ports"]
    assert all(str(p).startswith("127.0.0.1:") for p in otel_ports)

    rec = _load_yaml(RECORDING_RULES)
    rec_names = [r["record"] for g in rec["groups"] for r in g["rules"]]
    assert "payment_worker:error_ratio:rate5m" in rec_names

    alrt_text = ALERTING_RULES.read_text(encoding="utf-8")
    alrt = yaml.safe_load(alrt_text)
    alert_names = [r["alert"] for g in alrt["groups"] for r in g["rules"]]
    assert "PaymentWorkerHighErrorRate" in alert_names
    # Managed Prometheus rules forbid Go template loops/functions
    for forbidden in ("range ", "printf ", "humanize"):
        assert forbidden not in alrt_text

    am = _load_yaml(ALERTMANAGER_CFG)
    non_empty_channels = [
        ch
        for r in am["receivers"]
        for c in r.get("yandex_monitoring_configs", [])
        for ch in c.get("channel_names", [])
    ]
    assert len(non_empty_channels) >= 1
