# AI Ecom Digest — Telegram Channel Analyzer

Инструменты для сбора и анализа Telegram-каналов по тематикам AI, e-commerce, payments.

## Возможности

- 🔐 Авторизация в Telegram через Telethon
- 📥 Сбор всех каналов и постов в YDB (raw ingest)
- 🤖 Оценка каналов через YandexGPT (AI Studio)
- 🎯 Автоматический отбор релевантных каналов
- 📊 Генерация focus-листов для мониторинга

## Архитектура

```
┌─────────────────┐     ┌─────────────────┐     ┌─────────────────┐
│   Telegram      │────▶│   YDB Raw       │────▶│   YandexGPT     │
│   (Telethon)    │     │   tg_channels   │     │   Scoring       │
│                 │     │   tg_posts_raw  │     │                 │
└─────────────────┘     └─────────────────┘     └─────────────────┘
                                │                       │
                                ▼                       ▼
                        ┌─────────────────┐     ┌─────────────────┐
                        │ tg_channel_packs│────▶│tg_channels_scored│
                        └─────────────────┘     └─────────────────┘
                                                        │
                                                        ▼
                                                ┌─────────────────┐
                                                │ channels_focus  │
                                                │     .json       │
                                                └─────────────────┘
```

## Предварительные требования

- Python 3.9+
- Yandex Cloud CLI (`yc`) — установлен и настроен
- Service Account Key для YDB
- API Key для YandexGPT (из AI Studio)
- Аккаунт Telegram

## Установка

```bash
# 1. Создать виртуальное окружение
python3 -m venv .venv
source .venv/bin/activate

# 2. Установить зависимости
pip install -r requirements.txt
```

## Настройка

### 1. Файл `.env`

```env
# Telegram (https://my.telegram.org/)
TELEGRAM_API_ID=your_api_id
TELEGRAM_API_HASH=your_api_hash

# YandexGPT API Key (https://console.cloud.yandex.ru/ → AI Studio)
YANDEX_GPT_API_KEY=your_api_key

# Yandex Cloud Folder ID
YC_FOLDER_ID=b1gcnsnn140q2ic8n8lf

# YDB (опционально, есть дефолты)
YDB_ENDPOINT=grpcs://ydb.serverless.yandexcloud.net:2135
YDB_DATABASE=/ru-central1/xxx/xxx
YDB_SA_KEY_FILE=authorized_key (5).json

# YandexGPT настройки (опционально)
YANDEX_GPT_MODEL=yandexgpt/latest
YANDEX_GPT_PRICE_PER_1K=0.0032
```

### 2. Получение YandexGPT API Key

1. Перейдите в [Yandex Cloud Console](https://console.cloud.yandex.ru/)
2. Выберите folder → AI Studio
3. Создайте API Key или используйте существующий
4. Скопируйте ключ в `.env`

### 3. Service Account Key

Файл `authorized_key (5).json` должен быть в корне проекта.

## Использование

### Шаг 1: Авторизация в Telegram

```bash
python tg_login.py
```

### Шаг 2: Сбор сырых данных (Raw Ingest)

```bash
python tg_ingest_raw.py
```

Результат:
- `tg_channels` — все ваши каналы
- `tg_posts_raw` — все посты за 30 дней

### Шаг 3: Упаковка постов в пакеты

```bash
python build_channel_packs.py
```

Собирает посты каждого канала в текстовый пакет для анализа LLM.

Результат:
- `tg_channel_packs` — пакеты с метаданными

### Шаг 4: Оценка через YandexGPT

```bash
python score_channels_alice.py
```

Отправляет пакеты в YandexGPT для оценки релевантности.

Результат:
- `tg_channels_scored` — оценки каналов

### Шаг 5: Финальный отбор

```bash
python select_focus_channels.py
```

Результат:
- `channels_focus.json` — полная информация
- `channels_focus_min.json` — только title + url
- Топ-30 каналов в консоли

## Структура YDB

### tg_channels
```
channel_id (PK), title, username, url, participants_count,
first_seen_at, last_activity_at, ingested_at
```

### tg_posts_raw
```
channel_id + post_id (PK), channel_title, post_url, text,
published_at, views, forwards, replies, raw_json, ingested_at
```

### tg_channel_packs
```
channel_id (PK), title, username, url, pack_text,
posts_in_pack, token_estimate, built_at
```

### tg_channels_scored
```
channel_id (PK), title, username, url,
ai_relevance, ecom_relevance, total_score,
tags, topics, rationale,
model, prompt_tokens, completion_tokens, estimated_cost_usd, scored_at
```

## Критерии отбора

Канал попадает в focus list если:
- `total_score >= 70`

ИЛИ

- `total_score >= 60` И содержит теги: payments, agents, checkout, partnerships, retail, marketplaces, fintech, agentic

## Файловая структура

```
.
├── .env                      # Конфигурация (НЕ в git!)
├── .gitignore
├── authorized_key (5).json   # YDB credentials (НЕ в git!)
├── requirements.txt
├── README.md
├── config.py                 # Централизованная конфигурация
│
├── tg_login.py              # Авторизация в Telegram
├── tg_ingest_raw.py         # Сбор сырых данных
│
├── build_channel_packs.py   # Упаковка постов
├── score_channels_alice.py  # Оценка через YandexGPT
├── select_focus_channels.py # Финальный отбор
│
├── tg.session               # Сессия Telethon (НЕ в git!)
├── channels_focus.json      # Результат: полный список
└── channels_focus_min.json  # Результат: минимальный список
```

## Troubleshooting

### "YANDEX_GPT_API_KEY не задан"
Добавьте API ключ в `.env`

### Ошибки YDB timeout
- Проверьте VPN/сеть
- Убедитесь, что `yc config list` работает

### Rate limit от YandexGPT
Скрипт автоматически делает retry с backoff

## Безопасность

⚠️ **Не добавляйте в git:**
- `.env`
- `authorized_key*.json`
- `tg.session`
- `*.session`

## Лицензия

MIT
