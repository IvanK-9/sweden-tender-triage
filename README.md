# Sweden Tender Triage

Инструмент автоматического сбора, дедупликации и AI-триажа государственных и муниципальных строительных тендеров Швеции (CPV `45*`) для малых подрядных компаний (5–20 сотрудников).

Проект решает практическую проблему шведского рынка госзакупок (LOU): крупные контракты публикуются в общеевропейском TED, а локальные заказы на 1–30 млн SEK распределены по национальным порталам (`e-Avrop`, `KommersAnnons`). Сервис объединяет эти потоки, отсекает неподъёмные мегапроекты и выдаёт короткую выжимку требований (`skallkrav`) с оценкой реалистичности участия.

---

## Архитектура

```mermaid
flowchart LR
    TED["TED Search API v3<br/>(cn-standard + XML)"] --> NORM["Нормализация<br/>RawTender"]
    EAV["e-Avrop<br/>(GridView HTML)"] --> NORM
    KOM["KommersAnnons<br/>(NoticeList + Overview)"] --> NORM
    NORM --> DEDUP["Дедупликация<br/>dedup.py"]
    DEDUP --> LLM{"GEMINI_API_KEY<br/>задан?"}
    LLM -- Да --> GEM["Google Gemini<br/>Structured Outputs"]
    LLM -- Нет / --dry-run --> MOCK["Локальный mock-триаж<br/>analyze_tender_mock"]
    GEM --> EXP["Экспорт<br/>exporter.py"]
    MOCK --> EXP
    EXP --> CSV["output/tenders_YYYY-MM-DD.csv"]
    EXP --> MD["output/tenders_YYYY-MM-DD.md"]
    EXP --> JSON["output/tenders_YYYY-MM-DD.json"]
    JSON --> UI["Streamlit Dashboard<br/>app.py"]
```

---

## Структура проекта

| Путь | Назначение |
|---|---|
| `main.py` | CLI-точка входа и общий пайплайн `run_triage(...)` |
| `app.py` | Веб-дашборд на Streamlit поверх JSON-кэша |
| `config.py` | Загрузка `.env` и константы фильтрации (`SWE`, `45*`, лимиты) |
| `models.py` | Унифицированная модель `RawTender` для всех источников |
| `ted_client.py` | Клиент TED Search API v3 с обогащением из eForms XML и системным `truststore` |
| `sources/base.py` | Протокол `TenderSource` для подключаемых площадок |
| `sources/ted_source.py` | Адаптер TED API v3 |
| `sources/eavrop_source.py` | Парсер открытых закупок `e-Avrop` (включая ASP.NET-пагинацию) |
| `sources/kommers_source.py` | Парсер `KommersAnnons` (фильтрация `Efterannons`/`Förhandsannons`, разбор карточек) |
| `dedup.py` | Удаление кросс-портальных дублей по нормализованным заголовку и заказчику |
| `analyzer.py` | Pydantic-схема `TenderAnalysis`, вызов `google-genai` и детерминированный `--dry-run` |
| `exporter.py` | Генерация CSV (`utf-8-sig`), Markdown, JSON-кэша и потоковых байтов для UI |
| `telegram_notifier.py` | Модуль форматирования и отправки дайджеста с CSV в Telegram Bot API |
| `Dockerfile` | Контейнерная сборка на базе `python:3.11-slim` |
| `tests/test_pipeline.py` | Юнит-тесты парсеров, дедупликации, анализатора, экспортера и фильтров UI |

---

## Требования и установка

- Python 3.11+ (проверено на Python 3.11 / 3.14)
- Зависимости перечислены в `requirements.txt`

```bash
git clone https://github.com/IvanK-9/sweden-tender-triage.git
cd sweden-tender-triage

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### Переменные окружения (`.env`)

Скопируйте `.env.example` в `.env`:

| Переменная | Обязательность | По умолчанию | Описание |
|---|---|---|---|
| `GEMINI_API_KEY` | Опционально | `""` | Ключ Google AI Studio. Если не задан, автоматически включается `--dry-run` |
| `GEMINI_MODEL` | Опционально | `gemini-3.5-flash-lite` | Имя модели Gemini для структурированного анализа (в `.env.example` также указан `gemini-3.8-flash`) |
| `TELEGRAM_BOT_TOKEN` | Опционально | `""` | Токен бота для модуля `telegram_notifier.py` |
| `TELEGRAM_CHAT_ID` | Опционально | `""` (fallback `ADMIN_TG_ID`) | ID чата/канала для отправки дайджеста |

---

## Использование

### 1. CLI-пайплайн (`main.py`)

```bash
# Сбор со всех 3 площадок (по 10 записей на источник)
python main.py

# Сбор только с национальных шведских площадок
python main.py --sources eavrop,kommers --limit 15

# Принудительный mock-анализ без расхода токенов Gemini
python main.py --dry-run --limit 5

