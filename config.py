#!/usr/bin/env python3
"""
Централизованная конфигурация проекта.
"""

import os
from dotenv import load_dotenv

# Загружаем переменные окружения
load_dotenv()

# ============================================================================
# Yandex Cloud Configuration
# ============================================================================

# Основная папка проекта в Yandex Cloud
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "b1gcnsnn140q2ic8n8lf")

# ============================================================================
# Telegram Configuration
# ============================================================================

TELEGRAM_API_ID = int(os.getenv("TELEGRAM_API_ID", "0"))
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH", "")
TELEGRAM_SESSION_NAME = "tg"

# ============================================================================
# YDB Configuration
# ============================================================================

YDB_ENDPOINT = os.getenv(
    "YDB_ENDPOINT", 
    "grpcs://ydb.serverless.yandexcloud.net:2135"
)
YDB_DATABASE = os.getenv(
    "YDB_DATABASE", 
    "/ru-central1/b1gqo5egofau8oig1tfs/etneu2d9kc3hfpccijq3"
)
YDB_SA_KEY_FILE = os.getenv("YDB_SA_KEY_FILE", "authorized_key (5).json")

# ============================================================================
# YandexGPT / AI Studio Configuration
# ============================================================================

# API endpoint для YandexGPT
YANDEX_GPT_ENDPOINT = os.getenv(
    "YANDEX_GPT_ENDPOINT",
    "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
)

# Модель YandexGPT (можно менять на yandexgpt-lite, yandexgpt/latest и т.д.)
YANDEX_GPT_MODEL = os.getenv("YANDEX_GPT_MODEL", "yandexgpt/latest")

# API ключ для YandexGPT (из AI Studio)
YANDEX_GPT_API_KEY = os.getenv("YANDEX_GPT_API_KEY", "")

# Цена за 1000 токенов (примерная, уточнить в документации)
YANDEX_GPT_PRICE_PER_1K = float(os.getenv("YANDEX_GPT_PRICE_PER_1K", "0.0032"))

# Максимум токенов в запросе
YANDEX_GPT_MAX_TOKENS = int(os.getenv("YANDEX_GPT_MAX_TOKENS", "8000"))

# ============================================================================
# Ingest Configuration
# ============================================================================

# За сколько дней собирать посты
DAYS_BACK = 30

# Размер батча для записи в YDB
BATCH_SIZE = 100

# Пауза между запросами к API (секунды)
API_DELAY = 0.5

# Максимум постов на канал (для защиты от слишком больших каналов)
MAX_POSTS_PER_CHANNEL = 1000

# ============================================================================
# Table Names
# ============================================================================

TABLE_CHANNELS = "tg_channels"
TABLE_POSTS_RAW = "tg_posts_raw"
TABLE_CHANNEL_PACKS = "tg_channel_packs"
TABLE_CHANNELS_SCORED = "tg_channels_scored"
TABLE_DAILY_DIGESTS = "daily_digests"

# ============================================================================
# Daily Digest Configuration
# ============================================================================

# За сколько часов брать посты для дайджеста
DIGEST_HOURS_BACK = 24

# Максимум постов на канал в дайджесте
DIGEST_MAX_POSTS_PER_CHANNEL = 50

# Максимум токенов на пакет канала
DIGEST_MAX_TOKENS_PER_PACK = 4000

# Минимум постов для включения канала в дайджест
DIGEST_MIN_POSTS = 1

# ============================================================================
# Scoring Configuration
# ============================================================================

# Минимальный score для попадания в focus list
FOCUS_MIN_SCORE = 70

# Альтернативный минимум если есть нужные теги
FOCUS_ALT_MIN_SCORE = 60

# Теги, которые снижают порог
FOCUS_PRIORITY_TAGS = [
    "payments", "agents", "checkout", "partnerships", 
    "retail", "marketplaces", "fintech", "agentic"
]