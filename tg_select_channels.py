#!/usr/bin/env python3
"""
Telegram Channel Selector
Отбирает AI-релевантные каналы из подписок пользователя.

Алгоритм:
1. Получает список всех диалогов/каналов
2. Фильтрует каналы с активностью за последние 30 дней
3. Для каждого канала берёт 5 последних сообщений
4. Определяет AI-релевантность через rule-based классификатор
5. Сохраняет результат в channels_selected.json
6. Записывает в YDB таблицу sources
"""

import os
import re
import json
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional

import pytz
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.tl.types import Channel, Chat, Message

import ydb

# Загружаем переменные окружения
load_dotenv()

API_ID = int(os.getenv("TELEGRAM_API_ID"))
API_HASH = os.getenv("TELEGRAM_API_HASH")
SESSION_NAME = "tg"

# YDB Configuration
YDB_ENDPOINT = os.getenv("YDB_ENDPOINT", "grpcs://ydb.serverless.yandexcloud.net:2135")
YDB_DATABASE = os.getenv("YDB_DATABASE", "/ru-central1/b1g4sckr0f8jqvlqr1pm/etn2k0u9cplsmrr1m8t2")
YDB_SA_KEY_FILE = os.getenv("YDB_SA_KEY_FILE", "authorized_key.json")

# Настройки отбора
ACTIVITY_DAYS = 30  # Активность за последние N дней
MESSAGES_TO_CHECK = 5  # Сколько последних сообщений проверять
MIN_AI_POSTS = 1  # Минимум AI-релевантных постов для включения канала


# ============================================================================
# AI Relevance Classifier
# ============================================================================

# Ключевые слова AI/ML на английском (в lowercase)
AI_KEYWORDS_EN = {
    # Общие термины AI
    "artificial intelligence", "machine learning", "deep learning",
    "neural network", "neural networks", "llm", "llms",
    "large language model", "large language models",
    "generative ai", "gen ai", "genai",
    
    # Модели и архитектуры
    "transformer", "transformers", "gpt", "gpt-4", "gpt-5",
    "chatgpt", "chat gpt", "claude", "anthropic", "openai", "open ai",
    "gemini", "bard", "copilot", "midjourney", "dall-e", "dalle",
    "stable diffusion", "llama", "mistral", "mixtral",
    
    # Техники и концепции
    "fine-tuning", "fine tuning", "finetuning",
    "prompt engineering", "prompting", "rag",
    "retrieval augmented", "embedding", "embeddings",
    "vector database", "vector db", "vectorstore",
    "langchain", "llamaindex", "autogen",
    
    # NLP и обработка
    "nlp", "natural language processing", "text generation",
    "sentiment analysis", "named entity", "tokenization",
    "attention mechanism", "self-attention",
    
    # Computer Vision
    "computer vision", "image recognition", "object detection",
    "image generation", "text-to-image", "text to image",
    
    # Агенты и автономность
    "ai agent", "ai agents", "autonomous agent",
    "multi-agent", "multiagent", "agentic",
    
    # Инструменты и платформы
    "hugging face", "huggingface", "pytorch", "tensorflow",
    "keras", "scikit-learn", "sklearn",
    
    # Бизнес AI
    "ai startup", "ai company", "ai tool", "ai tools",
    "ai product", "ai service", "ai platform",
}

# Ключевые слова AI/ML на русском (в lowercase)
AI_KEYWORDS_RU = {
    # Общие термины
    "искусственный интеллект", "машинное обучение", "глубокое обучение",
    "нейронная сеть", "нейронные сети", "нейросеть", "нейросети",
    "большая языковая модель", "языковые модели",
    "генеративный ии", "генеративный искусственный",
    
    # Модели (транслит и русские названия)
    "чатгпт", "чат гпт", "джипити",
    
    # Концепции
    "обработка естественного языка", "компьютерное зрение",
    "генерация текста", "генерация изображений",
    "промпт", "промпты", "промптинг",
    "дообучение", "файнтюнинг",
    
    # Агенты
    "ии агент", "ии-агент", "автономный агент",
}

# Паттерны для точного поиска (regex)
AI_PATTERNS = [
    r'\bAI\b(?!\s*(спорт|sport|airline|air\s*india))',  # AI но не "AI Sports", "Air India" и т.д.
    r'\bИИ\b',  # ИИ как отдельное слово
    r'\bML\b',  # ML как отдельное слово
    r'\bGPT[-\s]?\d',  # GPT-4, GPT 5 и т.д.
    r'\bLLM[s]?\b',  # LLM, LLMs
    r'\bRAG\b',  # RAG
    r'\bNLP\b',  # NLP
]

