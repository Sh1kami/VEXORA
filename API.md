# VEXORA REST API 0.1.0

Core: Python 3.12+, FastAPI и SQLite. Desktop и Telegram используют одно состояние через HTTP. По умолчанию `http://127.0.0.1:8765`. Все запросы, кроме скачивания файлов, отдают JSON. Список возвращается прямым массивом. Параметры и ID в пути кодируются как URL. Время наблюдений и сделок хранится в UTC ISO 8601 (`...Z`); суммы — целые игровые доллары. Ошибки имеют `detail`: сообщение или ошибки полей; HTTP 400 — Host, 401 — доступ, 403 — Origin, 404 — не найдено, 409 — конфликт, 413 — размер, 422 — валидация.

## Доступ

- Локально без токена принимаются запросы только с loopback и разрешённым Host.
- Если задан `VEXORA_API_TOKEN`, все `/api/*` требуют `Authorization: Bearer …`; без токена удалённое подключение не работает. `VEXORA_ALLOWED_HOSTS` — список точных дополнительных имён (без схемы и порта), разделённых запятыми. Прокси должен сохранять Host, не открывать HTTP в Интернет и завершать TLS.
- Core не отдаёт токены в статусе, диагностике, экспорте или backup. `VEXORA_TELEGRAM_CONFIGURED=1` — только метка наличия настроенного процесса бота, не проверка его доступности.
- Чтение каталога, истории и предложений ничего не вызывает в игре. Desktop и Telegram не получают доступ к игре или её сессии.
- `VEXORA_DEMO=1` переключает на отдельную базу. Кастомный `VEXORA_DB_PATH` получает суффикс `.demo` в демо. Внешние заявки в демо не выполняются.

## Рынок, диагностика и настройки

| Метод | Маршрут | Запрос / ответ |
|---|---|---|
| GET | `/healthz` | `{ok,version}`; подробности и данные не возвращаются. |
| GET | `/api/status` | `{mode,version,server,counts,settings,monitor,sources,telegram}`. `sources.live` означает наличие разрешённого активного источника, не факт актуальности конкретного объявления. `monitor.last_success` остаётся null без опроса источника. |
| GET | `/api/servers` | Известные имена из каталога и настройка текущего сервера; не заявляет полный официальный перечень. |
| GET | `/api/catalog` | `server,q,category,limit,offset`; строки `{server,item_id,name,category,image_url,variant,source}`. |
| GET | `/api/watchlist` | `server`; каталог и поля `enabled,target_price,min_profit,min_discount_pct,strategy_id,created_at`. |
| PUT | `/api/watchlist/{item_id}` | `server`; непереданные параметры сохраняются. Для нового товара `enabled=true`, стратегия Balanced. |
| DELETE | `/api/watchlist/{item_id}` | `server`; возвращает `{deleted}`. |
| GET | `/api/analytics/{item_id}` | `server,variant`; `{item,variant,stats,sales,aggregates,listings,evidence}`. |
| GET | `/api/opportunities` | `server,status,limit`; `{id,server,item_id,name,listing_id,price,market_price,net_profit,discount_pct,confidence,observed_at,detected_at,source,kind,status,detail}`. |
| PATCH | `/api/opportunities/{id}` | `{status:"active"|"ignored"}`. |
| GET | `/api/opportunities/{id}/listing` | Последнее наблюдение и журнал цен; `availability:"not_verified"` означает отсутствие проверки через официальный источник. Это не гарантирует, что товар всё ещё доступен. |
| GET | `/api/notifications` | `limit,after_id`; с `after_id` порядок от старых к новым, без него наоборот. Числовой ID сохраняется для курсора Telegram. |
| PATCH | `/api/notifications/{id}` | `{read:true|false}`. |
| GET/PATCH | `/api/settings` | `server,monitor_enabled,poll_seconds,fee_bps,fee_cap,theme,interface_mode,optical,glass_opacity,glass_blur,glass_glow,visual_fx,onboarding_completed,ui_preferences_migrated,windows_notifications,sound_enabled`. Интервал 60–3600 секунд; разрешённый источник может требовать большего. 100 bps = 1%. Комиссия null, пока не задана. |
| GET | `/api/diagnostics` | Статус, quick_check SQLite, версии миграций, `real_game_actions:false`. |
| GET | `/api/export` | JSON-экспорт; нет секретов. |
| GET | `/api/backup` | Согласованный снимок SQLite, включая портфели и настройки. Скачивайте только в доверенное место. |

