# Журнал намеренно неуспешной проверки GitHub Actions

- Ветка — `feature/hat-workshop-ai-dev`
- Коммит — `c9e0b5dc8d886f0be1b417cb7fbd78d9d74ae55b`
- Запуск — [Hat workshop dev CI #47430084011](https://github.com/AIML22/uii_test/actions/runs/47430084011)
- Задание — [verify, шаг Run automated tests](https://github.com/AIML22/uii_test/actions/runs/47430084011/job/145380746743)
- Сборка и проверка запуска ASGI прошли. Pytest завершился с кодом 1.

Тест намеренно ожидал второго мастера с именем `мастер-3` и тегом `@master-3`. Приложение вернуло правильные `мастер-2` и `@master-2`. Исправление восстанавливает корректное ожидание теста.

Фрагмент журнала GitHub Actions без префиксов времени.

```text
=================================== FAILURES ===================================
________________________ test_default_master_directory _________________________

tmp_path = PosixPath('/tmp/pytest-of-runner/pytest-0/test_default_master_directory0')

    def test_default_master_directory(tmp_path):
        app = create_app(settings_for(tmp_path))
        with TestClient(app):
            admin = admin_client(app)
            masters = admin.get('/api/masters').json()
>           assert [(m['name'], m['tag']) for m in masters] == [
                ('мастер-1', '@master-1'), ('мастер-3', '@master-3'),
            ]
E           AssertionError: assert [('мастер-1',... '@master-2')] == [('мастер-1',... '@master-3')]
E
E             At index 1 diff: ('мастер-2', '@master-2') != ('мастер-3', '@master-3')
E
E             Full diff: (-: missing in left side, +: extra in left side)
E               [
E                   (
E                       'мастер-1',
E                       '@master-1',
E                   ),
E                   (
E             -         'мастер-3',
E             ?                 ^
E             +         'мастер-2',
E             ?                 ^
E             -         '@master-3',
E             ?                  ^
E             +         '@master-2',
E             ?                  ^
E                   ),
E               ]

tests/test_masters.py:30: AssertionError
=============================== warnings summary ===============================
../../../../../opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/fastapi/testclient.py:1
  /opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/fastapi/testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
=========================== short test summary info ============================
FAILED tests/test_masters.py::test_default_master_directory - AssertionError: assert [('мастер-1',... '@master-2')] == [('мастер-1',... '@master-3')]

  At index 1 diff: ('мастер-2', '@master-2') != ('мастер-3', '@master-3')

  Full diff: (-: missing in left side, +: extra in left side)
    [
        (
            'мастер-1',
            '@master-1',
        ),
        (
  -         'мастер-3',
  ?                 ^
  +         'мастер-2',
  ?                 ^
  -         '@master-3',
  ?                  ^
  +         '@master-2',
  ?                  ^
        ),
    ]
1 failed, 65 passed, 1 warning in 26.03s
##[error]Process completed with exit code 1.
```
