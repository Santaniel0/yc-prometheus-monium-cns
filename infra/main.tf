terraform {
  backend "local" {}
  required_version = ">= 1.6.0"

  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "~> 0.228.0"
    }
  }
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
  zone      = var.zone
}

locals {
  common_labels = {
    project = "prom-to-monium-cns"
    managed = "terraform"
  }
  monium_project = "folder__${var.folder_id}"
}

# -----------------------------------------------------------------------------
# 1. Network & Security Group
# -----------------------------------------------------------------------------

resource "yandex_vpc_network" "observability_net" {
  name        = "${var.name_prefix}-net"
  description = "VPC network for Prometheus-to-Monium migration lab"
  labels      = local.common_labels
}

resource "yandex_vpc_subnet" "observability_subnet" {
  name           = "${var.name_prefix}-subnet"
  description    = "Subnet for the observability lab VM"
  zone           = var.zone
  network_id     = yandex_vpc_network.observability_net.id
  v4_cidr_blocks = [var.subnet_cidr]
  labels         = local.common_labels
}

resource "yandex_vpc_security_group" "observability_sg" {
  name        = "${var.name_prefix}-sg"
  description = "Restrict inbound access to admin CIDR; allow outbound TLS to Monium and registries"
  network_id  = yandex_vpc_network.observability_net.id
  labels      = local.common_labels

  ingress {
    protocol       = "TCP"
    description    = "SSH access from admin CIDR"
    v4_cidr_blocks = [var.admin_cidr]
    port           = 22
  }

  ingress {
    protocol       = "TCP"
    description    = "Order API and fault-injection endpoints from admin CIDR"
    v4_cidr_blocks = [var.admin_cidr]
    port           = 8000
  }

  ingress {
    protocol       = "TCP"
    description    = "Legacy Prometheus UI for dual-write comparison from admin CIDR"
    v4_cidr_blocks = [var.admin_cidr]
    port           = 9090
  }

  egress {
    protocol       = "ANY"
    description    = "Allow outbound HTTPS/gRPC to Monium, Managed Prometheus, and container registries"
    v4_cidr_blocks = ["0.0.0.0/0"]
    from_port      = 0
    to_port        = 65535
  }
}

# -----------------------------------------------------------------------------
# 2. Least-Privilege Service Accounts & IAM Roles
# -----------------------------------------------------------------------------

# SA #1: OTLP gRPC writer -> ingest.monium.yandex.cloud:443 (scope yc.monium.telemetry.write)
resource "yandex_iam_service_account" "otel_otlp" {
  name        = "${var.name_prefix}-sa-otel-otlp"
  description = "Pushes OTLP metrics, traces, and logs to Yandex Monium gRPC endpoint"
}

resource "yandex_resourcemanager_folder_iam_member" "otel_otlp_writer" {
  folder_id = var.folder_id
  role      = "monium.telemetry.writer"
  member    = "serviceAccount:${yandex_iam_service_account.otel_otlp.id}"
}

resource "yandex_iam_service_account_api_key" "otel_otlp_key" {
  service_account_id = yandex_iam_service_account.otel_otlp.id
  description        = "Scoped API key for Monium OTLP gRPC ingestion"
  scopes             = ["yc.monium.telemetry.write"]
}

# SA #2: Managed Prometheus Remote Write -> monitoring.api.cloud.yandex.net
# Kept separate from OTLP SA because yc.monium.telemetry.write scope does not cover Prometheus Remote Write.
# Note: Managed Prometheus Remote Write requires monitoring.editor; there is no narrower API key scope for Remote Write yet.
resource "yandex_iam_service_account" "prom_remote_write" {
  name        = "${var.name_prefix}-sa-prom-rw"
  description = "Pushes Prometheus Remote Write samples to Managed Prometheus workspace"
}

resource "yandex_resourcemanager_folder_iam_member" "prom_remote_write_editor" {
  folder_id = var.folder_id
  role      = "monitoring.editor"
  member    = "serviceAccount:${yandex_iam_service_account.prom_remote_write.id}"
}

resource "yandex_iam_service_account_api_key" "prom_remote_write_key" {
  service_account_id = yandex_iam_service_account.prom_remote_write.id
  description        = "API key for Managed Prometheus Remote Write bearer_token (isolated to dedicated prom-rw SA)"
}

# SA #3: Monium Alert Notification Channel invoker -> Cloud Function
resource "yandex_iam_service_account" "alert_invoker" {
  name        = "${var.name_prefix}-sa-alert-invoker"
  description = "Used by Yandex Monium notification channel to invoke alert-router-to-cns"
}

resource "yandex_function_iam_binding" "alert_invoker_invoker" {
  function_id = yandex_function.alert_router_to_cns.id
  role        = "functions.functionInvoker"
  members = [
    "serviceAccount:${yandex_iam_service_account.alert_invoker.id}",
  ]
}

resource "yandex_resourcemanager_folder_iam_member" "alert_invoker_viewer" {
  folder_id = var.folder_id
  role      = "functions.viewer"
  member    = "serviceAccount:${yandex_iam_service_account.alert_invoker.id}"
}

