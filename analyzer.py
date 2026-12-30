"""LLM and mock tender triage analysis using Google GenAI Structured Outputs."""

from __future__ import annotations

import logging
import re
from typing import Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

import config
from models import RawTender
from ted_client import ensure_system_truststore

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """Ты — практичный сметчик и консультант по строительным госзакупкам в Швеции (LOU / TED / e-Avrop / KommersAnnons).
Твоя задача — разобрать шведский строительный тендер на понятном русском языке для владельца небольшой строительной фирмы (5–20 сотрудников, базируется в Стокгольме или работает по Швеции).

Пиши живо, конкретно и без канцелярита (в духе: «Рамочный контракт с крупным общим лимитом, но отдельные вызовы могут быть небольшими; стоит проверить требования к обороту»). Не повторяй дословно заголовок там, где можно объяснить суть работ.

Правила заполнения полей:
1. title_ru: точный и понятный перевод названия закупки на русский.
2. buyer: название заказчика (коммуна, госорган или компания).
3. location: город/регион выполнения работ. Если это Стокгольм или лена Стокгольма (SE110, Arlanda, Bromma, Solna, Nacka, Österåker, Botkyrka, Slagsta, Upplands-Bro и т.д.), обязательно добавь "[Stockholm / Stockholms län]".
4. budget_sek: ориентировочный бюджет с валютой (например, "20 000 000 SEK") или "Не указан".
5. deadline: дата/время дедлайна подачи заявки или "Не указан".
6. plain_summary: строка 1 AI-разбора — суть работ простыми словами (1–2 предложения: что конкретно нужно строить, ремонтировать или поставлять на объекте и для кого).
7. risk_and_catch: строка 2 AI-разбора — почему такой вердикт и в чём главный подвох для фирмы 5–20 чел. (рамочное соглашение, скрытый бюджет, жёсткий порог оборота, требования ID06/BAS-P, узкая лицензия, удалённый регион).
8. recommended_action: строка 3 AI-разбора — конкретный следующий шаг (например: «Подаваться напрямую», «Открыть ТЗ и проверить минимальный оборот», «Не идти генподрядом — искать победителя под субподряд»).
9. entry_checklist: строка 4 AI-разбора — что подготовить или спросить в первую очередь (документы вроде F-skatt, ID06, ESPD, страховка, референсы или короткий запрос заказчику).
10. skallkrav_summary: список ключевых обязательных требований из описания/контекста (не выдумывай точные суммы оборота, если их нет в тексте).
11. small_firm_verdict:
   - "GO": посильно для команды 5–20 человек (локальный объём/бюджет до ~25–30 млн SEK, понятная нишевая работа или локальный объект в Стокгольме).
   - "MAYBE": спорно — рамочный контракт (`ramavtal`), скрытый бюджет на шведском портале или смежный регион; нужно заглянуть в ТЗ.
   - "NO-GO": мегапроект (100+ млн SEK, ж/д, мосты, очистные, школы под ключ) или требование масштаба крупного генподрядчика.
12. verdict_reason: краткое резюме вердикта в 1–2 предложениях.
"""


