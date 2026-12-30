"""Streamlit dashboard for viewing, filtering, refreshing, and exporting Swedish tenders."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

import config
from analyzer import TenderAnalysis
from exporter import (
    VERDICT_BADGE,
    list_cached_json_files,
    load_json_cache,
    render_csv_bytes,
    render_markdown_text,
)
from main import run_triage

SOURCE_OPTIONS = ("ted", "eavrop", "kommers")
SOURCE_LABELS = {"ted": "TED", "eavrop": "e-Avrop", "kommers": "KommersAnnons"}
VERDICT_ORDER = ("GO", "MAYBE", "NO-GO")


def _matches_filters(
    item: TenderAnalysis,
    *,
    sources: set[str],
    verdicts: set[str],
    stockholm_only: bool,
    query: str,
) -> bool:
    """Return True if a TenderAnalysis satisfies all active UI filters."""
    if sources and item.source not in sources:
        return False
    if verdicts and item.small_firm_verdict not in verdicts:
        return False
    if stockholm_only and "stockholm" not in item.location.lower():
        return False
    if query:
        haystack = " ".join(
            [
                item.publication_number,
                item.title_ru,
                item.title_original,
                item.buyer,
                item.location,
                item.verdict_reason,
                item.plain_summary,
                item.risk_and_catch,
                item.recommended_action,
                item.entry_checklist,
                " ".join(item.cpv_codes),
                " ".join(item.skallkrav_summary),
            ]
        ).lower()
        if query not in haystack:
            return False
    return True


def _build_table_dataframe(items: list[TenderAnalysis]) -> pd.DataFrame:
    """Convert filtered analyses into a clean DataFrame for st.dataframe."""
    rows = [
        {
            "Вердикт": VERDICT_BADGE.get(item.small_firm_verdict, item.small_firm_verdict),
            "Источник": item.source,
            "Название": item.title_ru,
            "Заказчик": item.buyer,
            "Локация": item.location,
            "Бюджет": item.budget_sek,
            "Дедлайн": item.deadline,
            "CPV": ", ".join(item.cpv_codes),
            "Ссылка": item.ted_url,
        }
        for item in items
    ]
    return pd.DataFrame(rows)


def main() -> None:
    """Render the Sweden Tender Triage Streamlit dashboard."""
    st.set_page_config(
        page_title="Sweden Tender Triage",
        page_icon="🏗️",
        layout="wide",
    )

    st.title("🏗️ Строительные тендеры Швеции — Триаж-дашборд")

    with st.sidebar:
        st.header("🔄 Сбор и обновление")
        selected_sources = st.multiselect(
            "Источники",
            options=list(SOURCE_OPTIONS),
            default=list(SOURCE_OPTIONS),
            format_func=lambda key: SOURCE_LABELS.get(key, key),
        )
        limit_per_source = st.slider("Лимит на источник", min_value=3, max_value=25, value=10)
        has_api_key = bool(config.GEMINI_API_KEY)
        use_dry_run = st.checkbox(
            "Mock-режим (--dry-run)",
            value=not has_api_key,
            disabled=not has_api_key,
            help="Без GEMINI_API_KEY в .env автоматически используется мок-анализ.",
        )

        if st.button("🔄 Обновить сейчас", type="primary", width="stretch"):
            if not selected_sources:
                st.error("Выбери хотя бы один источник.")
            else:
                progress_bar = st.progress(0, text="Запуск сбора тендеров...")

                def _on_progress(idx: int, total: int, label: str) -> None:
                    progress_bar.progress(idx / max(total, 1), text=f"{idx}/{total}: {label}")

                try:
                    result = run_triage(
                        sources=selected_sources,
                        limit=limit_per_source,
                        dry_run=use_dry_run,
                        output_dir=config.OUTPUT_DIR,
                        progress_cb=_on_progress,
                    )
                    progress_bar.empty()
                    if result.source_errors:
                        for src_name, err in result.source_errors.items():
                            st.warning(f"Источник {src_name}: {err}")
                    st.success(f"Обновлено: {len(result.analyses)} тендеров.")
                    st.rerun()
                except Exception as exc:
                    progress_bar.empty()
                    st.error(f"Ошибка обновления: {exc}")

        st.divider()
        st.header("🔍 Фильтры")
        cache_files = list_cached_json_files(config.OUTPUT_DIR)
        selected_cache: Path | None = None
        if cache_files:
            selected_cache = st.selectbox(
                "Снимок кэша",
                options=cache_files,
                format_func=lambda p: p.name,
            )

        filter_sources = st.multiselect(
            "Источник в отчёте",
            options=["TED", "e-Avrop", "KommersAnnons"],
            default=["TED", "e-Avrop", "KommersAnnons"],
        )
        filter_verdicts = st.multiselect(
            "Вердикт",
            options=list(VERDICT_ORDER),
            default=list(VERDICT_ORDER),
        )
        stockholm_only = st.checkbox("Только Стокгольм (Stockholms län)", value=False)
        search_query = st.text_input(
            "Поиск по CPV / ключевым словам",
            placeholder="например: 4526, tak, Nacka, ID06",
        ).strip().lower()

    if selected_cache is None:
        st.info(
            "Кэш `output/tenders_*.json` пока пуст. Нажми **«🔄 Обновить сейчас»** слева "
            "или запусти `python main.py` в терминале."
        )
        return

    cached = load_json_cache(selected_cache)
    mode_label = "DRY-RUN (мок-анализ)" if cached.dry_run else "Gemini LLM"
    st.caption(
        f"Кэш: `{cached.path.name}` · Дата отчёта: **{cached.report_date}** · "
        f"Режим: **{mode_label}**"
        + (f" · Обновлён: {cached.generated_at}" if cached.generated_at else "")
    )

    filtered = [
        item
        for item in cached.analyses
        if _matches_filters(
            item,
            sources=set(filter_sources),
            verdicts=set(filter_verdicts),
            stockholm_only=stockholm_only,
            query=search_query,
        )
    ]

    go_count = sum(1 for x in filtered if x.small_firm_verdict == "GO")
    maybe_count = sum(1 for x in filtered if x.small_firm_verdict == "MAYBE")
    sthlm_count = sum(1 for x in filtered if "stockholm" in x.location.lower())

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Показано тендеров", f"{len(filtered)} / {len(cached.analyses)}")
    col2.metric("🟢 GO", go_count)
    col3.metric("🟡 MAYBE", maybe_count)
    col4.metric("📍 Стокгольм", sthlm_count)

    try:
        report_dt = date.fromisoformat(cached.report_date)
    except ValueError:
        report_dt = date.today()

    dl_col1, dl_col2, _ = st.columns([1, 1, 3])
    dl_col1.download_button(
        "⬇️ Скачать CSV (Excel)",
        data=render_csv_bytes(filtered),
        file_name=f"tenders_{report_dt.isoformat()}_filtered.csv",
        mime="text/csv",
        width="stretch",
        disabled=not filtered,
    )
    dl_col2.download_button(
        "⬇️ Скачать Markdown",
        data=render_markdown_text(filtered, report_date=report_dt, dry_run=cached.dry_run),
        file_name=f"tenders_{report_dt.isoformat()}_filtered.md",
        mime="text/markdown",
        width="stretch",
        disabled=not filtered,
    )

    if not filtered:
        st.warning("По текущим фильтрам ничего не найдено.")
        return

    st.subheader("Сводная таблица")
    st.dataframe(
        _build_table_dataframe(filtered),
        width="stretch",
        hide_index=True,
        column_config={
            "Ссылка": st.column_config.LinkColumn("Ссылка", display_text="Открыть"),
        },
    )

    st.subheader("Карточки тендеров")
    for item in filtered:
        badge = VERDICT_BADGE.get(item.small_firm_verdict, item.small_firm_verdict)
        header = f"{badge} [{item.source}] {item.title_ru} — {item.budget_sek} | {item.deadline}"
        with st.expander(header, expanded=(item.small_firm_verdict == "GO")):
            meta_left, meta_right = st.columns(2)
            meta_left.markdown(f"**Заказчик:** {item.buyer}")
            meta_left.markdown(f"**Локация:** {item.location}")
            meta_left.markdown(f"**CPV:** {', '.join(item.cpv_codes) or 'Не указаны'}")
            meta_right.markdown(f"**Бюджет:** {item.budget_sek}")
            meta_right.markdown(f"**Дедлайн:** {item.deadline}")
            meta_right.markdown(f"**Источник / ID:** [{item.publication_number}]({item.ted_url})")

            st.markdown(f"**Суть работ:** {item.plain_summary or item.title_ru}")
            st.markdown(f"**Подвох и оценка:** {item.risk_and_catch or item.verdict_reason}")
            st.markdown(f"**Следующий шаг:** {item.recommended_action or 'Проверить документацию на портале'}")
            st.markdown(f"**Что подготовить:** {item.entry_checklist or 'См. требования ниже'}")
            st.markdown("**Ключевые требования (skallkrav):**")
            for req in item.skallkrav_summary:
                st.markdown(f"- {req}")


if __name__ == "__main__":
    main()
