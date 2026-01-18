#!/usr/bin/env python3
"""
Telegram Posts Fetcher
Забирает посты за последние 24 часа из отобранных AI-каналов и сохраняет в YDB.

Использование:
1. Сначала запустите tg_select_channels.py для создания channels_selected.json
2. Затем запускайте этот скрипт для сбора постов
"""

import os
import re
import json
import hashlib
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urljoin

import pytz
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.tl.types import MessageEntityUrl, MessageEntityTextUrl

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

# Настройки сбора
FETCH_HOURS = 24  # За сколько часов собирать посты
CHANNELS_FILE = "channels_selected.json"


# ============================================================================
# Helper Functions
# ============================================================================

def compute_hash(text: str, source_id: str, external_id: str) -> str:
    """Вычисляет хеш для дедупликации."""
    content = f"{source_id}:{external_id}:{text}"
    return hashlib.sha256(content.encode()).hexdigest()[:32]


def extract_urls_from_message(message) -> list[str]:
    """Извлекает все URL из сообщения."""
    urls = []
    
    if not message:
        return urls
    
    # URL из entities
    if message.entities:
        for entity in message.entities:
            if isinstance(entity, MessageEntityUrl):
                # URL прямо в тексте
                url = message.text[entity.offset:entity.offset + entity.length]
                urls.append(url)
            elif isinstance(entity, MessageEntityTextUrl):
                # URL скрыт за текстом
                urls.append(entity.url)
    
    # URL из текста через regex (backup)
    if message.text:
        url_pattern = r'https?://[^\s<>"{}|\\^`\[\]]+'
        found = re.findall(url_pattern, message.text)
        for url in found:
            if url not in urls:
                urls.append(url)
    
    return urls


def build_post_url(channel_username: str, message_id: int) -> Optional[str]:
    """Строит URL на пост в Telegram."""
    if channel_username:
        return f"https://t.me/{channel_username}/{message_id}"
    return None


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


def create_items_table(pool: ydb.SessionPool):
    """Создаёт таблицу items если её нет."""
    def callee(session):
        session.execute_scheme("""
            CREATE TABLE IF NOT EXISTS items (
                id Utf8,
                source_type Utf8,
                source_name Utf8,
                external_id Utf8,
                published_at Timestamp,
                text Utf8,
                url_list Utf8,
                hash Utf8,
                ingested_at Timestamp,
                PRIMARY KEY (id)
            )
        """)
    
    pool.retry_operation_sync(callee)
    print("✅ Таблица items готова")


def upsert_items(pool: ydb.SessionPool, items: list[dict]) -> int:
    """Вставляет или обновляет посты в YDB."""
    if not items:
        return 0
    
    inserted = 0
    
    def callee(session):
        nonlocal inserted
        
        # Подготавливаем данные для upsert
        rows = []
        for item in items:
            rows.append({
                "id": item["id"],
                "source_type": item["source_type"],
                "source_name": item["source_name"],
                "external_id": item["external_id"],
                "published_at": item["published_at"],
                "text": item["text"][:65000] if item["text"] else "",  # Ограничиваем длину
                "url_list": json.dumps(item["url_list"], ensure_ascii=False),
                "hash": item["hash"],
                "ingested_at": item["ingested_at"],
            })
        
        # Формируем UPSERT запрос
        query = """
            DECLARE $rows AS List<Struct<
                id: Utf8,
                source_type: Utf8,
                source_name: Utf8,
                external_id: Utf8,
                published_at: Timestamp,
                text: Utf8,
                url_list: Utf8,
                hash: Utf8,
                ingested_at: Timestamp
            >>;
            
            UPSERT INTO items
            SELECT * FROM AS_TABLE($rows);
        """
        
        prepared = session.prepare(query)
        session.transaction().execute(
            prepared,
            {"$rows": rows},
            commit_tx=True,
        )
        inserted = len(rows)
    
    pool.retry_operation_sync(callee)
    return inserted


# ============================================================================
# Telegram Functions
# ============================================================================

