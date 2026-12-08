# Результаты облачного прохождения (Проект #4 — Issue #1279)

Дата прогона: **8 декабря 2026 года** (изолированный тестовый каталог `lab-proj4-monium`, зона `ru-central1-a`, после завершения прогона выполнена полная очистка CNS, `terraform destroy` и удаление временного каталога).

## Сводка проверенных экспериментов

| Контур | Результат | Фактические замеры |
| --- | --- | --- |
| Terraform-стек (VPC, SG, 6 SA + IAM, Lockbox, YMQ + DLQ, Cloud Function `python312`, ВМ `standard-v3` 2 vCPU / 4 ГБ / `network-hdd` 20 ГБ) | **PASS** | Чистое развертывание и чистое удаление (`terraform destroy`) |
| Cloud Function `prom2monium-alert-router-to-cns` → Lockbox → Yandex CNS (`SQSServiceAccountId`) → YMQ → DLQ | **PASS** | `HTTP 200`, `MessageId: VxZkr5S7b4Y1`, deep-link собран через `FOLDER_ID` при пустом `folderId` в пейлоаде; 3 неподтвержденных чтения в `prom2monium-sre-alerts-queue` → автоматический перенос в `prom2monium-sre-alerts-dlq` (`dlq_received_count = 1`) |
| Legacy Prometheus + FastAPI (`order-api`, `payment-worker`) + OTel Collector `0.114.0` (`hardened`) → Yandex Monium OTLP gRPC (`ingest.monium.yandex.cloud:443`, `zstd`) | **PASS** | Таргеты `order-api` и `payment-worker` в статусе `up`; после 60-секундной инициализации хранилища метрик Monium принято **118 metric points**, **85 spans (0 ошибок)** и **6 log records (0 ошибок)**, включая трафик после `/fault/cardinality-bomb` (35 меток + `NaN`) и `/fault/pii-leak` |
| Кратковременный обрыв связи (`iptables DROP` к `ingest.monium.yandex.cloud:443` на 15 с) | **PASS** | После снятия правила экспорт восстановился автоматически с `0` потерянных спанов и логов |

## Границы облачной проверки

* **Подтверждено в живом облаке Yandex Cloud:** полный цикл `terraform apply`/`destroy`, секреты Lockbox в Cloud Function, публикация через CNS с `SQSServiceAccountId`, прямая доставка JSON в YMQ и redrive в DLQ (`maxReceiveCount = 3`), запуск Docker Compose на ВМ `standard-v3`, OTLP gRPC-экспорт (`zstd`) из `otel-collector-hardened.yaml` в Monium под `/fault/cardinality-bomb` и `/fault/pii-leak`, буферизация OTLP при 15-секундном `iptables DROP`.
* **Проверено локальными автотестами (`pytest` + `moto` + `hcl2`):** REST API-контракт загрузки/очистки правил Managed Prometheus и `alertmanager.yml` (`scripts/upload_prom_rules.py`), очистка UTF-8 BOM в `functions/alert_router/index.py`, парсинг прямого JSON CNS и опциональной SNS-обертки в `scripts/run_experiments.py`, OTTL-выражения кардинальности/фильтрации/PII и ресурсные IAM-привязки Terraform.
* **Конфигурируется вручную в веб-интерфейсе Monium:** создание воркспейса Managed Prometheus, метрики по логам `uniqueNewfound`, пороговых/композитного алертов, Dead Man's Switch и опционального дашборда (по актуальной документации `yandex-cloud/docs@2a674ee8`).

## Реальные подводные камни, выявленные и исправленные на живом стенде

1. **Устаревший ресурс дашборда Monitoring v3 (`CreateDashboardMetadata`):** в новом каталоге API отклоняет создание дашборда v3 через Terraform с пустыми метаданными операции. Ресурс удален из `infra/main.tf` в пользу нативного дашборда в интерфейсе Monium.
2. **Роль `iam.serviceAccounts.user` для `SQSServiceAccountId` в CNS:** при создании топика CNS с `SQSServiceAccountId` одной роли `notifications.admin` недостаточно (`AuthorizationError`) — сервисному аккаунту инициатора требуется также `iam.serviceAccounts.user` (в `infra/main.tf` назначена ресурсно на `prom2monium-sa-cns-to-ymq`).
3. **Роль `functions.functionInvoker` для `async_invocation`:** сервисному аккаунту в блоке `async_invocation` функции `yandex_function` нужна роль `functions.functionInvoker` поверх `ymq.writer` (добавлено в `infra/main.tf`).
4. **Формат доставки CNS → YMQ:** Yandex Cloud Notification Service доставляет опубликованный JSON-пейлоад напрямую в тело сообщения YMQ без внешней AWS SNS-обертки (`TopicArn`/`Message`).
5. **Синтаксис OTel Collector `0.114.0`:** экспортер `prometheusremotewrite` настраивает очередь строго через параметр `remote_write_queue`, а OTTL-фильтр `filter/drop_invalid_metrics` требует явный десятичный литерал с точкой (`1000000000000.0`) вместо научной экспоненциальной нотации.
6. **Холодный старт метрик в новом каталоге Monium:** в только что созданном каталоге первые ~60 с на OTLP-метрики возвращается `NotFound: Metrics storage is not initialized yet, please wait` (трейсы и логи принимаются сразу), после чего метрики начинают записываться без ошибок.

## Подтверждение очистки

* Топик и подписка CNS удалены через `scripts/cleanup_cns.py`.
* Все ресурсы Terraform удалены через `terraform destroy -auto-approve`.
* Проверено отсутствие ВМ, сетей VPC и Cloud Functions в тестовом каталоге; временный каталог `lab-proj4-monium` удален (`--delete-after 0s`).
* Файлы `*.tfstate` и `.env` с ключами хранились локально вне рабочего дерева проекта и не включены в репозиторий.
