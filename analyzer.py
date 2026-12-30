"""LLM and mock tender triage analysis using Google GenAI Structured Outputs."""

from __future__ import annotations

import logging
import re
from typing import Literal

from google import genai
from pydantic import BaseModel, Field

import config
from models import RawTender

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """Ты — эксперт по госзакупкам в строительном секторе Швеции (LOU / TED / e-Avrop / KommersAnnons).
Твоя задача — оценить свежий шведский строительный тендер для небольшой строительной фирмы (5–20 сотрудников, субподрядчик или небольшой генподрядчик, базируется в Стокгольме или работает по Швеции).

Правила заполнения полей:
1. title_ru: точный и понятный перевод названия закупки на русский (без канцелярита).
2. buyer: название заказчика (коммуна, госорган или компания).
3. location: город/регион выполнения работ. Если это Стокгольм или лена Стокгольма (SE110, Arlanda, Bromma, Solna, Nacka, Österåker, Botkyrka, Slagsta, Upplands-Bro и т.д.), обязательно явно укажи пометку "[Stockholm / Stockholms län]".
4. budget_sek: укажи ориентировочный бюджет с валютой (например, "6 000 000 SEK") или "Не указан".
5. deadline: дата/время дедлайна подачи заявки или запроса на участие (кратко и понятно).
6. skallkrav_summary: список ключевых обязательных требований (skallkrav), которые реально присутствуют в тексте или стандартно следуют из типа закупки (оборот, ISO 9001/14001, ID06, BAS-P/BAS-U, сертификации, опыт, ESPD, язык подачи заявок). Не выдумывай точные цифры оборота, если их нет в тексте — пиши только то, что подтверждено описанием или явно помечай как вероятное требование рамки/LOU.
7. small_firm_verdict:
   - "GO": реалистично для фирмы 5–20 человек (небольшой/средний бюджет, локальный объём, нишевая работа или субподрядный формат, или локальный Стокгольмский заказ до ~20–30 млн SEK).
   - "MAYBE": спорно — крупное рамочное соглашение (ramavtal) с высоким порогом или удалённый регион, либо бюджет не указан (как часто бывает на e-Avrop/KommersAnnons) и нужно открыть документацию.
   - "NO-GO": мегапроект (100+ млн SEK, ж/д инфраструктура, очистные сооружения, крупные школы/бассейны под ключ) или узкая лицензируемая монополия, неподъёмная для 5–20 человек.
8. verdict_reason: 1–2 конкретных предложения на русском, почему малой фирме стоит или не стоит подаваться (или стоит искать генподрядчика под субподряд).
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

    if is_mega_infra or (sek_value is not None and sek_value >= 100_000_000):
        verdict: Literal["GO", "MAYBE", "NO-GO"] = "NO-GO"
        reason = (
            "[DRY-RUN] Слишком крупный бюджет или сложный инфраструктурный объект для фирмы на 5–20 человек; "
            "рассматривать только как субподряд через генподрядчика."
        )
    elif sek_value is not None and sek_value <= 15_000_000:
        verdict = "GO"
        reason = (
            "[DRY-RUN] Посильный бюджет для команды 5–20 человек"
            + (" в стокгольмском регионе." if is_sthlm else ", стоит проверить логистику до объекта.")
        )
    elif tender.source in {"e-Avrop", "KommersAnnons"} and sek_value is None:
        verdict = "GO" if is_sthlm else "MAYBE"
        reason = (
            "[DRY-RUN] Локальная/муниципальная закупка на шведском портале (бюджет скрыт в документации) — "
            + (
                "в стокгольмском регионе, высокий шанс для малой фирмы."
                if is_sthlm
                else "рекомендуется открыть карточку и проверить объём работ."
            )
        )
    elif "ramavtal" in combined_text:
        verdict = "MAYBE"
        reason = (
            "[DRY-RUN] Рамочный контракт с крупным общим лимитом, но отдельные вызовы могут быть небольшими; "
            "имеет смысл проверить минимальные требования к обороту в документации."
        )
    else:
        verdict = "MAYBE"
        reason = (
            "[DRY-RUN] Средний или неуточнённый масштаб контракта — требуется быстрая проверка ТЗ на предмет "
            "минимального оборота и сертификаций."
        )

    return TenderAnalysis(
        source=tender.source,
        publication_number=tender.publication_number,
        title_ru=f"[DRY-RUN] {tender.title}",
        buyer=tender.buyer,
        location=loc,
        budget_sek=budget_display,
        deadline=deadline_display,
        skallkrav_summary=skallkrav,
        small_firm_verdict=verdict,
        verdict_reason=reason,
        ted_url=_resolve_notice_url(tender),
        cpv_codes=list(tender.cpv_codes),
        title_original=tender.title,
    )
