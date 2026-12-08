# TOC-патчи для PR в `yandex-cloud/docs` (база `2a674ee8`)

Все изменения выполняются строго внутри `ru/` (файлы `en/`, `presets.yaml`, `redirects.yaml`, `api-ref/`, `cli-ref/`, `tf-ref.md` не затрагиваются).

## 1. `ru/tutorials/toc.yaml`

Добавить в раздел **Базовая инфраструктура → Инструменты** сразу после `infrastructure-management/slo-blackbox-exporter.md` (строка 597, отступ 10 пробелов):

```yaml
          - name: >-
              Миграция с {{ prometheus-name }} в {{ monium-name }}
              с маршрутизацией алертов через {{ cns-name }}
            href: infrastructure-management/prometheus-to-monium-cns-migration.md
```

## 2. `ru/tutorials/infrastructure/index.md`

Добавить в раздел `## Инструменты {#tools}` (после `* [{#T}](gpu-cluster-deepseek.md)`):

```markdown
* [{#T}](../infrastructure-management/prometheus-to-monium-cns-migration.md)
```

## 3. `ru/monium/toc.yaml`

Добавить в раздел **Метрики → Практические руководства** сразу после `tutorials/collect-metrics-1c-cluster.md` (строка 115, отступ 10 пробелов):

```yaml
          - name: >-
              Миграция с {{ prometheus-name }} в {{ monium-name }}
              и маршрутизация алертов через {{ cns-name }}
            href: tutorials/prometheus-to-monium-cns-migration.md
```

## 4. `ru/monium/tutorials/index.md`

Добавить ссылку на практическое руководство в конец списка в стандартном YFM-формате `{#T}`:

```markdown
* [{#T}](prometheus-to-monium-cns-migration.md)
```

## 5. `ru/notifications/toc.yaml`

Добавить новый раздел **Практические руководства** после `Пошаговые инструкции` и перед `Концепции` (после строки 78, отступ 2 пробела — первое практическое руководство в разделе `notifications`):

```yaml
  - name: Практические руководства
    items:
      - name: >-
          Маршрутизация алертов из {{ monium-name }} через {{ cns-name }}
          в {{ message-queue-name }}
        href: tutorials/prometheus-to-monium-cns-migration.md
```