# SA #4: Cloud Function execution SA -> publishes to CNS and reads specific Lockbox secret
# IMPORTANT: notifications.publisher MUST be assigned at folder or cloud level (no topic-level IAM).
resource "yandex_iam_service_account" "cns_publisher" {
  name        = "${var.name_prefix}-sa-cns-publisher"
  description = "Cloud Function runtime SA with folder-level notifications.publisher and secret-scoped Lockbox read"
}

resource "yandex_resourcemanager_folder_iam_member" "cns_publisher_role" {
  folder_id = var.folder_id
  role      = "notifications.publisher"
  member    = "serviceAccount:${yandex_iam_service_account.cns_publisher.id}"
}

resource "yandex_lockbox_secret_iam_member" "cns_publisher_lockbox" {
  secret_id = yandex_lockbox_secret.cns_credentials.id
  role      = "lockbox.payloadViewer"
  member    = "serviceAccount:${yandex_iam_service_account.cns_publisher.id}"
}

resource "yandex_iam_service_account_static_access_key" "cns_publisher_key" {
  service_account_id = yandex_iam_service_account.cns_publisher.id
  description        = "AWS-compatible static key for boto3 SNS Publish to Cloud Notification Service"
}

# SA #5: CNS -> YMQ delivery SA (passed as SQSServiceAccountId on CNS topic creation)
# Also used as async_invocation.service_account_id on alert_router_to_cns, which requires
# functions.functionInvoker at function creation time (folder-level avoids a circular dependency).
resource "yandex_iam_service_account" "cns_to_ymq" {
  name        = "${var.name_prefix}-sa-cns-to-ymq"
  description = "Passed as SQSServiceAccountId to CNS topic to deliver messages into YMQ"
}

resource "yandex_resourcemanager_folder_iam_member" "cns_to_ymq_writer" {
  folder_id = var.folder_id
  role      = "ymq.writer"
  member    = "serviceAccount:${yandex_iam_service_account.cns_to_ymq.id}"
}

resource "yandex_resourcemanager_folder_iam_member" "cns_to_ymq_invoker" {
  folder_id = var.folder_id
  role      = "functions.functionInvoker"
  member    = "serviceAccount:${yandex_iam_service_account.cns_to_ymq.id}"
}

# SA #6: YMQ provisioner & test consumer SA (kept separate from runtime cns_to_ymq)
resource "yandex_iam_service_account" "ymq_provisioner" {
  name        = "${var.name_prefix}-sa-ymq-admin"
  description = "Provisions YMQ queues via Terraform and manages CNS topic with SQSServiceAccountId"
}

resource "yandex_resourcemanager_folder_iam_member" "ymq_provisioner_admin" {
  folder_id = var.folder_id
  role      = "ymq.admin"
  member    = "serviceAccount:${yandex_iam_service_account.ymq_provisioner.id}"
}

resource "yandex_resourcemanager_folder_iam_member" "ymq_provisioner_cns_admin" {
  folder_id = var.folder_id
  role      = "notifications.admin"
  member    = "serviceAccount:${yandex_iam_service_account.ymq_provisioner.id}"
}

resource "yandex_iam_service_account_iam_member" "ymq_provisioner_sa_user" {
  service_account_id = yandex_iam_service_account.cns_to_ymq.id
  role               = "iam.serviceAccounts.user"
  member             = "serviceAccount:${yandex_iam_service_account.ymq_provisioner.id}"
}

resource "yandex_iam_service_account_static_access_key" "ymq_provisioner_key" {
  service_account_id = yandex_iam_service_account.ymq_provisioner.id
  description        = "Static access key for Terraform YMQ provider operations and experiment scripts"
}

# -----------------------------------------------------------------------------
# 3. Yandex Lockbox Secret (CNS Credentials for Cloud Function)
# -----------------------------------------------------------------------------

resource "yandex_lockbox_secret" "cns_credentials" {
  name                = "${var.name_prefix}-cns-credentials"
  description         = "Static access key pair for publishing SRE alerts to Yandex Cloud Notification Service"
  deletion_protection = false
  labels              = local.common_labels
}

resource "yandex_lockbox_secret_version" "cns_credentials_v1" {
  secret_id   = yandex_lockbox_secret.cns_credentials.id
  description = "Initial CNS static access key pair"

  entries {
    key        = "CNS_ACCESS_KEY_ID"
    text_value = yandex_iam_service_account_static_access_key.cns_publisher_key.access_key
  }

  entries {
    key        = "CNS_SECRET_ACCESS_KEY"
    text_value = yandex_iam_service_account_static_access_key.cns_publisher_key.secret_key
  }
}

# -----------------------------------------------------------------------------
# 4. Yandex Message Queue (Primary Queue + Dead Letter Queue)
# -----------------------------------------------------------------------------

