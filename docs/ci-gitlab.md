# GitLab: проверка и публикация контрактов

Локальная приёмка integration-4 пройдена на новом установленном комплекте:
GitLab18.2.2CE/Runner18.2.2 ARM64, GitHTTP и web merges. Старый архивный demo kit сохранён отдельно.
GitHub/Bitbucket adapters пока не реализованы.

## Работа автора

1. Измените контракт в `contracts/orders/v1/`. DPM рекомендует PATCH/MINOR;
   автор подтверждает номер до merge. Архивные копии файлов не нужны.
2. Откройте MR. Проверяется весь контракт: схема, семантика, SLA, физические
   ресурсы, canonical references и consumer pins. Проверка запускается и при
   изменении только ресурса с произвольным разрешённым именем.
3. При merge сервер заново проверяет фактический кандидат и текущую историю.
   Старый зелёный pipeline не заменяет эту проверку.
4. Отдельная задача публикует точный merge-коммит: annotated release tags и
   запись журнала `dpm-published` одним `git push --atomic`. Это метаданные Git,
   без нового каталога с копиями контракта.

До завершения публикации новый exact pin недоступен, следующий merge закрыт.
При временном сбое повторите задачу публикации того же коммита: новый номер
не нужен. Частичный/повреждённый inventory даёт отказ и требует оператора,
а не автоматического обхода защиты. Несовместимое изменение внутри v1
запрещено; создайте отдельную v2, сохранив поддерживаемую v1.

## Подключение платформой

[`ci/gitlab/dpm-manifests.yml`](../ci/gitlab/dpm-manifests.yml) — установочный
шаблон. Платформа подставляет literal runtime ID, SHA256 публичного конфига и
два runner tag. Полученные байты сохраняются во внешнем доверенном проекте;
в клиентском проекте CI config path закрепляется за полным SHA этого commit:

```text
.gitlab-ci.yml@trusted/dpm-checks:<полный SHA проверенного commit>
```

Клиент может хранить такую же копию для наглядности. Авторский include или
копия сами по себе не обеспечивают обязательность проверки. Конфигурация
изменяется через платформу; checker не выбирается авторскими `DPM_*` variables.
Установка пакета с `@main` при запуске задачи отсутствует.

Платформа также устанавливает root-owned offline runtime и per-repository
pre-receive hook, задаёт точный project/origin/roots/bootstrap/checker binding,
защищает `main`, `dpm-published` и reserved `dpm/*` tags. Обычный Developer
не может менять эти refs напрямую или подменять CI config. Pipeline-variable
слоты закрываются (`no_one_allowed`), skipped pipeline не считается успешным.

Preview и publisher используют отдельные project-locked runners, без Docker
socket и авторского кода. Publisher runner защищён; его отдельный service token
доступен только protected main job. Оба исполнителя читают свежий bare snapshot:
без checkout, авторского Python, hooks, filters, submodules или shallow history.
Publisher заново строит полный план; MR artifacts не дают ему полномочий.

Первый bootstrap явно содержит `version: "1.0", consumers: []`, пустой release
inventory и закреплённую начальную запись журнала. Отсутствующий журнал не
трактуется как пустая история. Перенос старых архивных выпусков не автоматизирован.

## Границы доказательств

Проверенный stand — отдельный проект в локальном GitLab18.2.2CE/Runner18.2.2,
без домашнего Proxmox/VPN. ACL, authenticated actor, atomic rollback,
fresh merge check, restart и retry проверены на установленном комплекте.
SSH profile настроен, live SSH-проверка не выполнялась. Production rollout и
миграция прежних архивных выпусков в эту приёмку не входят.
Проверки адаптера и границы локального стенда описаны в [руководстве](../dev/gitlab-local/README.md).

Собственная [`.gitlab-ci.yml`](../.gitlab-ci.yml) репозитория DPM — developer
pipeline, не клиентская установка. Его advisory version job без настроенной
trusted published history не является release enforcement.