# Ускоренный режим без догрузки eForms XML из TED
python main.py --no-xml
```

**Доступные флаги:**
- `--sources`: список источников через запятую (`ted`, `eavrop`, `kommers`; по умолчанию `ted,eavrop,kommers`).
- `--limit`: максимум тендеров на один источник (по умолчанию `10`).
- `--dry-run`: реальный сбор с порталов с подстановкой локального анализатора вместо Gemini API.
- `--no-xml`: пропуск загрузки полных XML-уведомлений TED.
- `--output-dir`: каталог для сохранения отчётов (по умолчанию `output/`).

После завершения в `output/` создаются три файла:
- `tenders_YYYY-MM-DD.csv` — таблица в `utf-8-sig` для открытия в Excel без искажения кириллицы и шведских символов.
- `tenders_YYYY-MM-DD.md` — сводная таблица и карточки тендеров для отправки клиенту.
- `tenders_YYYY-MM-DD.json` — снимок для быстрого чтения дашбордом.

### 2. Веб-дашборд (`app.py`)

```bash
streamlit run app.py
```

Дашборд читает последний `output/tenders_*.json` без повторных запросов к внешним API и предоставляет:
- переключение между сохранёнными датами отчётов;
- фильтрацию по источнику (`TED`, `e-Avrop`, `KommersAnnons`), вердикту (`GO`, `MAYBE`, `NO-GO`), региону `Stockholms län` и текстовый поиск по CPV и ключевым словам;
- кнопку **«Обновить сейчас»** для запуска `run_triage(...)` прямо из браузера;
- выгрузку текущей отфильтрованной выборки в `CSV` и `Markdown`.

### 3. Публикация на GitHub Pages (`docs/` + GitHub Actions)

Статическая версия дашборда находится в `docs/index.html` и обновляется автоматически workflow-сценарием `.github/workflows/pages.yml` (при каждом пуше в `main` и ежедневно по расписанию в `06:00 UTC`).

Для включения в новом форке/репозитории:
1. Откройте `Settings → Pages` и выберите **Source: GitHub Actions**.
2. Опционально добавьте `GEMINI_API_KEY` в `Settings → Secrets and variables → Actions` (без него workflow соберёт живые тендеры с порталов в режиме `--dry-run`).
3. После прогона workflow сайт доступен по адресу `https://ivank-9.github.io/sweden-tender-triage/`.

### 4. Docker

```bash
docker build -t sweden-tender-triage .

# Запуск CLI-сбора с сохранением отчётов на хост
docker run --rm --env-file .env -v "$(pwd)/output:/app/output" sweden-tender-triage --limit 10

# Запуск Streamlit-дашборда
docker run --rm -p 8501:8501 --env-file .env -v "$(pwd)/output:/app/output" \
  --entrypoint streamlit sweden-tender-triage run app.py --server.address=0.0.0.0
```

---

## Модель оценки тендеров (`TenderAnalysis`)

Каждый тендер приводится к строгой Pydantic-схеме со следующими полями:
- `source`, `publication_number`, `ted_url` — источник, идентификатор и прямая ссылка на закупку.
- `title_ru`, `title_original`, `cpv_codes` — перевод названия, оригинал и коды CPV.
- `buyer`, `location` — заказчик и регион (отдельно отмечается `Stockholms län` / `SE110`).
- `budget_sek`, `deadline` — ориентировочный бюджет и срок подачи заявки/запроса.
- `skallkrav_summary` — перечень критичных требований (оборот, ISO, ID06, BAS-P/BAS-U, язык подачи).
- `small_firm_verdict` и `verdict_reason`:
  - `GO` — посильный локальный объём или бюджет для команды 5–20 человек.
  - `MAYBE` — рамочное соглашение (`ramavtal`), скрытый бюджет либо смежный регион; требуется ручная проверка ТЗ.
  - `NO-GO` — крупный инфраструктурный проект (100+ млн SEK, ж/д, очистные сооружения) или генеральный подряд под ключ выше возможностей малой фирмы.

---

## Тестирование и проверка качества

```bash
# Юнит-тесты (парсеры, дедупликация, анализатор, экспорт, фильтры UI)
python -m unittest discover -s tests -q

# Проверка синтаксиса всех модулей
python -m compileall -q .
```

Внешние HTTP-запросы к TED, e-Avrop, KommersAnnons и Gemini API в юнит-тестах изолированы моками. Для интеграционной проверки работы с реальными порталами используйте `python main.py --dry-run --limit 5`.

---

## Ограничения и планы развития

- **Национальные порталы ниже порога ЕС:** `e-Avrop` и `KommersAnnons` парсятся из открытой части без авторизации; закрытые тендерные документы внутри порталов и система `TendSign / Mercell` требуют учётной записи поставщика.
- **Следующие шаги (подробнее в [BACKLOG.md](BACKLOG.md)):**
  1. SVG-иконки и фавиконка для веб-интерфейса.
  2. Мультиязычность (`RU` / `SV` / `EN`) для интерфейса и отчётов.
  3. Отслеживание присуждённых контрактов (`can-standard` в TED) под субподряд.
  4. Регулярная Telegram-рассылка через `telegram_notifier.py` и узкие `--cpv` фильтры.
  5. Версионирование (`CHANGELOG.md`, GitHub Releases) и расширенная документация (`CONTRIBUTING.md`, гайд по новым адаптерам).
