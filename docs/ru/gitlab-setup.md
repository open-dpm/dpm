# Зеркало DPM в вашем GitLab

[English version](../gitlab-setup.md)

Как один раз перенести проект DPM с GitHub в свой GitLab и потом получать новые версии. Это делает владелец или администратор группы. Если доступа в интернет нет, используйте [офлайн-комплект](install.md).

Замените `gitlab.example.com` адресом вашего GitLab, а группу `data` — своей.

---

## Часть 1. Первый импорт (через интерфейс, около 2 минут)

1. В GitLab: **New project → Import project → Repository by URL**.
2. Заполните:
   - **Git repository URL:** `https://github.com/open-dpm/dpm.git`
   - **Project slug:** `dpm`
   - **Project URL (namespace):** `data`
   - видимость: Internal или Private.
3. Нажмите **Create project**.

GitLab скопирует репозиторий со всеми ветками и тегами. Он появится по адресу `gitlab.example.com/data/dpm`.

> Импорт по URL копирует репозиторий **один раз**. Автоматическое обновление (pull mirroring) есть только в GitLab Premium, поэтому в бесплатной версии новые выпуски забирают вручную, как описано в части 2.

---

## Часть 2. Получить новую версию с GitHub

Когда на GitHub выходит новая версия DPM, например `v0.4.0`, перенесите её в GitLab с любого компьютера, где есть `git`.

**Один раз** склонируйте *свой* репозиторий и добавьте GitHub как источник:
```bash
git clone https://gitlab.example.com/data/dpm.git
cd dpm
git remote add upstream https://github.com/open-dpm/dpm.git
```
Теперь у локального репозитория два адреса: `origin` — ваш GitLab, куда вы отправляете изменения, и `upstream` — GitHub, откуда их получаете.

**При каждой новой версии:**
```bash
git pull --ff-only upstream main --tags   # update local main from GitHub, and fetch its tags
git push origin main --tags               # push them to your GitLab
```

После этого новые коммиты и теги есть в `data/dpm`.

> Используйте `pull`, а не `fetch`: `fetch` не обновит локальную ветку `main`, и `push` ничего не отправит. С `--ff-only` команда завершится ошибкой, если в зеркало кто-то случайно добавил свой коммит, и не создаст лишнего слияния.

---

## Часть 3. Создать релиз в GitLab (по желанию)

Чтобы домены могли ссылаться на точную версию:

1. `data/dpm` → **Deploy → Releases → New release**.
2. **Tag name:** уже перенесённый тег, например `v0.4.0`.
3. Заголовок — та же версия; описание скопируйте из `CHANGELOG.md`.
4. **Create release**.

Теперь домены могут указывать в CI `ref: v0.4.0`.

---

## Часть 4. Использовать перенесённую версию

Для локальных проверок установите нужный тег в виртуальное окружение Python:

```sh
python -m pip install "dpm @ git+https://gitlab.example.com/data/dpm.git@v0.4.0"
```

Проект также публикует образ `ghcr.io/open-dpm/dpm:0.4.0`. Если в вашем GitLab включён Container Registry, защитите шаблон тегов выпусков и запустите для тега задачу `build:image` из этого репозитория: она соберёт `$CI_REGISTRY_IMAGE:v0.4.0`. Один лишь импорт тега задачу не запускает.

## Часть 5. Включить проверки в репозитории домена

Следуйте [руководству для GitLab](ci-gitlab.md#задачи-в-docker): обычные задачи в Docker не требуют изменений на сервере. После этого авторы предлагают изменения контрактов через MR.
