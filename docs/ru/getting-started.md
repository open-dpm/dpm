# Начало работы

[English version](../getting-started.md)

## Установка

Нужны Git и Python 3.11 или новее. Скачайте выпуск и установите его в виртуальное окружение. Не удаляйте папку: она понадобится для примеров ниже.

```bash
git clone --branch v0.4.0 https://github.com/open-dpm/dpm.git
cd dpm
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

## Проверить примеры

```bash
dpm check --contracts examples --models examples/canonical
```

За один проход проверяются структура, владелец, SLA и соответствие общим моделям. Чтобы проверить один контракт, укажите его папку: `dpm check examples/orders/orders --models examples/canonical`.

## Создать свой репозиторий

Выполните команды в клоне своего репозитория с контрактами. В нём должны быть remote `origin` и ветка `main`.

```bash
dpm init
git add . && git commit -m "Add DPM layout" && git push origin main
dpm publish --init --push
```

`dpm init` создаёт три файла:

| Файл | Назначение |
| --- | --- |
| `dpm.yaml` | Где лежат контракты, модели и список потребителей |
| `dpm-policy.yaml` | Требования компании; сначала пустой |
| `consumers.yml` | Критичные потребители и точная версия, которую читает каждый; может оставаться пустым |

`dpm publish --init --push` начинает историю выпусков: создаёт на сервере ветку `dpm-published`. Сделайте это до добавления контрактов. Контракт, который к этому моменту уже был в `main`, выпустится только при следующем изменении версии.

## Создать контракт

```bash
git switch -c stock
dpm init warehouse/stock --team warehouse --email stock@example.com
dpm check
```

Файлы появятся в `contracts/warehouse/stock/v1/`:

| Файл | Содержимое |
| --- | --- |
| `manifest.yaml` | Версия, владелец, ссылки на остальные файлы |
| `schema.avsc` | Поля в [поддерживаемом профиле Avro](avro.md) |
| `semantics.yml` | Единицы, ось времени, гранулярность |
| `sla.yml` | Свежесть, доступность, срок хранения |
| `physical_layout.yml` | Топики и таблицы; необязателен |
| `runbook.md` | Что делать, если данные опоздали или неверны; обязателен для продуктов с тегом `critical` или `tier-1`, без оставшихся `TODO` |

Замените примеры полей и описаний своими. Если необязательный файл не нужен, уберите ссылку на него из манифеста. Если в поле есть персональные данные, отметьте его в схеме `"pii": true` и укажите `metadata.pii: true`.

Если контракты помогает править AI-агент, выполните `dpm init --agent-skill`. О том, как дать агентам инструкции по работе с данными, рассказано в руководстве [«Скилы и контекст для AI-агентов»](skills.md).

## Выпустить версию

```bash
git add . && git commit -m "Add stock contract"
dpm release-check           # сравнивает HEAD с origin/main
```

Откройте MR. После слияния, на обновлённой ветке `main`:

```bash
dpm publish                 # показывает, что будет выпущено
dpm publish --push          # записывает stock 1.0.0 как тег
```

Теперь критичные потребители могут указать точную версию в `consumers.yml`. Регистрация необязательна: без неё версии выпускаются с предупреждением. С этого момента `release-check` называет потребителей, которых затронет изменение, и нужную версию. Несовместимое изменение кладут в отдельную папку `v2/`, а `v1/` остаётся доступной. Подробнее в [правилах выпуска](release-policy.md).

Пусть CI запускает `release-check` для MR и `publish --push` для `main`. Право менять ветку `dpm-published` и теги `dpm/releases/*` оставьте только этой задаче. Всё это делает [готовая конфигурация для GitLab](ci-gitlab.md#задачи-в-docker).

## Связать с общей моделью

Если несколько продуктов публикуют одну сущность, опишите её один раз:

```bash
dpm init --model order --team architecture --email edm@example.com
```

Укажите `metadata.conforms_to` в каждом продукте, и `dpm check` сравнит их с моделью. Подробнее в руководстве [«Общая модель»](canonical-model.md).
