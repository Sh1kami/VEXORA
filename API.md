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
| GET/PATCH | `/api/settings` | `server,monitor_enabled,poll_seconds,fee_bps,fee_cap,theme,interface_mode,windows_notifications,sound_enabled`. Интервал 60–3600 секунд; разрешённый источник может требовать большего. 100 bps = 1%. Комиссия null, пока не задана. |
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