# Слова-исключения (если они рядом с AI, это может быть ложное срабатывание)
AI_EXCLUSION_CONTEXT = {
    "adobe", "illustrator", "after effects",  # Adobe AI
    "airline", "airways", "air india",  # Авиакомпании
    "aisle",  # проход (aisle seat)
}


def normalize_text(text: str) -> str:
    """Нормализация текста для поиска."""
    if not text:
        return ""
    # Приводим к lowercase и убираем лишние пробелы
    return re.sub(r'\s+', ' ', text.lower().strip())


def check_ai_relevance(text: str) -> tuple[bool, list[str]]:
    """
    Проверяет текст на AI-релевантность.
    
    Returns:
        (is_relevant, list_of_matched_keywords)
    """
    if not text:
        return False, []
    
    normalized = normalize_text(text)
    original_lower = text.lower()
    matches = []
    
    # Проверяем контекст на исключения
    has_exclusion = any(exc in normalized for exc in AI_EXCLUSION_CONTEXT)
    
    # Проверка английских ключевых слов
    for keyword in AI_KEYWORDS_EN:
        if keyword in normalized:
            matches.append(keyword)
    
    # Проверка русских ключевых слов
    for keyword in AI_KEYWORDS_RU:
        if keyword in normalized:
            matches.append(keyword)
    
    # Проверка regex паттернов
    for pattern in AI_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            # Дополнительная проверка для "AI" - исключаем ложные срабатывания
            if "AI" in pattern and has_exclusion:
                continue
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                matches.append(f"pattern:{match.group()}")
    
    # Убираем дубликаты
    matches = list(set(matches))
    
    return len(matches) > 0, matches


def score_channel(messages_texts: list[str]) -> tuple[int, int, list[str]]:
    """
    Оценивает канал по списку текстов сообщений.
    
    Returns:
        (ai_post_count, total_posts, all_matched_keywords)
    """
    ai_count = 0
    all_keywords = []
    
    for text in messages_texts:
        is_relevant, keywords = check_ai_relevance(text)
        if is_relevant:
            ai_count += 1
            all_keywords.extend(keywords)
    
    return ai_count, len(messages_texts), list(set(all_keywords))


# ============================================================================
# YDB Functions
# ============================================================================

def get_ydb_driver():
    """Создаёт драйвер YDB с авторизацией через service account."""
    credentials = ydb.iam.ServiceAccountCredentials.from_file(YDB_SA_KEY_FILE)
    
    driver_config = ydb.DriverConfig(
        endpoint=YDB_ENDPOINT,
        database=YDB_DATABASE,
        credentials=credentials,
    )
    
    driver = ydb.Driver(driver_config)
    driver.wait(timeout=10)
    
    return driver


def create_sources_table(pool: ydb.SessionPool):
    """Создаёт таблицу sources если её нет."""
    def callee(session):
        session.execute_scheme("""
            CREATE TABLE IF NOT EXISTS sources (
                id Utf8,
                source_type Utf8,
                name Utf8,
                username Utf8,
                url Utf8,
                ai_score Int32,
                keywords Utf8,
                created_at Timestamp,
                PRIMARY KEY (id)
            )
        """)
    
    pool.retry_operation_sync(callee)
    print("✅ Таблица sources готова")


def upsert_sources(pool: ydb.SessionPool, channels: list[dict]):
    """Вставляет или обновляет источники в YDB."""
    if not channels:
        return
    
    def callee(session):
        # Подготавливаем данные для upsert
        rows = []
        for ch in channels:
            rows.append({
                "id": str(ch["id"]),
                "source_type": "telegram_channel",
                "name": ch["title"],
                "username": ch.get("username") or "",
                "url": ch.get("url") or "",
                "ai_score": ch.get("ai_posts", 0),
                "keywords": ",".join(ch.get("keywords", [])[:10]),  # Ограничиваем количество
                "created_at": datetime.now(timezone.utc),
            })
        
        # Формируем UPSERT запрос
        query = """
            DECLARE $rows AS List<Struct<
                id: Utf8,
                source_type: Utf8,
                name: Utf8,
                username: Utf8,
                url: Utf8,
                ai_score: Int32,
                keywords: Utf8,
                created_at: Timestamp
            >>;
            
            UPSERT INTO sources
            SELECT * FROM AS_TABLE($rows);
        """
        
        prepared = session.prepare(query)
        session.transaction().execute(
            prepared,
            {"$rows": rows},
            commit_tx=True,
        )
    
    pool.retry_operation_sync(callee)
    print(f"✅ Записано {len(channels)} источников в YDB")


# ============================================================================
# Telegram Functions
# ============================================================================

async def get_channel_messages(client: TelegramClient, channel, limit: int = 5) -> list[str]:
    """Получает последние сообщения из канала."""
    texts = []
    try:
        async for message in client.iter_messages(channel, limit=limit):
            if message and message.text:
                texts.append(message.text)
    except Exception as e:
        print(f"   ⚠️  Ошибка получения сообщений: {e}")
    return texts


