# Миграция с self-hosted Prometheus в Yandex Monium без простоя + SRE-алерты через Cloud Notification Service

Связанный Issue в `yandex-cloud/docs`: [#1279](https://github.com/yandex-cloud/docs/issues/1279).

## О проекте

Репозиторий содержит воспроизводимый стенд, IaC-код (Terraform), конфигурации OpenTelemetry Collector, правила Managed Prometheus, Cloud Function `alert-router-to-cns`, скрипты развертывания/проверки, автотесты, протокол живого облачного прогона и готовое YFM-руководство для двухфазной миграции с self-hosted Prometheus в **Yandex Monium** с гарантированной доставкой алертов через **Yandex Cloud Functions → Yandex Cloud Notification Service (CNS) → Yandex Message Queue (YMQ + DLQ)**.

## Структура репозитория

* `infra/` — Terraform-стек (`yandex` provider `0.228.0`): VPC, подсеть, Security Group (`admin_cidr` обязателен без дефолта `0.0.0.0/0`), ВМ `standard-v3` (`cloud-init.yaml`), 6 раздельных сервисных аккаунтов с ресурсно-ограниченными правами (в т. ч. `yandex_lockbox_secret_iam_member`, `yandex_iam_service_account_iam_member`, `yandex_function_iam_binding`), Lockbox (`yandex_lockbox_secret` + `yandex_lockbox_secret_version`), YMQ (`prom2monium-sre-alerts-queue` + `prom2monium-sre-alerts-dlq` с `RedrivePolicy`), Cloud Function (`prom2monium-alert-router-to-cns` с `async_invocation` и Lockbox `secrets`).
* `docker-compose/` — компактные FastAPI-сервисы `order-api` и `payment-worker` (запуск от непривилегированного `appuser`) с OpenTelemetry SDK и fault-injection эндпоинтами, исходный `prometheus.yml`, незащищенная (`otel-collector-naive.yaml`) и защищенная (`otel-collector-hardened.yaml`) конфигурации OpenTelemetry Collector с локальной привязкой портов `127.0.0.1:4317/4318/8888`.
* `rules/` — `recording_rules.yml`, `alerting_rules.yml` и `alertmanager.yml` для загрузки в Managed Prometheus через REST API.
* `functions/alert_router/` — Python Cloud Function (`boto3` SNS с `region_name="ru-central1"`, `endpoint_url="https://notifications.yandexcloud.net/"`, очистка UTF-8 BOM, `FOLDER_ID` из env, `idempotency_key`).
* `scripts/` — `package_function.py`, `setup_cns.py`, `cleanup_cns.py`, `upload_prom_rules.py`, `run_experiments.py` (парсинг прямого JSON CNS и опциональной SNS-обертки).
* `tests/` — локальный pytest-набор (`moto`, `hcl2`, тесты UTF-8 BOM, проверка реальных OTTL-регулярок из `otel-collector-hardened.yaml`, упаковка ZIP, контракты IAM/Lockbox).
* `docs/yandex-cloud/ru/` — исходник YFM-руководства и три обертки (`tutorials/infrastructure-management`, `monium/tutorials`, `notifications/tutorials`) + `docs/yandex-cloud/TOC-PATCHES.md`.
* `docs/VALIDATION.md` — протокол локальных проверок и сводка соответствия требованиям.
* `docs/CLOUD-RUN.md` и `artifacts/cloud/cloud-run-summary.json` — результаты выполненного живого облачного прогона (08.12.2026) и подтверждение очистки стенда.
* `.github/workflows/check.yml` и `LICENSE` — автоматический CI (`pytest`, `package_function.py`, `terraform fmt`/`validate`) и лицензия MIT.

## Быстрый старт (локальная проверка)

```bash
# 1. Сборка ZIP для Cloud Function
python scripts/package_function.py

# 2. Проверка Terraform (без создания облачных ресурсов)
terraform fmt -check -recursive infra
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate

# 3. Автотесты
pytest -q tests
```

## Порядок живого облачного прогона

1. Заполнить `infra/terraform.tfvars` по шаблону `infra/terraform.tfvars.example` (указав доверенный `admin_cidr = "<ваш-IP>/32"` и оставив `cns_topic_arn = ""`) и выполнить `terraform -chdir=infra apply`.
2. Экспортировать ключи `ymq_provisioner_access_key` / `ymq_provisioner_secret_key` и создать топик CNS с обязательным атрибутом `SQSServiceAccountId` и подпиской на YMQ Queue URL через `scripts/setup_cns.py`.
3. Записать полученный `TopicArn` в `infra/terraform.tfvars` и повторно выполнить `terraform -chdir=infra apply`.
4. Создать воркспейс Managed Prometheus и базовый канал `sre-email-channel` в Monium, развернуть `docker-compose/` на ВМ (выставив `chmod 0600 .env`), загрузить правила через `scripts/upload_prom_rules.py --action upload`, настроить `uniqueNewfound`, композитный алерт и Dead Man's Switch.
5. Провести 3 сценария проверки (`scripts/run_experiments.py`) и выполнить полный teardown (`upload_prom_rules.py --action cleanup`, удаление объектов Monium, `cleanup_cns.py` с ключами `ymq_provisioner`, `terraform -chdir=infra destroy`).