resource "yandex_message_queue" "sre_alerts_dlq" {
  name                       = "${var.name_prefix}-sre-alerts-dlq"
  visibility_timeout_seconds = 30
  message_retention_seconds  = 1209600
  access_key                 = yandex_iam_service_account_static_access_key.ymq_provisioner_key.access_key
  secret_key                 = yandex_iam_service_account_static_access_key.ymq_provisioner_key.secret_key

  depends_on = [
    yandex_resourcemanager_folder_iam_member.ymq_provisioner_admin
  ]
}

resource "yandex_message_queue" "sre_alerts_queue" {
  name                       = "${var.name_prefix}-sre-alerts-queue"
  visibility_timeout_seconds = 30
  message_retention_seconds  = 345600
  receive_wait_time_seconds  = 10
  access_key                 = yandex_iam_service_account_static_access_key.ymq_provisioner_key.access_key
  secret_key                 = yandex_iam_service_account_static_access_key.ymq_provisioner_key.secret_key

  redrive_policy = jsonencode({
    deadLetterTargetArn = yandex_message_queue.sre_alerts_dlq.arn
    maxReceiveCount     = 3
  })

  depends_on = [
    yandex_resourcemanager_folder_iam_member.ymq_provisioner_admin
  ]
}

# -----------------------------------------------------------------------------
# 5. Yandex Cloud Function: alert-router-to-cns (Async Invocation + Lockbox)
# -----------------------------------------------------------------------------

resource "yandex_function" "alert_router_to_cns" {
  name               = "${var.name_prefix}-alert-router-to-cns"
  description        = "Receives Yandex Monium alert webhooks, enriches with deep-link using FOLDER_ID env, and publishes to CNS"
  runtime            = "python312"
  entrypoint         = "index.handler"
  memory             = 128
  execution_timeout  = "15"
  service_account_id = yandex_iam_service_account.cns_publisher.id
  user_hash          = filebase64sha256(var.function_zip_path)
  labels             = local.common_labels

  content {
    zip_filename = var.function_zip_path
  }

  environment = {
    FOLDER_ID        = var.folder_id
    CNS_TOPIC_ARN    = var.cns_topic_arn
    CNS_ENDPOINT_URL = "https://notifications.yandexcloud.net/"
    CNS_REGION       = "ru-central1"
    MONIUM_BASE_URL  = "https://monium.yandex.cloud"
    LOG_LEVEL        = var.alert_router_log_level
  }

  secrets {
    id                   = yandex_lockbox_secret.cns_credentials.id
    version_id           = yandex_lockbox_secret_version.cns_credentials_v1.id
    key                  = "CNS_ACCESS_KEY_ID"
    environment_variable = "CNS_ACCESS_KEY_ID"
  }

  secrets {
    id                   = yandex_lockbox_secret.cns_credentials.id
    version_id           = yandex_lockbox_secret_version.cns_credentials_v1.id
    key                  = "CNS_SECRET_ACCESS_KEY"
    environment_variable = "CNS_SECRET_ACCESS_KEY"
  }

  async_invocation {
    retries_count      = 2
    service_account_id = yandex_iam_service_account.cns_to_ymq.id

    ymq_failure_target {
      arn                = yandex_message_queue.sre_alerts_dlq.arn
      service_account_id = yandex_iam_service_account.cns_to_ymq.id
    }
  }

  depends_on = [
    yandex_resourcemanager_folder_iam_member.cns_publisher_role,
    yandex_lockbox_secret_iam_member.cns_publisher_lockbox,
    yandex_resourcemanager_folder_iam_member.cns_to_ymq_writer,
    yandex_resourcemanager_folder_iam_member.cns_to_ymq_invoker,
    yandex_lockbox_secret_version.cns_credentials_v1,
  ]
}

# -----------------------------------------------------------------------------
# 6. Compute Cloud VM (Docker Compose: order-api, payment-worker, Prometheus, OTel)
# -----------------------------------------------------------------------------

data "yandex_compute_image" "ubuntu" {
  family    = var.vm_image_family
  folder_id = "standard-images"
}

resource "yandex_compute_instance" "observability_vm" {
  name        = "${var.name_prefix}-vm"
  hostname    = "${var.name_prefix}-vm"
  platform_id = "standard-v3"
  zone        = var.zone
  description = "Compact VM hosting microservices, legacy Prometheus, and OpenTelemetry Collector gateway"
  labels      = local.common_labels

  resources {
    cores         = 2
    memory        = 4
    core_fraction = 100
  }

  boot_disk {
    initialize_params {
      image_id = data.yandex_compute_image.ubuntu.id
      size     = var.vm_disk_size
      type     = var.vm_disk_type
    }
  }

  network_interface {
    subnet_id          = yandex_vpc_subnet.observability_subnet.id
    nat                = true
    security_group_ids = [yandex_vpc_security_group.observability_sg.id]
  }

  scheduling_policy {
    preemptible = var.vm_preemptible
  }

  metadata = {
    user-data = templatefile("${path.module}/cloud-init.yaml", {
      ssh_user       = var.ssh_user
      ssh_public_key = var.ssh_public_key
    })
  }
}