class TenderAnalysis(BaseModel):
    """Structured triage report for a single Swedish construction tender."""

    source: str = Field(default="TED", description="Source portal: TED, e-Avrop, or KommersAnnons.")
    publication_number: str = Field(description="Notice identifier, e.g. 827603-2026 or eavrop-74955.")
    title_ru: str = Field(description="Clear Russian translation of the tender title.")
    buyer: str = Field(description="Contracting authority or buyer name.")
    location: str = Field(
        description="City/region in Sweden; explicitly mark Stockholm / Stockholms län if applicable."
    )
    budget_sek: str = Field(description="Estimated budget in SEK/EUR or 'Не указан'.")
    deadline: str = Field(description="Submission deadline date/time or 'Не указан'.")
    plain_summary: str = Field(
        default="",
        description="Line 1 of AI explanation: plain-Russian summary of the actual work scope.",
    )
    risk_and_catch: str = Field(
        default="",
        description="Line 2 of AI explanation: main risks, catch, or threshold hurdle for a 5-20 person firm.",
    )
    recommended_action: str = Field(
        default="",
        description="Line 3 of AI explanation: concrete next step (bid directly, check turnover in docs, or subcontract).",
    )
    entry_checklist: str = Field(
        default="",
        description="Line 4 of AI explanation: documents or initial check to prepare before bidding.",
    )
    skallkrav_summary: list[str] = Field(
        description="Key mandatory requirements (turnover, ISO, ID06, licenses, experience, language)."
    )
    small_firm_verdict: Literal["GO", "MAYBE", "NO-GO"] = Field(
        description="Feasibility verdict for a 5-20 person construction company."
    )
    verdict_reason: str = Field(
        description="1-2 sentences explaining why the firm should or should not bid."
    )
    ted_url: str = Field(
        description="Direct notice URL on TED, e-Avrop, or KommersAnnons."
    )
    cpv_codes: list[str] = Field(
        default_factory=list,
        description="CPV codes associated with the tender.",
    )
    title_original: str = Field(
        default="",
        description="Original Swedish/source tender title.",
    )


def create_genai_client(api_key: str) -> genai.Client:
    """Create a Google GenAI client with OS truststore and explicit HTTP timeout."""
    ensure_system_truststore()
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=30000),
    )


def _format_budget_display(raw_value: str, currency: str) -> str:
    """Format raw numeric string into space-grouped display value."""
    if not raw_value:
        return "Не указан"
    cleaned = re.sub(r"\s+", "", raw_value)
    try:
        amount = float(cleaned)
        if amount.is_integer():
            formatted = f"{int(amount):,}".replace(",", " ")
        else:
            formatted = f"{amount:,.2f}".replace(",", " ")
        return f"{formatted} {currency or 'SEK'}".strip()
    except ValueError:
        return f"{raw_value} {currency}".strip()


def _format_deadline_display(raw_deadline: str) -> str:
    """Normalize ISO/portal date into a compact human-readable string."""
    if not raw_deadline:
        return "Не указан"
    match = re.match(r"^(\d{4}-\d{2}-\d{2})(?:T(\d{2}:\d{2}))?", raw_deadline)
    if match:
        date_part, time_part = match.groups()
        return f"{date_part} {time_part}".strip() if time_part else date_part
    return raw_deadline


def _resolve_notice_url(tender: RawTender) -> str:
    """Return canonical notice URL, preserving non-TED portal URLs."""
    if tender.ted_url:
        return tender.ted_url
    return config.TED_DETAIL_URL_TEMPLATE.format(publication_number=tender.publication_number)


def _build_tender_prompt(tender: RawTender) -> str:
    """Serialize a RawTender into a concise, structured prompt for Gemini."""
    budget = _format_budget_display(tender.estimated_value, tender.currency)
    deadline = _format_deadline_display(tender.deadline)
    canonical_url = _resolve_notice_url(tender)
    parts = [
        f"source: {tender.source}",
        f"publication_number: {tender.publication_number}",
        f"ted_url: {canonical_url}",
        f"title_original: {tender.title}",
        f"buyer: {tender.buyer}",
        f"buyer_city: {tender.buyer_city or 'Не указан'}",
        f"location_hint: {tender.location_hint or 'Не указан'}",
        f"nuts_codes: {', '.join(tender.nuts_codes) or 'Нет'}",
        f"cpv_codes: {', '.join(tender.cpv_codes) or 'Нет'}",
        f"budget_raw: {budget}",
        f"publication_date: {tender.publication_date or 'Не указана'}",
        f"deadline_raw: {deadline}",
        f"submission_languages: {', '.join(tender.submission_languages) or 'Не указан'}",
        f"selection_criteria: {tender.selection_criteria or 'Нет в сводке'}",
        f"contract_conditions: {tender.contract_conditions or 'Нет в сводке'}",
        f"description:\n{tender.description or 'Описание отсутствует'}",
    ]
    if tender.xml_excerpt:
        parts.append(f"xml_additional_details:\n{tender.xml_excerpt}")
    return "\n".join(parts)


