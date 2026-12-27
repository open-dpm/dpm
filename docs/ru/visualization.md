# Граф соответствия

[English version](../visualization.md)

`dpm graph` показывает, как продукты данных связаны с общей моделью: какой продукт **соответствует** какой сущности и какие поля при этом переименованы. Команда читает те же манифесты из Git, поэтому граф не нужно вести отдельно.

> **Что показано.** DPM хранит одну связь между файлами: продукт указывает `metadata.conforms_to: [{entity: name@major}]`. Связей между самими сущностями (ER, внешние ключи) в DPM нет, поэтому на графе их тоже нет. С одной стороны сущности, с другой — продукты.

## Запуск

```bash
# Mermaid (default) — paste into any Markdown that renders Mermaid (GitLab, GitHub)
dpm graph --contracts examples --models examples/canonical

# JSON — a machine-readable model for a custom viewer
dpm graph --contracts examples --models examples/canonical --format json

# Write to a file
dpm graph --contracts examples --models examples/canonical --output graph.mmd
```

- `--contracts` — папка с контрактами любой вложенности (по умолчанию из `dpm.yaml`). Папка `examples/` сама не подставляется. Канонические сущности, найденные здесь, продуктами **не** считаются.
- `--models` — реестр сущностей; ищется по имени и мажорной версии, структура папок любая. Необязателен: без него сущности берутся из ссылок продуктов и показаны как *unresolved*. С ним у сущностей видны статус и число обязательных атрибутов, а также сущности, которым пока никто не соответствует.
- `--format` — `mermaid` (по умолчанию) или `json`.
- `--ref` — один коммит Git; манифесты и файлы читаются из него независимо от рабочей копии. JSON содержит выбранный снимок.

## Что означают узлы

- **Сущность** (синяя) — найдена в реестре; подписаны `name@major`, статус и число обязательных атрибутов.
- **Устаревшая сущность** (красная) — `status: deprecated`; продуктам пора перейти до окончания поддержки.
- **Ненайденная сущность** (серая, пунктир) — указана в `conforms_to`, но в реестре её нет: опечатка или ещё не описана.
- **Продукт** (зелёный) — подписан `namespace/name`. Продукт без связи не соответствует ни одной сущности и находится вне общей модели.

На связи написано переименование (`атрибут модели→поле`) или `conforms_to`, если имена совпадают.

## Пример

Примеры описывают небольшой интернет-магазин с доменами `customers`, `loyalty`, `orders`, `catalog`, `payments`, `partners` и `marketing`. Несколько из них публикуют *одну и ту же* сущность. Команда `dpm graph --contracts examples --models examples/canonical` выдаёт:

```mermaid
graph LR
  e_0["address@1<br/>canonical · active<br/>6 mandatory"]
  e_1["customer@1<br/>canonical · deprecated<br/>4 mandatory"]
  e_2["customer@2<br/>canonical · active<br/>5 mandatory"]
  e_3["order@1<br/>canonical · active<br/>5 mandatory"]
  e_4["payment@1<br/>canonical · active<br/>6 mandatory"]
  e_5["product@1<br/>canonical · active<br/>5 mandatory"]
  p_0["catalog/products"]
  p_1["customers/customer_profiles"]
  p_2["customers/legacy_customers"]
  p_3["loyalty/members"]
  p_4["marketing/campaigns"]
  p_5["orders/orders"]
  p_6["orders/pos_orders"]
  p_7["partners/marketplace_listings"]
  p_8["partners/marketplace_orders"]
  p_9["payments/payments"]
  p_10["payments/wallet_payments"]
  p_0 -->|"conforms_to"| e_5
  p_1 -->|"conforms_to"| e_2
  p_2 -->|"conforms_to"| e_1
  p_3 -->|"conforms_to"| e_2
  p_5 -->|"created_at→placed_at"| e_3
  p_6 -->|"conforms_to"| e_3
  p_7 -->|"conforms_to"| e_5
  p_8 -->|"created_at→ordered_at"| e_3
  p_9 -->|"conforms_to"| e_4
  p_10 -->|"conforms_to"| e_4
  classDef entity fill:#dbeafe,stroke:#1e40af,color:#1e3a8a;
  classDef entityDeprecated fill:#fee2e2,stroke:#991b1b,color:#7f1d1d;
  classDef entityUnresolved fill:#f3f4f6,stroke:#6b7280,color:#374151,stroke-dasharray:4;
  classDef product fill:#dcfce7,stroke:#166534,color:#14532d;
  class e_0 entity;
  class e_1 entityDeprecated;
  class e_2 entity;
  class e_3 entity;
  class e_4 entity;
  class e_5 entity;
  class p_0 product;
  class p_1 product;
  class p_2 product;
  class p_3 product;
  class p_4 product;
  class p_5 product;
  class p_6 product;
  class p_7 product;
  class p_8 product;
  class p_9 product;
  class p_10 product;
```

Здесь видна польза общей модели: **сущности `order@1` соответствуют три продукта** — `orders/orders` (сайт), `orders/pos_orders` (магазин) и `partners/marketplace_orders` (маркетплейс). Три команды, три имени поля (`placed_at`, `created_at`, `ordered_at`) и одна сущность, требования которой проверяются у всех. У `customer@2`, `payment@1` и `product@1` по два издателя. При этом `customers/legacy_customers` ещё соответствует **устаревшей** `customer@1` (предупреждение, а не ошибка), у `address@1` **пока нет продуктов**, а `marketing/campaigns` находится **вне общей модели**.

## Формат JSON

```json
{
  "entities": [
    {"name": "...", "major": "1", "status": "active", "resolved": true,
     "mandatory": ["..."], "optional": ["..."]}
  ],
  "products": [
    {"name": "namespace/name", "namespace": "...", "manifest": "path/to/manifest.yaml",
     "owner": {"team": "...", "email": "..."}}
  ],
  "edges": [
    {"product": "path/to/manifest.yaml", "entity": "name@major", "rename": {"canonical": "physical"}}
  ]
}
```

Порядок узлов и связей постоянный, поэтому результат удобно сравнивать, хранить в Git и передавать другим инструментам.