`stats.periods` содержит `24h,7d,14d,30d,90d`. Аналитика рассчитывается по отдельным сделкам одной комплектации, не по агрегатам и не по ценникам объявлений. Ответ включает ликвидность, доверие 0–100, возраст, наблюдаемую длительность до продажи только при наличии связанных меток, оценку комиссии и чистой прибыли только при известных параметрах. У `market_shift` поле цены предложения и ID объявления могут отсутствовать. Старые наблюдения могут оставаться в истории, не становясь срочными уведомлениями. Повторное получение той же цены не создаёт дубликат.

## Ручной импорт

`POST /api/import`: `{"kind":"catalog"|"sales"|"listings"|"aggregates","csv":"..."}` или массив `records` вместо `csv`. Сначала каталог, затем данные по его товарам. Отсутствующие обязательные поля, конфликтующие ID и строки неверного типа отклоняют всю пачку.

| Тип | Обязательные поля | Дополнительно |
|---|---|---|
| catalog | `server,item_id,name,category` | `image_url,variant,source` |
| sales | `server,item_id,sale_id,price,sold_at` | `quantity,variant,source,listed_at` (дата связанного исходного объявления, не позднее продажи) |
| listings | `server,item_id,id,price,observed_at` | `quantity,variant,source,listed_at,url` |
| aggregates | `server,item_id,date,sales_count` | `period_days` (1–365, по умолчанию 1), `avg_price,min_price,max_price,volume,variant,source` |

В ручном импорте внешний label всегда сохранён как `manual:label`, не как доверенный источник. Ручной снимок не подтверждает доступность и не запускает автоматическую симуляцию покупки. При наложении дневных/скользящих окон их нельзя складывать; они возвращаются отдельно. Результат `{kind,total,accepted,duplicate,new_events}`.

## Стратегии и виртуальные сделки

| Метод | Маршрут | Запрос / ответ |
|---|---|---|
| GET/POST | `/api/strategies` | Список пресетов и пользовательских; POST `{name,rules:{min_discount_pct,min_net_profit,min_roi_pct,max_purchase_price,min_liquidity,min_sales,min_confidence,max_history_age_hours,max_listing_age_seconds,target_price,fee_bps,fee_cap,buy_fee_bps,allow_risk,alert_rare,categories,excluded_items,rare_items,anomaly_discount_pct,market_shift_pct,min_price_drop_pct}}`. Можно передать значения плоско. Пресеты только для чтения. |
| PATCH/DELETE | `/api/strategies/{id}` | Изменяет только пользовательскую; null внутри `rules` удаляет отдельную настройку. |
| GET/POST | `/api/portfolios` | POST `{name,balance,scenario,fee_bps?,fee_cap?}`; сценарии optimistic, realistic, conservative. |
| GET | `/api/portfolios/{id}` | Баланс, допущения сценария, `holdings`, `history`, состояние виртуальной стратегии. |
| POST | `/api/portfolios/{id}/buy` | `{server,item_id,price,quantity,variant?}` или `{opportunity_id,quantity}`; для ID события используются сохранённые параметры объявления. |
| POST | `/api/portfolios/{id}/sell` | `{lot_id,price,quantity}`; виртуальная продажа. |
| POST | `/api/portfolios/{id}/holdings/{lot_id}/simulate-resale` | `quantity` в query; моделируемое исполнение, не факт реальной продажи. |
| PUT | `/api/portfolios/{id}/automation` | `{strategy_id,enabled}` включает/выключает только виртуальные покупки. Нужна явная комиссия и подходящее актуальное предложение из подтверждённого активного источника; без него покупок не будет. |
| POST | `/api/portfolios/{id}/reset` | Стирает историю/лоты этого портфеля, возвращает исходный виртуальный баланс и отключает автостратегию. |
| GET | `/api/portfolios/{id}/report` | `days`; отчёт по сделкам за период. |