def analyze_tender(
    tender: RawTender,
    *,
    client: genai.Client,
    model: str = config.GEMINI_MODEL,
) -> TenderAnalysis:
    """Analyze a RawTender via Gemini Interactions API with Pydantic structured output."""
    prompt = _build_tender_prompt(tender)
    interaction = client.interactions.create(
        model=model,
        system_instruction=SYSTEM_INSTRUCTION,
        input=prompt,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": TenderAnalysis.model_json_schema(),
        },
        store=False,
    )

    output_text = getattr(interaction, "output_text", None)
    if not output_text:
        raise ValueError(
            f"Empty structured response from Gemini for notice {tender.publication_number}"
        )

    analysis = TenderAnalysis.model_validate_json(output_text)
    canonical_url = _resolve_notice_url(tender)
    return analysis.model_copy(
        update={
            "source": tender.source,
            "publication_number": tender.publication_number,
            "ted_url": canonical_url,
            "cpv_codes": list(tender.cpv_codes),
            "title_original": tender.title,
        }
    )


def _is_stockholm_area(tender: RawTender) -> bool:
    """Detect whether notice performance location is in Stockholm / Stockholms län."""
    if "SE110" in tender.nuts_codes:
        return True
    if tender.nuts_codes:
        return False
    haystack = " ".join(
        [tender.title, tender.location_hint, tender.buyer_city, tender.description]
    ).lower()
    return any(
        kw in haystack
        for kw in (
            "stockholm",
            "arlanda",
            "bromma",
            "österåker",
            "solna",
            "nacka",
            "södertälje",
            "slagsta",
            "botkyrka",
            "huddinge",
            "upplands-bro",
            "täby",
            "sollentuna",
        )
    )


def _parse_numeric_sek(tender: RawTender) -> float | None:
    """Parse estimated value in SEK (approximate EUR*11.5 if currency is EUR)."""
    if not tender.estimated_value:
        return None
    try:
        amount = float(re.sub(r"\s+", "", tender.estimated_value))
    except ValueError:
        return None
    if tender.currency.upper() == "EUR":
        return amount * 11.5
    return amount


