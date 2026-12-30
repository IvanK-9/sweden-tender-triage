# Sweden Tender Triage

Concierge-MVP для автоматического сбора и триажа шведских строительных тендеров (CPV `45*`) для небольшой строительной фирмы (5–20 человек).

## Возможности
- **Мульти-источниковый сбор:**
  - `TED Search API v3` (`cn-standard`, с обогащением из eForms XML)
  - `e-Avrop` (открытый реестр шведских муниципальных и региональных тендеров)
  - `KommersAnnons` (открытые тендеры с карточками `NoticeOverview`, фильтрация закрытых `Efterannons`)
- **Дедупликация** пересечений между европейским TED и шведскими порталами (`dedup.py`).
- **LLM-триаж через Google Gemini (`google-genai`):** перевод названия, заказчик, локация (выделение `Stockholms län` / `SE110`), бюджет, дедлайн, сводка `skallkrav`, вердикт `GO / MAYBE / NO-GO`. При отсутствии `GEMINI_API_KEY` автоматически включается `--dry-run`.
- **Экспорт и кэш:** `output/tenders_YYYY-MM-DD.csv` (`utf-8-sig` для Excel), `.md` и `.json`.
- **Веб-дашборд (`app.py` на Streamlit):** чтение JSON-кэша, фильтры по источнику/вердикту/Стокгольму/CPV, кнопка обновления и выгрузка отфильтрованных `CSV`/`Markdown`.

## Быстрый старт

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env  # опционально: укажите GEMINI_API_KEY
```

### 1. Сбор и анализ (CLI)
```bash
# Полный сбор с 3 площадок (без GEMINI_API_KEY запустится в --dry-run)
python main.py --limit 10

# Только шведские площадки
python main.py --sources eavrop,kommers --limit 10
```

### 2. Веб-дашборд
```bash
streamlit run app.py
```

## Тесты
```bash
python -m unittest discover -s tests -q
```
