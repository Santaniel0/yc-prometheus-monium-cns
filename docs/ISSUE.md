# Новое практическое руководство: миграция с self-hosted Prometheus в Yandex Monium без простоя (OpenTelemetry-шлюз с защитой от взрыва кардинальности, метрики по логам и SRE-алерты через Cloud Notification Service)

Предлагаю самостоятельное практическое руководство для категории `new-solution` по приоритетной теме **«Миграция в Yandex Cloud»** (`guides/needs-contributing.md`) и двум актуальным сервисам 2026 года — **Yandex Monium** (`monium`) и **Yandex Cloud Notification Service** (`notifications`, где сейчас **0 практических руководств**).

## Задача пользователя

При переносе наблюдаемости с self-hosted Prometheus/Alertmanager (или после завершения работы классического Yandex Monitoring) команды сталкиваются с тремя реальными проблемами:
1. «Взрыв кардинальности» меток (`> 29` меток, UUID в путях, `NaN`/`±Inf`) и утечка ПДн в трейсы/логи ломают запись метрик и раздувают расходы.
2. Встроенный Alertmanager в Managed Prometheus поддерживает ограниченный набор каналов, а «тихая смерть» коллектора телеметрии остаётся незамеченной без Dead Man's Switch.
3. Нужна надёжная fan-out доставка SRE-инцидентов в автоматизацию (очередь YMQ с DLQ и опционально SMS) без потери алертов при недоступности обработчика.

В руководстве пользователь выполнит двухфазную миграцию без простоя (dual-write), развернёт защищённый OpenTelemetry-шлюз, настроит корреляцию логов и трейсов + метрики по логам (`uniqueNewfound`), композитные и No-Data алерты в Monium и гарантированную маршрутизацию через Cloud Functions → Cloud Notification Service → YMQ (+ DLQ).

## Стек сервисов

- **Yandex Monium** (Managed Prometheus workspace, OTLP Metrics/Logs/Traces, Logs-to-Metrics `uniqueNewfound`, композитный алерт, Dead Man's Switch No-Data, канал уведомлений Cloud Function, дашборд).
- **Yandex Cloud Notification Service (CNS)** (SNS-совместимый топик с `SQSServiceAccountId`, логирование доставки в Cloud Logging, fan-out в YMQ и опционально SMS Sandbox).
- **Yandex Cloud Functions** (асинхронная функция-маршрутизатор `alert-router-to-cns` с чтением ключей из Lockbox).
- **Yandex Message Queue (YMQ)** (основная очередь `sre-alerts-queue` + `sre-alerts-dlq` с `RedrivePolicy`).
- **Yandex Compute Cloud + VPC + IAM + Lockbox** (1 компактная ВМ с Docker Compose: два микросервиса `order-api`/`payment-worker`, legacy Prometheus и OpenTelemetry Collector; раздельные сервисные аккаунты с минимальными ролями).
- **Terraform + скрипты AWS CLI / REST API** (полное развертывание и чистый teardown).

## План руководства и проверяемые эксперименты

1. Развертывание инфраструктуры (Terraform + настройка топика CNS с `SQSServiceAccountId` и подписки на YMQ).
2. Запуск исходного стенда (2 FastAPI-сервиса с OpenTelemetry SDK + legacy Prometheus) и включение **dual-write** из OpenTelemetry Collector в Managed Prometheus Remote Write (`monitoring.editor`) и OTLP gRPC Monium (`monium.telemetry.writer`).
3. Перенос `recording_rules.yml`, `alerting_rules.yml` и `alertmanager.yml` через REST API Managed Prometheus (Base64 PUT), настройка Logs-to-Metrics (`uniqueNewfound`), композитного алерта, Dead Man's Switch (No Data) и маршрутизации через Cloud Function → CNS → YMQ (+ DLQ).
4. **Опыт 1 (положительный — Zero-Downtime Cutover + RCA + Fan-Out):** сверка PromQL между legacy Prometheus и Monium → инжекция деградации `payment-worker` с новой ошибкой → срабатывание `uniqueNewfound` и композитного алерта → доставка карточки инцидента через CNS в YMQ + переход лог ↔ трейс по `trace_id` → безопасное отключение legacy Prometheus.
5. **Опыт 2 (отрицательный — Cardinality Bomb + `NaN` + PII Leak):** отправка трафика с UUID в путях, `> 30` меток, `NaN` и сырым `Authorization` на наивный конфиг → переключение на защищённый OTel-конфиг (нормализация `/orders/{id}`, ограничение меток, фильтрация `NaN`, маскирование `[REDACTED]`, 0 ошибок записи).
6. **Опыт 3 (отрицательный — тихая смерть конвейера и отказ потребителя YMQ):** кратковременный обрыв к Monium (буферизация `sending_queue` без потерь), длительный обрыв (срабатывание Dead Man's Switch No Data → CNS → YMQ) и проверка попадания необработанных сообщений в `sre-alerts-dlq`.
7. Подводные камни реальной настройки (`SQSServiceAccountId` для CNS→YMQ, область роли `notifications.publisher` на каталог, раздельные контракты авторизации OTLP и Remote Write, пустой `folderId` в пейлоаде функции от Monium) и полная очистка стенда.

## Отличие от существующей документации

В разделе `ru/notifications/` сейчас **0 практических руководств**, а в `ru/monium/` только 5 узких сценариев (`alerts-monitoring`, `autoscale-monitoring`, `1c`, `mpg-performance`, `litellm-proxy`) — сквозного руководства по миграции с self-hosted Prometheus с защитой кардинальности, `uniqueNewfound`, Dead Man's Switch и доставкой через CNS в YMQ нет. Весь стенд и все 3 эксперимента будут проверены живым прогоном в Yandex Cloud перед подачей финального PR.

## Данные для контент-программы

- I hereby agree to the terms of the CLA available at: https://yandex.ru/legal/cla/?lang=ru
- Платёжный аккаунт: `dn2nu2gbkvke1unpften`
- Облако: `b1gv5ve6l4h3bc6ut8nv`

Подтвердите, пожалуйста, актуальность темы, отсутствие пересечения с готовящимися материалами и возможность рассматривать руководство в категории `new-solution`.