async def fetch_channel_posts(
    client: TelegramClient,
    channel_id: int,
    channel_title: str,
    channel_username: Optional[str],
    since: datetime
) -> list[dict]:
    """Получает посты из канала за указанный период."""
    posts = []
    now = datetime.now(timezone.utc)
    
    try:
        entity = await client.get_entity(channel_id)
        
        async for message in client.iter_messages(entity, limit=100):
            # Проверяем дату
            if message.date < since:
                break
            
            # Пропускаем сообщения без текста
            if not message.text:
                continue
            
            # Извлекаем URL
            urls = extract_urls_from_message(message)
            
            # Строим URL на пост
            post_url = build_post_url(channel_username, message.id)
            if post_url and post_url not in urls:
                urls.insert(0, post_url)
            
            # Формируем ID
            item_id = f"tg_{channel_id}_{message.id}"
            
            # Вычисляем хеш
            content_hash = compute_hash(
                message.text,
                str(channel_id),
                str(message.id)
            )
            
            post = {
                "id": item_id,
                "source_type": "telegram_channel",
                "source_name": channel_title,
                "external_id": str(message.id),
                "published_at": message.date,
                "text": message.text,
                "url_list": urls,
                "hash": content_hash,
                "ingested_at": now,
            }
            
            posts.append(post)
            
    except Exception as e:
        print(f"   ⚠️  Ошибка: {e}")
    
    return posts


async def main():
    """Главная функция."""
    print("=" * 60)
    print("Telegram Posts Fetcher")
    print("=" * 60)
    
    # Проверяем наличие файла с каналами
    if not os.path.exists(CHANNELS_FILE):
        print(f"\n❌ Файл {CHANNELS_FILE} не найден!")
        print("   Сначала запустите: python tg_select_channels.py")
        return
    
    # Загружаем список каналов
    with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
        channels = json.load(f)
    
    if not channels:
        print("\n❌ Список каналов пуст!")
        return
    
    print(f"\n📋 Загружено каналов: {len(channels)}")
    
    # Вычисляем время отсечки
    since = datetime.now(timezone.utc) - timedelta(hours=FETCH_HOURS)
    print(f"⏰ Собираем посты с: {since.strftime('%Y-%m-%d %H:%M:%S')} UTC")
    
    # Подключаемся к Telegram
    client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
    await client.start()
    
    me = await client.get_me()
    print(f"\n👤 Авторизован как: {me.first_name} (@{me.username or 'без username'})")
    
    # Собираем посты из всех каналов
    print(f"\n🔄 Собираем посты за последние {FETCH_HOURS} часов...\n")
    
    all_posts = []
    
    for i, channel in enumerate(channels, 1):
        channel_id = channel["id"]
        channel_title = channel["title"]
        channel_username = channel.get("username")
        
        print(f"[{i}/{len(channels)}] {channel_title[:40]}...", end=" ")
        
        posts = await fetch_channel_posts(
            client,
            channel_id,
            channel_title,
            channel_username,
            since
        )
        
        print(f"📝 {len(posts)} постов")
        all_posts.extend(posts)
        
        # Небольшая пауза
        await asyncio.sleep(0.3)
    
    await client.disconnect()
    
    print("\n" + "=" * 60)
    print(f"📊 Всего собрано: {len(all_posts)} постов")
    print("=" * 60)
    
    if not all_posts:
        print("\n⚠️  Нет новых постов за указанный период")
        return
    
    # Записываем в YDB
    print("\n📤 Записываем в YDB...")
    try:
        driver = get_ydb_driver()
        pool = ydb.SessionPool(driver)
        
        create_items_table(pool)
        
        # Записываем батчами по 100 записей
        batch_size = 100
        total_inserted = 0
        
        for i in range(0, len(all_posts), batch_size):
            batch = all_posts[i:i + batch_size]
            inserted = upsert_items(pool, batch)
            total_inserted += inserted
            print(f"   Записано: {total_inserted}/{len(all_posts)}")
        
        driver.stop()
        print(f"\n✅ YDB: записано {total_inserted} постов")
        
    except Exception as e:
        print(f"\n❌ Ошибка YDB: {e}")
        
        # Сохраняем в JSON как backup
        backup_file = f"posts_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        
        # Конвертируем datetime в строки для JSON
        for post in all_posts:
            post["published_at"] = post["published_at"].isoformat()
            post["ingested_at"] = post["ingested_at"].isoformat()
        
        with open(backup_file, "w", encoding="utf-8") as f:
            json.dump(all_posts, f, ensure_ascii=False, indent=2)
        
        print(f"   Посты сохранены в backup: {backup_file}")
    
    # Выводим статистику по каналам
    print("\n📊 Статистика по каналам:")
    stats = {}
    for post in all_posts:
        source = post["source_name"]
        stats[source] = stats.get(source, 0) + 1
    
    for source, count in sorted(stats.items(), key=lambda x: -x[1]):
        print(f"   • {source}: {count} постов")
    
    print("\n✅ Готово!")


if __name__ == "__main__":
    asyncio.run(main())
