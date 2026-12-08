output "vm_public_ip" {
  description = "Public IPv4 address of the observability lab VM."
  value       = yandex_compute_instance.observability_vm.network_interface[0].nat_ip_address
}

output "vm_internal_ip" {
  description = "Private IPv4 address of the observability lab VM."
  value       = yandex_compute_instance.observability_vm.network_interface[0].ip_address
}

output "monium_project" {
  description = "x-monium-project header value for OTLP gRPC ingestion."
  value       = local.monium_project
}

output "sa_otel_otlp_id" {
  description = "Service account ID for Monium OTLP gRPC ingestion (monium.telemetry.writer)."
  value       = yandex_iam_service_account.otel_otlp.id
}

output "otel_otlp_api_key" {
  description = "Scoped API key (yc.monium.telemetry.write) for OTel Collector OTLP gRPC exporter."
  value       = yandex_iam_service_account_api_key.otel_otlp_key.secret_key
  sensitive   = true
}

output "sa_prom_remote_write_id" {
  description = "Service account ID for Managed Prometheus Remote Write (monitoring.editor)."
  value       = yandex_iam_service_account.prom_remote_write.id
}

output "prom_remote_write_api_key" {
  description = "API key for Managed Prometheus Remote Write bearer_token."
  value       = yandex_iam_service_account_api_key.prom_remote_write_key.secret_key
  sensitive   = true
}

output "sa_alert_invoker_id" {
  description = "Service account ID to attach to the Monium Cloud Function notification channel."
  value       = yandex_iam_service_account.alert_invoker.id
}

output "sa_cns_publisher_id" {
  description = "Service account ID used by Cloud Function to publish into CNS (folder-level notifications.publisher)."
  value       = yandex_iam_service_account.cns_publisher.id
}

output "sa_cns_to_ymq_id" {
  description = "Service account ID (ymq.writer) to pass as SQSServiceAccountId when creating the CNS topic."
  value       = yandex_iam_service_account.cns_to_ymq.id
}

output "cns_publisher_access_key" {
  description = "Static access key ID for CNS operations (also stored in Lockbox)."
  value       = yandex_iam_service_account_static_access_key.cns_publisher_key.access_key
  sensitive   = true
}

output "cns_publisher_secret_key" {
  description = "Static secret access key for CNS operations (also stored in Lockbox)."
  value       = yandex_iam_service_account_static_access_key.cns_publisher_key.secret_key
  sensitive   = true
}

output "ymq_queue_url" {
  description = "URL of the primary sre-alerts-queue YMQ queue (used as --notification-endpoint for CNS SQS subscription)."
  value       = yandex_message_queue.sre_alerts_queue.id
}

output "ymq_queue_arn" {
  description = "ARN of the primary sre-alerts-queue YMQ queue."
  value       = yandex_message_queue.sre_alerts_queue.arn
}

output "ymq_dlq_url" {
  description = "URL of the sre-alerts-dlq Dead Letter Queue."
  value       = yandex_message_queue.sre_alerts_dlq.id
}

output "ymq_dlq_arn" {
  description = "ARN of the sre-alerts-dlq Dead Letter Queue."
  value       = yandex_message_queue.sre_alerts_dlq.arn
}

output "ymq_provisioner_access_key" {
  description = "Static access key ID for reading YMQ queues in verification scripts."
  value       = yandex_iam_service_account_static_access_key.ymq_provisioner_key.access_key
  sensitive   = true
}

output "ymq_provisioner_secret_key" {
  description = "Static secret access key for reading YMQ queues in verification scripts."
  value       = yandex_iam_service_account_static_access_key.ymq_provisioner_key.secret_key
  sensitive   = true
}

output "alert_router_function_id" {
  description = "ID of the deployed alert-router-to-cns Cloud Function."
  value       = yandex_function.alert_router_to_cns.id
}

output "lockbox_secret_id" {
  description = "ID of the Lockbox secret storing CNS credentials."
  value       = yandex_lockbox_secret.cns_credentials.id
}