def analyze_tender_mock(tender: RawTender) -> TenderAnalysis:
    """Deterministic local triage analyzer used in --dry-run mode without Gemini API calls."""
    is_sthlm = _is_stockholm_area(tender)
    loc = tender.location_hint or tender.buyer_city or "Швеция"
    if is_sthlm and "[stockholm / stockholms län]" not in loc.lower():
        loc = f"{loc} [Stockholm / Stockholms län]"

    budget_display = _format_budget_display(tender.estimated_value, tender.currency)
    deadline_display = _format_deadline_display(tender.deadline)
    combined_text = f"{tender.title} {tender.description} {tender.xml_excerpt}".lower()

    skallkrav: list[str] = []
    if "SWE" in tender.submission_languages:
        skallkrav.append("Язык заявки: шведский (SWE)")
    if "espd" in combined_text:
        skallkrav.append("ESPD (единый европейский документ закупки, добровольно/по запросу)")
    if "bas-p" in combined_text or "bas-u" in combined_text:
        skallkrav.append("Компетенция BAS-P / управление охраной труда")
    if "ramavtal" in combined_text or "hantverkartjänster" in combined_text:
        skallkrav.append("Рамочное/сервисное соглашение (референс-проекты, ID06 и фин. устойчивость)")
    if "kyla" in combined_text or "kylcentral" in combined_text:
        skallkrav.append("Специализация: промышленный/коммерческий холод и сервис")
    if "mark" in combined_text or "beläggning" in combined_text:
        skallkrav.append("Земляные работы и мощение/асфальт (ID06 и спецтехника)")
    if "va-" in combined_text or "vatten" in combined_text:
        skallkrav.append("Работы по водоснабжению/канализации (VA-entreprenad)")
    if "el" in tender.title.lower().split() or "4531" in " ".join(tender.cpv_codes):
        skallkrav.append("Электромонтажные работы (Elsäkerhetsverket / авторизация)")
    if "tak" in combined_text or "sticketak" in combined_text:
        skallkrav.append("Кровельные/реставрационные работы (опыт профильных объектов)")
    if not skallkrav:
        skallkrav.append("Детальные skallkrav в полной документации по ссылке")

    sek_value = _parse_numeric_sek(tender)
    is_mega_infra = any(
        kw in combined_text
        for kw in ("fyra spår", "trafikverket", "simhall", "rejektvattenrening")
    )

    plain_summary = (
        f"[DRY-RUN] Заказ от {tender.buyer}: «{tender.title}» "
        f"(регион: {loc}, ориентир по бюджету: {budget_display})."
    )

    if is_mega_infra or (sek_value is not None and sek_value >= 100_000_000):
        verdict: Literal["GO", "MAYBE", "NO-GO"] = "NO-GO"
        risk_and_catch = (
            "[DRY-RUN] Слишком крупный бюджет или сложный инфраструктурный объект для фирмы на 5–20 человек; "
            "высокие требования по обороту и банковским гарантиям."
        )
        recommended_action = "Не идти генподрядом; отследить победителя после закрытия и зайти на субподряд."
    elif sek_value is not None and sek_value <= 15_000_000:
        verdict = "GO"
        risk_and_catch = (
            "[DRY-RUN] Посильный бюджет для команды 5–20 человек"
            + (" в стокгольмском регионе." if is_sthlm else ", важно учесть логистику до объекта.")
        )
        recommended_action = "Открыть карточку на портале и готовить заявку напрямую."
    elif tender.source in {"e-Avrop", "KommersAnnons"} and sek_value is None:
        verdict = "GO" if is_sthlm else "MAYBE"
        risk_and_catch = (
            "[DRY-RUN] Муниципальная/локальная закупка со скрытым в ТЗ бюджетом"
            + (" в Стокгольме — хорошие шансы для небольшой бригады." if is_sthlm else " — нужно проверить объём.")
        )
        recommended_action = "Зайти в карточку по ссылке и проверить сметный объём и порог оборота."
    elif "ramavtal" in combined_text:
        verdict = "MAYBE"
        risk_and_catch = (
            "[DRY-RUN] Рамочный контракт с крупным общим лимитом, но отдельные вызовы могут быть небольшими; "
            "подвох часто в требовании к годовому обороту."
        )
        recommended_action = "Проверить минимальный оборот и число референс-объектов в AF-delen."
    else:
        verdict = "MAYBE"
        risk_and_catch = (
            "[DRY-RUN] Средний или неуточнённый масштаб контракта — нужно проверить требования по обороту и сертификациям."
        )
        recommended_action = "Быстро просмотреть ТЗ и сравнить требования со справками фирмы."

    entry_checklist = "Проверить F-skatt, ID06, страховку ответственности и 2–3 референс-проекта; подача на шведском."

    return TenderAnalysis(
        source=tender.source,
        publication_number=tender.publication_number,
        title_ru=f"[DRY-RUN] {tender.title}",
        buyer=tender.buyer,
        location=loc,
        budget_sek=budget_display,
        deadline=deadline_display,
        plain_summary=plain_summary,
        risk_and_catch=risk_and_catch,
        recommended_action=recommended_action,
        entry_checklist=entry_checklist,
        skallkrav_summary=skallkrav,
        small_firm_verdict=verdict,
        verdict_reason=risk_and_catch,
        ted_url=_resolve_notice_url(tender),
        cpv_codes=list(tender.cpv_codes),
        title_original=tender.title,
    )