async def get_last_message_date(client: TelegramClient, channel) -> Optional[datetime]:
    """Получает дату последнего сообщения в канале."""
    try:
        async for message in client.iter_messages(channel, limit=1):
            if message and message.date:
                return message.date
    except Exception:
        pass
    return None


async def select_channels(client: TelegramClient) -> list[dict]:
    """
    Основная функция отбора AI-каналов.
    """
    print("\n📋 Получаем список диалогов...")
    
    channels = []
    cutoff_date = datetime.now(timezone.utc) - timedelta(days=ACTIVITY_DAYS)
    
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        
        # Пропускаем личные чаты и группы, берём только каналы
        if not isinstance(entity, Channel):
            continue
        
        # Пропускаем каналы без broadcast (это супергруппы)
        if not entity.broadcast:
            continue
        
        channel_info = {
            "id": entity.id,
            "title": entity.title,
            "username": entity.username,
            "url": f"https://t.me/{entity.username}" if entity.username else None,
        }
        
        channels.append((dialog, entity, channel_info))
    
    print(f"   Найдено каналов: {len(channels)}")
    
    # Фильтруем по активности и проверяем на AI-релевантность
    print(f"\n🔍 Проверяем активность за последние {ACTIVITY_DAYS} дней и AI-релевантность...")
    
    selected = []
    
    for i, (dialog, entity, info) in enumerate(channels, 1):
        print(f"\n[{i}/{len(channels)}] {info['title'][:40]}...", end=" ")
        
        # Проверяем дату последнего сообщения
        last_date = await get_last_message_date(client, entity)
        
        if not last_date:
            print("⏭️  нет сообщений")
            continue
        
        if last_date < cutoff_date:
            print(f"⏭️  неактивен (последнее: {last_date.strftime('%Y-%m-%d')})")
            continue
        
        # Получаем последние сообщения
        messages = await get_channel_messages(client, entity, MESSAGES_TO_CHECK)
        
        if not messages:
            print("⏭️  нет текстовых сообщений")
            continue
        
        # Оцениваем AI-релевантность
        ai_posts, total, keywords = score_channel(messages)
        
        if ai_posts >= MIN_AI_POSTS:
            info["ai_posts"] = ai_posts
            info["total_checked"] = total
            info["keywords"] = keywords
            info["last_activity"] = last_date.isoformat()
            selected.append(info)
            print(f"✅ AI: {ai_posts}/{total} ({', '.join(keywords[:3])}...)")
        else:
            print(f"❌ не AI ({ai_posts}/{total})")
        
        # Небольшая пауза чтобы не нагружать API
        await asyncio.sleep(0.3)
    
    return selected


async def main():
    """Главная функция."""
    print("=" * 60)
    print("Telegram AI Channel Selector")
    print("=" * 60)
    
    # Подключаемся к Telegram
    client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
    await client.start()
    
    me = await client.get_me()
    print(f"\n👤 Авторизован как: {me.first_name} (@{me.username or 'без username'})")
    
    # Отбираем каналы
    selected_channels = await select_channels(client)
    
    await client.disconnect()
    
    print("\n" + "=" * 60)
    print(f"📊 Результат: отобрано {len(selected_channels)} AI-каналов")
    print("=" * 60)
    
    if not selected_channels:
        print("\n⚠️  Не найдено AI-релевантных каналов!")
        print("   Возможные причины:")
        print("   - Нет подписок на AI-каналы")
        print("   - Каналы неактивны более 30 дней")
        print("   - Контент не содержит AI-ключевых слов")
        return
    
    # Выводим отобранные каналы
    print("\n📋 Отобранные каналы:")
    for i, ch in enumerate(selected_channels, 1):
        username = f"@{ch['username']}" if ch.get('username') else "без username"
        print(f"   {i}. {ch['title']} ({username})")
        print(f"      AI-посты: {ch['ai_posts']}/{ch['total_checked']}, ключевые: {', '.join(ch['keywords'][:5])}")
    
    # Сохраняем в JSON
    output_file = "channels_selected.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(selected_channels, f, ensure_ascii=False, indent=2)
    print(f"\n💾 Сохранено в {output_file}")
    
    # Записываем в YDB
    print("\n📤 Записываем в YDB...")
    try:
        driver = get_ydb_driver()
        pool = ydb.SessionPool(driver)
        
        create_sources_table(pool)
        upsert_sources(pool, selected_channels)
        
        driver.stop()
        print("✅ YDB: успешно")
    except Exception as e:
        print(f"❌ Ошибка YDB: {e}")
        print("   (channels_selected.json всё равно сохранён)")
    
    print("\n✅ Готово!")


if __name__ == "__main__":
    asyncio.run(main())
