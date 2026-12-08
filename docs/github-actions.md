# GitHub Actions для dev-ветки

Workflow **Hat workshop dev CI** хранится в [.github/workflows/hat-workshop-dev.yml](../.github/workflows/hat-workshop-dev.yml). Он запускается на каждый push в `feature/hat-workshop-ai-dev`.

1. В репозитории откройте **Settings → Actions → General**. Если Actions отключены, включите их и разрешите официальные действия `actions/checkout` и `actions/setup-python`. Workflow использует штатный `GITHUB_TOKEN` с правом чтения содержимого репозитория. Отдельные секреты, Neon и Render для CI не нужны.
2. Отправьте коммит в dev-ветку командой `git push origin HEAD:feature/hat-workshop-ai-dev`.
3. Во вкладке [Actions](https://github.com/AIML22/uii_test/actions/workflows/hat-workshop-dev.yml) откройте запуск с соответствующим SHA и задание **verify**. Результат доступен также на странице коммита.
4. Шаг **Check build and ASGI startup** компилирует Python, поднимает приложение с чистой SQLite и проверяет `/healthz`. Шаг **Run automated tests** запускает полный набор pytest, включая выбор мастера, двустороннюю переписку, права доступа и подстановку тегов.
5. Для просмотра из терминала выполните `gh run list --branch feature/hat-workshop-ai-dev`, затем `gh run view RUN_ID --log-failed` для упавшего запуска.

Для локального запуска установите `python -m pip install -r requirements-dev.txt` и выполните `python -m pytest -q`. Проверки dev-ветки не запускают деплой Render.
