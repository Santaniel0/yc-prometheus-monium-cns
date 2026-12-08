# Протокол локальной и облачной валидации

Связанный Issue: [yandex-cloud/docs#1279](https://github.com/yandex-cloud/docs/issues/1279)

## 1. Результаты локальных проверок (выполнено без создания облачных ресурсов)

| Проверка | Команда / инструмент | Статус | Фактический результат |
| --- | --- | --- | --- |
| Форматирование Terraform | `terraform fmt -check -recursive infra` | PASS | Выход `0`, расхождений нет |
| Инициализация без backend + валидация схемы провайдера `yandex 0.228.0` | `terraform -chdir=infra init -backend=false -plugin-dir=...` + `terraform -chdir=infra validate` | PASS | `Success! The configuration is valid.` (`0` ошибок, state не создавался) |
| Сборка детерминированного ZIP Cloud Function | `python scripts/package_function.py` | PASS | Собран `build/alert_router.zip` (`2811` байт, воспроизводимый SHA-256) |
| Модульные и интеграционные тесты (`pytest` + `moto` + `hcl2`) | `pytest -q tests` | PASS | `19 passed` (`alert_router`, очистка UTF-8 BOM, SNS→SQS fan-out, `SQSServiceAccountId`, Base64 REST API правила, реальные OTTL-регулярки кардинальности/PII из `otel-collector-hardened.yaml`, DLQ `RedrivePolicy` с `maxReceiveCount=3`, ресурсные HCL-контракты IAM/Lockbox) |
| Аудит YFM-документации против `yandex-cloud/docs@2a674ee8` | Python-аудит `ru/presets.yaml`, относительных ссылок, `#якорей`, `toc.yaml` и стиля `how-to-write.md` | PASS | `4` файла YFM + `TOC-PATCHES.md`, `170` переменных `presets.yaml` (`0` отсутствующих), `46` относительных ссылок/include и якорей (`0` битых), `3/3` YAML TOC-патча валидны, `0` `noIndex`, `0` `ё`, `0` точек в заголовках |
| Кодировка и окончания строк | Проверка всех текстовых файлов проекта | PASS | `100%` чистый UTF-8 без BOM с LF (`\n`), `0` CRLF |

## 2. Проверка выполнения ключевых архитектурных и security-требований

1. **`SQSServiceAccountId` для связки CNS → YMQ:** обязателен в `scripts/setup_cns.py` (валидируется `ValueError` при пустом значении), задокументирован в AWS CLI / Python шагах и в разделе «Инженерные заметки»; отдельный SA `prom2monium-sa-cns-to-ymq` имеет роли `ymq.writer` и `functions.functionInvoker`, а `prom2monium-sa-ymq-admin` — `ymq.admin`, `notifications.admin` и ресурсную роль `iam.serviceAccounts.user` строго на `prom2monium-sa-cns-to-ymq`.
2. **Область IAM для CNS и клиент `boto3`:** роль `notifications.publisher` для `prom2monium-sa-cns-publisher` назначена на каталог (`yandex_resourcemanager_folder_iam_member.cns_publisher_role`), доступ к Lockbox сужен до конкретного секрета (`yandex_lockbox_secret_iam_member.cns_publisher_lockbox`), а `functions.functionInvoker` для `prom2monium-sa-alert-invoker` сужен до функции (`yandex_function_iam_binding.alert_invoker_invoker`). В `functions/alert_router/index.py` зафиксированы `region_name="ru-central1"`, `endpoint_url="https://notifications.yandexcloud.net/"`, безопасное снятие UTF-8 BOM, обработка `ALARM`/`NO_DATA`/`WARN`/`OK` и детерминированный `idempotency_key`.
3. **Разделение двух контрактов авторизации Monium:** созданы два раздельных SA (`prom2monium-sa-otel-otlp` с `monium.telemetry.writer` + API-ключ со scope `yc.monium.telemetry.write` для `ingest.monium.yandex.cloud:443`; `prom2monium-sa-prom-rw` с `monitoring.editor` для `https://monitoring.api.cloud.yandex.net/prometheus/workspaces/<workspace_id>/api/v1/write`).
4. **Условие приема `alertmanager.yml` по REST API:** `rules/alertmanager.yml` сопоставляет маршруты с базовым каналом `sre-email-channel`, `scripts/upload_prom_rules.py` проверяет наличие непустого `channel_names` до отправки `PUT .../extensions/v1/alertmanager` и проверяет коды ошибок при `cleanup`.
5. **Пустой `folderId`, Dead Man's Switch и схема композитного алерта:** `prom2monium-alert-router-to-cns` получает `FOLDER_ID` через переменную окружения; метрика `otel_collector_heartbeat` формируется переименованием реальной скрейпящейся метрики `otelcol_process_uptime(_seconds_total)?` (без опоры на синтетический `up`); в YFM описаны два исходных пороговых алерта, группировка по `service = "payment-worker"` и опция **Форсировать статус композита в No Data**.
6. **Компактность и безопасность микросервисов:** `order-api/app.py` (107 строк) и `payment-worker/app.py` (94 строки) работают от непривилегированного пользователя `appuser`, порты OpenTelemetry Collector привязаны к `127.0.0.1`, а `admin_cidr` в `infra/variables.tf` обязателен без дефолта `0.0.0.0/0`.

## 3. Результаты живого облачного прогона

Живой облачный прогон выполнен **8 декабря 2026 года** в изолированном каталоге Yandex Cloud (`ru-central1-a`) с последующей полной очисткой ресурсов. Подробный протокол, фактические замеры, выявленные в реальном облаке особенности и подтверждение очистки зафиксированы в:

* [docs/CLOUD-RUN.md](CLOUD-RUN.md) — подробный отчет о живом прогоне и границах проверки;
* [artifacts/cloud/cloud-run-summary.json](../artifacts/cloud/cloud-run-summary.json) — санитизированная машиночитаемая сводка замеров.
