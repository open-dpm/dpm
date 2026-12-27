# Установка DPM в закрытом контуре

Для платформенной команды. Нужны GitLab, раннер с Docker или Kubernetes и реестр образов. На сервер GitLab ничего не устанавливается, права root на нём не нужны. Доступ в интернет не нужен.

## Что в комплекте

| Файл | Назначение |
| --- | --- |
| `dpm-ВЕРСИЯ-image-amd64.tar.gz`, `…-arm64.tar.gz` | Образ для раннеров; нужен один, под процессор ваших раннеров |
| `dpm.yml` | Готовый конвейер GitLab |
| `dpm-ВЕРСИЯ-source.tar.gz` | Исходный код этой версии, документация и примеры |
| `LICENSE`, `NOTICE` | Условия использования |
| `VERSION`, `SHA256SUMS` | Версия, коммит и контрольные суммы |

## 1. Загрузить образ

Замените `ВЕРСИЯ` на значение из файла `VERSION`, а адрес реестра на свой.

```bash
sha256sum -c SHA256SUMS
docker load -i dpm-ВЕРСИЯ-image-amd64.tar.gz
docker run --rm --network none dpm:ВЕРСИЯ-amd64 dpm --help
docker tag dpm:ВЕРСИЯ-amd64 registry.example.com/platform/dpm:ВЕРСИЯ
docker push registry.example.com/platform/dpm:ВЕРСИЯ
```

Раннер должен уметь скачивать образ из этого реестра. Процесс в образе работает без root, с UID 10001.

## 2. Создать проект с правилами

Создайте отдельный проект, например `platform/dpm-checks`. Положите в него `dpm.yml` и укажите в `DPM_IMAGE` адрес образа. Право менять этот проект оставьте платформенной команде, право чтения дайте всем, кто запускает конвейеры в проектах с контрактами.

Отдельный проект нужен, чтобы автор контракта не мог отключить проверку в своём же merge request (MR).

## 3. Создать проект с контрактами

В пустом клоне проекта, например `data/contracts`:

```bash
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/work" registry.example.com/platform/dpm:ВЕРСИЯ dpm init
git add . && git commit -m "Add DPM layout" && git push origin main
```

Настройте проект в GitLab:

| Раздел | Значение |
| --- | --- |
| **Settings → CI/CD → General pipelines → CI/CD configuration file** | `dpm.yml@platform/dpm-checks:main` |
| **Settings → Merge requests → Merge method** | Merge commit with semi-linear history |
| **Settings → Merge requests → Merge checks** | Pipelines must succeed; пропущенный конвейер не считать успешным |
| **Settings → Repository → Protected branches** | `main`: push никому, merge по вашим правилам. `dpm-published`: push только Maintainers |
| **Settings → Repository → Protected tags** | `dpm/*`: создание только Maintainers |
| **Settings → Access tokens** | Токен проекта: роль Maintainer, право `write_repository` |
| **Settings → CI/CD → Variables** | `DPM_PUBLISH_TOKEN` с этим токеном, с флагами Masked и Protected |

Semi-linear history важна: если `main` ушёл вперёд, GitLab потребует обновить ветку, и проверка пройдёт заново. Следите за сроком действия токена: после него публикация остановится.

## 4. Начать историю выпусков

Откройте **Build → Pipelines → New pipeline** для `main` и вручную запустите задачу `dpm:init`. Это делается один раз. До этого задача `dpm:publish` падает с сообщением `publication history is not initialized`; после `dpm:init` перезапустите её.

## 5. Проверить установку

1. На новой ветке создайте контракт: `dpm init demo/orders --team demo --email demo@example.com`. Откройте MR. Задача `dpm:release-check` должна пройти.
2. Слейте MR. Задача `dpm:publish` создаст тег `dpm/releases/…/1.0.0`.
3. На новой ветке переименуйте поле в `schema.avsc` и откройте MR. Задача должна упасть, а в `dpm-report.json` должно быть `"minimum_bump": "major"`.

Если третий MR прошёл, проверка не работает: сверьте путь к файлу конвейера.

## Частые ошибки

| Сообщение | Что сделать |
| --- | --- |
| `SSL certificate problem` | Указать корневой сертификат в `tls-ca-file` раннера; `dpm.yml` передаст его Git |
| `Add the protected CI/CD variable DPM_PUBLISH_TOKEN` | Добавить переменную и проверить, что ветка `main` защищена |
| `publication history is not initialized` | Запустить `dpm:init` |
| `release inventory disagrees with checkpoint` | Кто-то создал или удалил тег выпуска вручную. Не публикуйте дальше, пока не найдёте причину |
| `conflict` при слиянии | Обновить ветку от `main` |

## Обновление

Загрузите новый образ и поменяйте `DPM_IMAGE` в `platform/dpm-checks`. История выпусков остаётся в проекте с контрактами. Сначала проверьте новую версию на копии проекта.

## Границы этого варианта

Проверку исполняет обычный GitLab. Пользователь с ролью Maintainer может изменить настройки или обойти правила. Если это недопустимо, нужна [проверка на самом сервере GitLab](../ci-gitlab.md#protected-gate-on-the-server).
