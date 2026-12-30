"""Configuration constants and environment loading for sweden-tender-triage."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT: Path = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")

GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", os.getenv("ADMIN_TG_ID", "")).strip()

TED_API_URL: str = "https://api.ted.europa.eu/v3/notices/search"
TED_DETAIL_URL_TEMPLATE: str = "https://ted.europa.eu/en/notice/-/detail/{publication_number}"

COUNTRY_CODE: str = "SWE"
CPV_PREFIX: str = "45*"
CPV_ROOT_CODE: str = "45000000"
NOTICE_TYPE: str = "cn-standard"
DEFAULT_LIMIT: int = 10
REQUEST_TIMEOUT_SECONDS: int = 30

OUTPUT_DIR: Path = PROJECT_ROOT / "output"