### Восстановление SQLite

Остановите core (и desktop-процесс, если он запускает core) перед заменой файлов. Сохраните отдельную копию текущей папки базы, включая оставшиеся WAL/SHM, и восстановите **доверенный** скачанный backup на путь текущей базы с её именем, без старых WAL/SHM. Не смешивайте demo и production. После старта проверьте `/api/diagnostics` и портфели. HTTP-маршрута приёма чужих SQLite-баз нет.

### Контракт будущего источника

`vexora.providers.MarketDataProvider` отделяет каталог, индивидуальные продажи, агрегаты и актуальные объявления. Разрешённый `fetch_listings(server,item_ids)` должен возвращать **полный** снимок активных объявлений для переданных избранных товаров и поднимать ошибку при любой неполной/неопределённой выборке. Отсутствие в успешном снимке означает «не наблюдается», а не «продано». Провайдер задаёт крайний срок сетевых запросов и соблюдает документированные лимиты. В комплекте нет подставного API-адреса или обхода, а штатный provider явно недоступен.

## Протокол встраивания в NEXORA (следующее обновление после RC2)

Это отдельный режим запуска **без окна, браузера, трея и автозапуска VEXORA**.
Самостоятельный запуск и `--smoke-test` остаются прежними. Выпущенный RC2
этого протокола не содержит.

1. NEXORA создаёт уникальную приватную папку сеанса и генерирует случайный
   256-битный ключ **для одного сеанса** (base64url/hex, 43–128 символов).
   Передаёт ключ дочернему процессу в `VEXORA_API_TOKEN`, точный доверенный
   origin главного WebView в `VEXORA_EMBED_PARENT_ORIGIN` и PID NEXORA в
   `VEXORA_EMBED_PARENT_PID`. Допустимые origin: `http://tauri.localhost`,
   `https://tauri.localhost`, `http://localhost:1420`,
   `http://127.0.0.1:1420`; без wildcard и без подмены origin аргументом UI.
2. Запускает новый EXE, содержащий этот протокол:
   `VEXORA-0.1.0-Portable.exe --embedded-core --ready-file <абсолютный_путь> --stop-file <абсолютный_путь>`.
   Оба файла находятся в одной новой папке; ready не существует заранее.
   Встроенный режим использует обычную production-базу VEXORA и общий lock
   со standalone-окном Windows. Второй процесс не запускается поверх уже
   запущенного standalone. Демо-режим и смешивание CLI-режимов отклоняются.
3. Сервис сам резервирует динамический порт на `127.0.0.1`, проверяет
   аутентифицированный API и интерфейс, затем атомарно записывает
   `{"protocol":1,"url":"http://127.0.0.1:PORT/","pid":PID}`.
   PID может принадлежать внутреннему PyInstaller-процессу; родитель
   должен проверять принадлежность своей группе процессов, а не просто
   совпадение PID bootloader. Файл **не содержит токена или данных пользователя**.
   NEXORA проверяет точный loopback URL, не принимает query/fragment и
   выполняет аутентифицированный `GET /api/status` без proxy/redirect.
4. Родитель открывает iframe по этому URL. HTTP CSP дочернего документа
   допускает **только** настроенный `frame-ancestors`. Необходимо сохранить
   собственный origin iframe (`allow-scripts allow-same-origin` в sandbox,
   плюс `allow-downloads` для файлов; никаких разрешений верхнеуровневой
   навигации или всплывающих окон). Внутри дочернего документа доступен
   `GET /__vexora_embed` с только `{protocol:1,parent_origin}`.
