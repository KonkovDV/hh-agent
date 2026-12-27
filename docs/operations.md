# Локальный запуск и управление данными

## Запуск из исходников

Перейдите в корень репозитория. [Общий сценарий запуска](../scripts/launch.py) использует Python 3.12+ и код из `src/`. Если есть `.venv`, оболочка выбирает её интерпретатор. Установка пакетов при старте не требуется.

| Задача | Windows | Linux и macOS |
|---|---|---|
| Проверка без внешних запросов | `.\check-launch.bat` | `./check-launch.sh` |
| Учебная база | `.\start.bat -SeedDemo` | `./start.sh --demo` |
| Рабочая база | `.\start.bat` | `./start.sh` |
| Демо на другом порту | `.\start.bat -SeedDemo -NoBrowser -Port 8788` | `./start.sh --demo --port 8788` |

Откройте `http://127.0.0.1:8787/` или подставьте выбранный порт. Адрес `/health` возвращает версию, доступность MCP и признак `auth_required`. Остановить сервер можно сочетанием `Ctrl+C`.

В рабочем режиме `init` создаёт недостающие файлы из примеров. При первом запуске профиль содержит учебные данные. Замените их в разделе **Профиль** до работы с реальными вакансиями. Импорт заменяет профиль, ранее созданные черновики остаются в базе. Проверьте их повторно или подготовьте заново.

| Данные | Рабочий запуск | Запуск с `--demo` |
|---|---|---|
| Политика | `config/config.local.toml` | `config/config.example.toml` |
| Профиль | `data/private/candidate_profile.json` | Пример, после импорта `outputs/demo/candidate_profile.json` |
| SQLite | `outputs/hh_agent.db` | `outputs/demo/hh_agent.db` |
| Карточки | `outputs/review_queue/` | `outputs/demo/review_queue/` |

Отдельная команда `hh-agent demo` использует `outputs/demo.db`. При работе с несколькими базами задавайте `--db` явно. Кнопка загрузки учебных вакансий добавляет их в текущую базу. Чтобы не смешивать данные, запускайте отдельный деморежим.

## Ручное подтверждение

В панели первая кнопка одобряет текст, вторая фиксирует отправку. В терминале после установки пакета используйте последовательно две команды. Замените `VACANCY_ID` идентификатором из своей очереди. Вторую команду выполняйте только после отправки на площадке.

```bash
hh-agent approve --approve-only --vacancy-id VACANCY_ID --policy config/config.local.toml --db outputs/hh_agent.db
hh-agent confirm-sent --vacancy-id VACANCY_ID --policy config/config.local.toml --db outputs/hh_agent.db
```

Старый вызов `approve` без `--approve-only` сразу записывает подтверждение отправки. В HTTP API такое же действие выполняет `POST /api/applications/{id}/approve` с пустым объектом. Для двух шагов передайте `{"approve_only": true}`, затем вызовите `/confirm-sent`. В Telegram используйте `/approve ID`, затем `/sent ID` в личном чате администратора. Ни одна из этих команд не подаёт отклик на площадке.

## Экспорт

В панели выберите каналы связи на вкладке **Резюме**. По умолчанию выбран адрес почты. В CLI без `--contact-scope` включены все заполненные контактные поля. Например, следующий вызов оставляет только почту в блоке контактов.

```bash
hh-agent adapt-resume --vacancy-id osint_fintech_fresh --contact-scope email --out-html outputs/cv.html --out-tex outputs/cv.tex --out-json-resume outputs/cv.json
```

Пример использует вымышленный профиль. Для своих данных укажите `--profile` и `--vacancies`. В API параметр `?channels=email` работает для HTML, LaTeX и JSON. Пустое значение `?channels=` скрывает все каналы. Выбор не меняет имя, город или произвольный текст в описании опыта.

## Docker Compose

```powershell
.\start-docker.ps1
```

```bash
./start-docker.sh
```

Сценарий создаёт `.env` при его отсутствии и записывает в него случайный `HH_AGENT_MCP_TOKEN`, если поле пусто. Введите токен в панели. Внутри контейнера сервер слушает `0.0.0.0`, снаружи порт опубликован на `127.0.0.1`. Профиль, база и карточки сохраняются в томе `hh-agent-state`. При первом запуске импортируйте профиль в панели. Файл политики задаётся через `HH_AGENT_CONFIG_FILE` относительно каталога `deploy/`.

```bash
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml stop hh-agent-web
```

Для Telegram подготовьте `TG_BOT_TOKEN`, `TG_ADMIN_CHAT_ID` и `TG_ADMIN_USER_ID`, импортируйте профиль и запустите сценарий с `-WithTelegram` или `--with-telegram`. Для остановки выполните `docker compose -f deploy/docker-compose.yml --profile telegram stop`. Не запускайте несколько получателей `getUpdates` с одним токеном.

## Если запуск не удался

- **Порт занят.** Уточните, не запущен ли контейнер. Для второго экземпляра выберите другой порт и отдельную базу.
- **Ошибка политики.** Значения `true` и `false` записываются без кавычек. Параметры `pause_on_test` и `pause_on_external_url` должны оставаться включёнными.
- **Проблема с профилем.** Проверьте наличие файла, структуру JSON и список `resume_slots`. Загружайте исходный экспорт hh.ru через `import-resume`.
- **Расхождение журнала.** Сохраните резервную копию базы и файлов WAL до исправлений. Выполните `verify-audit` и `verify-consistency` с тем же `--db`. Указание нового пути создаст другую базу.
- **HTTP 403 или CAPTCHA.** Остановите синхронизацию и проверьте доступ. Вставка текста работает независимо от API. `doctor --live` делает внешние запросы, включая `getMe` при настройке Telegram.
