# Работа с ODCS

[English version](../odcs.md)

[Open Data Contract Standard](https://bitol.io/odcs/) (ODCS) — формат контрактов данных в YAML. DPM умеет записать контракт в ODCS 3.2.0 и взять файл ODCS как схему контракта. Вести одни и те же поля в двух местах не нужно.

| Где у вас основная схема | Что делать |
| --- | --- |
| `schema.avsc`, например для Kafka | Оставить её. Выгружать ODCS для каталогов и других инструментов |
| Готовый контракт ODCS | Указать его в `manifest.yaml`; DPM прочитает схему напрямую |

## Выгрузка

```bash
dpm export odcs contracts/warehouse/stock/v1 --output stock.odcs.yaml
dpm export odcs contracts/warehouse/stock/v1 --ref COMMIT   # точная версия, в стандартный вывод
```

| DPM | ODCS |
| --- | --- |
| Поля, вложенные записи, массивы, словари, перечисления | `schema[].properties` с `logicalType`, `physicalType`, `required` |
| Гранулярность, единица, масштаб, ось времени | `dataGranularityDescription` и custom properties |
| `freshness.max_age`, `availability.target`, `retention.prod.duration` | `slaProperties`: `latency`, `availability`, `retention` |
| Типовые вопросы, правила агрегации | `context` |
| Владелец | `team`, `support` |
| `conforms_to`, предшественник | custom properties |

Происхождение данных, runbook, physical layout и остальные условия SLA не выгружаются. Для decimal, который хранится в Avro как `fixed`, DPM откажет в выгрузке.

В ODCS нет полей для некоторых подробностей Avro, например полного имени записи или значения по умолчанию, отличного от `null`. Они записываются в custom properties с `vendor: dpm`. Поэтому выгруженная схема читается обратно как та же запись Avro.

## Схема из ODCS

```yaml
schema:
  file: "./contract.odcs.yaml"
  format: "odcs"
  object: "orders"   # только если в файле несколько объектов
```

DPM строит из файла строгую запись Avro и применяет обычные правила [совместимости](avro.md), смысла и [выпуска](release-policy.md). Поддерживаются версии ODCS с 3.0 по 3.2. Из файла берётся только схема: версия, смысл, SLA и владелец остаются в файлах DPM. Правила качества из ODCS не выполняются.

- Поле необязательно, если не указано `required: true`, как в стандарте. То же относится к элементам массивов и значениям словарей.
- Для суммы нужен `physicalType: decimal(18,2)`. Просто `number` без точности и без `format: f32`/`f64` отклоняется.
- `integer` без формата и без известного физического типа считается 32-битным, как принято в ODCS.
- Время хранится в UTC. `timezone: false` и типы без часового пояса отклоняются.
- `enum` работает для строк из букв, цифр и подчёркиваний.
- Изменение объявленного ограничения, например `maxLength`, требует отдельной мажорной версии: потребители могли на него рассчитывать.
- `vector`, словари с ключами других типов и поля без `logicalType` отклоняются.

DPM читает только нужные ему части и не проверяет весь файл на соответствие стандарту. Для этого используйте `datacontract lint` или официальную JSON Schema.