5. Дочерний скрипт посылает
   `{type:"vexora:ready",protocol:1}` на точный родительский origin.
   NEXORA проверяет `event.origin` и `event.source === iframe.contentWindow`,
   затем отвечает
   `{type:"vexora:auth",protocol:1,token:SESSION_TOKEN}` на точный child origin.
   Ребёнок проверяет `event.origin` и `event.source === window.parent`,
   принимает токен только в память JS, проверяет `GET /api/status` и лишь
   после успеха посылает `{type:"vexora:authenticated",protocol:1}`.
   Токен не передаётся в URL, готовность, localStorage/sessionStorage,
   логи или SQLite. Прямой анонимный/API-запрос получает 401.
6. Для завершения NEXORA создаёт stop-файл. VEXORA останавливает Uvicorn,
   освобождает lock и удаляет свой ready-файл. Также останавливается при
   исчезновении папки сеанса или родительского процесса; на Windows удерживает
   process handle исходного PID. NEXORA дополнительно управляет группой
   процессов с kill-on-close и очищает папку сеанса после завершения.

Отдельная лицензия/VIP-проверка на этом этапе отсутствует; доступ означает
штатное включение локального модуля, а не авторизацию NEXORA-аккаунта.

### Долговечные настройки интерфейса (после RC3)

`optical` (standard/minimal), `onboarding_completed` и `ui_preferences_migrated` (boolean) сохраняются в SQLite вместе с `theme` и `interface_mode`, доступны через GET/PATCH `/api/settings` и в `settings` ответа `/api/status`. Новые ключи добавляются только при отсутствии. Старый рабочий профиль с импортом, избранным или портфелем считается прошедшим первый запуск; пустой профиль и синтетические демоданные — нет. Явно сохранённое значение не перезаписывается. Маркер миграции становится true при явном сохранении оформления или первого запуска; он не сбрасывается, чтобы старый браузерный кэш не заменил даже сознательно выбранные значения по умолчанию. Демо изолировано.

Настройки материала: `glass_opacity` — целое 30–90 (55 по умолчанию, непрозрачность панелей), `glass_blur` — целое 0–100 (65 по умолчанию), `glass_glow` — boolean (true), `visual_fx` — независимый мастер декоративных эффектов (boolean, true). Значения проверяются строго, null не разрешён. В матовом режиме параметры сохраняются, но оптическое размытие и свет при движении курсора не применяются. Новый набор ключей присутствует в GET/PATCH `/api/settings` и `/api/status.settings`; прежние данные, тема, режим и онбординг не заменяются.

### Импорт выбранного снимка / текста (строго локальный)
`GET /api/ocr/capabilities` показывает проверенную доступность встроенного (`bundled-tesseract`) или установленного (`system-tesseract`) локального OCR и языки; `bundled_status` и `bundled_exit_code` возвращают только фиксированный диагностический статус без пути или текста снимка.
`POST /api/ocr/preview`: `{server, text}` или `{server, image_base64}` (PNG, JPEG, WebP
до 3 МБ, 16 Мп). Возвращает кандидатов, распознанный текст, непрочитанные строки и
хеш снимка; **не сохраняет** изображения, распознанный текст или кандидатов в базе; временный обмен с изолированным встроенным OCR-процессом удаляется после выполнения.
`POST /api/ocr/commit`: `{server, capture_hash, preview_proof, mode, observed_at, confirmed: true, rows:[{name,item_id,price,quantity}]}`.
Требуется явное подтверждение, исходное время с часовым поясом, выбранные
строки и проверенные целые цены. `item_id` необязателен: при единственном точном
совпадении имени используется карточка каталога, иначе создаётся ручной ID
(если вариантов несколько, пользователь должен выбрать ID).
Повторный импорт идентичного изображения (пиксельный SHA-256) или нормализованного
текста на том же сервере не создаёт новых наблюдений. Источник — `manual:screenshot-ocr`
или `manual:ocr-text`, доступность не подтверждена, продажи и live-данные не создаются.
Доступ к этим маршрутам запрещён удалённым клиентам, не-localhost Host и демо.
