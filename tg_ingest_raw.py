#!/usr/bin/env python3
"""
Telegram Raw Ingest Script
Забирает ВСЕ каналы и ВСЕ посты за последние N дней.
Пишет в YDB таблицы tg_channels и tg_posts_raw.

Это "source of truth" слой - без фильтрации, без классификации.
"""

import json
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional
from dataclasses import dataclass, asdict

from telethon import TelegramClient
from telethon.tl.types import Channel, Message

import ydb

from config import (
    TELEGRAM_API_ID,
    TELEGRAM_API_HASH,
    TELEGRAM_SESSION_NAME,
    YDB_ENDPOINT,
    YDB_DATABASE,
    YDB_SA_KEY_FILE,
    DAYS_BACK,
    BATCH_SIZE,
    API_DELAY,
    MAX_POSTS_PER_CHANNEL,
    TABLE_CHANNELS,
    TABLE_POSTS_RAW,
)


# ============================================================================
# Data Classes
# ============================================================================

@dataclass
class ChannelInfo:
    """Информация о канале."""
    channel_id: int
    title: str
    username: Optional[str]
    url: Optional[str]
    participants_count: Optional[int]
    first_seen_at: datetime
    last_activity_at: Optional[datetime]
    ingested_at: datetime


@dataclass
class PostInfo:
    """Информация о посте."""
    channel_id: int
    channel_title: str
    post_id: int
    post_url: Optional[str]
    text: Optional[str]
    published_at: datetime
    views: Optional[int]
    forwards: Optional[int]
    replies: Optional[int]
    raw_json: str
    ingested_at: datetime


# ============================================================================
# YDB Functions
# ============================================================================

class YDBClient:
    """Клиент для работы с YDB."""
    
    def __init__(self):
        self.driver = None
        self.pool = None
    
    def connect(self):
        """Подключение к YDB."""
        credentials = ydb.iam.ServiceAccountCredentials.from_file(YDB_SA_KEY_FILE)
        
        driver_config = ydb.DriverConfig(
            endpoint=YDB_ENDPOINT,
            database=YDB_DATABASE,
            credentials=credentials,
        )
        
        self.driver = ydb.Driver(driver_config)
        self.driver.wait(timeout=15)
        self.pool = ydb.SessionPool(self.driver)
        print("✅ Подключено к YDB")
    
    def disconnect(self):
        """Отключение от YDB."""
        if self.driver:
            self.driver.stop()
            print("✅ Отключено от YDB")
    
    def create_tables(self):
        """Создаёт таблицы если их нет."""
        
        def create_channels_table(session):
            session.execute_scheme(f"""
                CREATE TABLE IF NOT EXISTS {TABLE_CHANNELS} (
                    channel_id Int64,
                    title Utf8,
                    username Utf8,
                    url Utf8,
                    participants_count Int64,
                    first_seen_at Timestamp,
                    last_activity_at Timestamp,
                    ingested_at Timestamp,
                    PRIMARY KEY (channel_id)
                )
            """)
        
        def create_posts_table(session):
            session.execute_scheme(f"""
                CREATE TABLE IF NOT EXISTS {TABLE_POSTS_RAW} (
                    channel_id Int64,
                    post_id Int64,
                    channel_title Utf8,
                    post_url Utf8,
                    text Utf8,
                    published_at Timestamp,
                    views Int64,
                    forwards Int64,
                    replies Int64,
                    raw_json Utf8,
                    ingested_at Timestamp,
                    PRIMARY KEY (channel_id, post_id)
                )
            """)
        
        self.pool.retry_operation_sync(create_channels_table)
        print(f"✅ Таблица {TABLE_CHANNELS} готова")
        
        self.pool.retry_operation_sync(create_posts_table)
        print(f"✅ Таблица {TABLE_POSTS_RAW} готова")
    
    def upsert_channels(self, channels: list[ChannelInfo]) -> int:
        """Upsert каналов в YDB."""
        if not channels:
            return 0
        
        # Используем текущее время как fallback для пустых timestamp
        now = datetime.now(timezone.utc)
        
        def callee(session):
            rows = []
            for ch in channels:
                rows.append({
                    "channel_id": ch.channel_id,
                    "title": ch.title or "",
                    "username": ch.username or "",
                    "url": ch.url or "",
                    "participants_count": ch.participants_count or 0,
                    "first_seen_at": ch.first_seen_at or now,
                    "last_activity_at": ch.last_activity_at or now,
                    "ingested_at": ch.ingested_at or now,
                })
            
            query = f"""
                DECLARE $rows AS List<Struct<
                    channel_id: Int64,
                    title: Utf8,
                    username: Utf8,
                    url: Utf8,
                    participants_count: Int64,
                    first_seen_at: Timestamp,
                    last_activity_at: Timestamp,
                    ingested_at: Timestamp
                >>;
                
                UPSERT INTO {TABLE_CHANNELS}
                SELECT * FROM AS_TABLE($rows);
            """
            
            prepared = session.prepare(query)
            session.transaction().execute(
                prepared,
                {"$rows": rows},
                commit_tx=True,
            )
        
        self.pool.retry_operation_sync(callee)
        return len(channels)
    
    def upsert_posts(self, posts: list[PostInfo]) -> int:
        """Upsert постов в YDB."""
        if not posts:
            return 0
        
        # Используем текущее время как fallback для пустых timestamp
        now = datetime.now(timezone.utc)
        
        def callee(session):
            rows = []
            for p in posts:
                rows.append({
                    "channel_id": p.channel_id,
                    "post_id": p.post_id,
                    "channel_title": p.channel_title or "",
                    "post_url": p.post_url or "",
                    "text": (p.text or "")[:65000],  # Ограничение длины
                    "published_at": p.published_at or now,
                    "views": p.views or 0,
                    "forwards": p.forwards or 0,
                    "replies": p.replies or 0,
                    "raw_json": p.raw_json[:65000] if p.raw_json else "{}",
                    "ingested_at": p.ingested_at or now,
                })
            
            query = f"""
                DECLARE $rows AS List<Struct<
                    channel_id: Int64,
                    post_id: Int64,
                    channel_title: Utf8,
                    post_url: Utf8,
                    text: Utf8,
                    published_at: Timestamp,
                    views: Int64,
                    forwards: Int64,
                    replies: Int64,
                    raw_json: Utf8,
                    ingested_at: Timestamp
                >>;
                
                UPSERT INTO {TABLE_POSTS_RAW}
                SELECT * FROM AS_TABLE($rows);
            """
            
            prepared = session.prepare(query)
            session.transaction().execute(
                prepared,
                {"$rows": rows},
                commit_tx=True,
            )
        
        self.pool.retry_operation_sync(callee)
        return len(posts)


# ============================================================================
# Telegram Functions
# ============================================================================

def build_post_url(username: Optional[str], post_id: int) -> Optional[str]:
    """Строит URL на пост."""
    if username:
        return f"https://t.me/{username}/{post_id}"
    return None


def message_to_raw_json(message: Message) -> str:
    """Конвертирует сообщение в JSON для хранения."""
    try:
        data = {
            "id": message.id,
            "date": message.date.isoformat() if message.date else None,
            "message": message.message,
            "views": message.views,
            "forwards": message.forwards,
            "edit_date": message.edit_date.isoformat() if message.edit_date else None,
            "post_author": message.post_author,
            "grouped_id": message.grouped_id,
            "has_media": message.media is not None,
        }
        return json.dumps(data, ensure_ascii=False)
    except Exception:
        return "{}"


async def get_all_channels(client: TelegramClient) -> list[tuple]:
    """Получает все каналы из диалогов пользователя."""
    channels = []
    
    print("\n📋 Получаем список каналов...")
    
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        
        # Берём только каналы (broadcast)
        if not isinstance(entity, Channel):
            continue
        
        if not entity.broadcast:
            continue  # Это группа, не канал
        
        channels.append((dialog, entity))
    
    print(f"   Найдено каналов: {len(channels)}")
    return channels


async def fetch_channel_posts(
    client: TelegramClient,
    entity: Channel,
    since: datetime,
    max_posts: int = MAX_POSTS_PER_CHANNEL
) -> list[PostInfo]:
    """Получает посты из канала за указанный период."""
    posts = []
    now = datetime.now(timezone.utc)
    
    username = entity.username
    channel_id = entity.id
    channel_title = entity.title
    
    count = 0
    async for message in client.iter_messages(entity, limit=max_posts):
        # Проверяем дату
        if message.date and message.date < since:
            break
        
        # Получаем количество replies если есть
        replies_count = None
        if message.replies:
            replies_count = message.replies.replies
        
        post = PostInfo(
            channel_id=channel_id,
            channel_title=channel_title,
            post_id=message.id,
            post_url=build_post_url(username, message.id),
            text=message.text or message.message,
            published_at=message.date,
            views=message.views,
            forwards=message.forwards,
            replies=replies_count,
            raw_json=message_to_raw_json(message),
            ingested_at=now,
        )
        posts.append(post)
        count += 1
    
    return posts


async def get_last_message_date(client: TelegramClient, entity: Channel) -> Optional[datetime]:
    """Получает дату последнего сообщения в канале."""
    try:
        async for message in client.iter_messages(entity, limit=1):
            if message and message.date:
                return message.date
    except Exception:
        pass
    return None


# ============================================================================
# Main Ingest Function
# ============================================================================

async def ingest_all():
    """Главная функция инжеста."""
    print("=" * 70)
    print("🚀 Telegram Raw Ingest")
    print("=" * 70)
    print(f"   Период: последние {DAYS_BACK} дней")
    print(f"   Batch size: {BATCH_SIZE}")
    print(f"   Max posts per channel: {MAX_POSTS_PER_CHANNEL}")
    
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=DAYS_BACK)
    print(f"   Собираем с: {since.strftime('%Y-%m-%d %H:%M:%S')} UTC")
    
    # Подключаемся к Telegram
    print("\n📱 Подключение к Telegram...")
    client = TelegramClient(TELEGRAM_SESSION_NAME, TELEGRAM_API_ID, TELEGRAM_API_HASH)
    await client.start()
    
    me = await client.get_me()
    print(f"   Авторизован как: {me.first_name} (@{me.username or 'без username'})")
    
    # Получаем все каналы
    channel_dialogs = await get_all_channels(client)
    
    if not channel_dialogs:
        print("\n❌ Каналы не найдены!")
        await client.disconnect()
        return
    
    # Подключаемся к YDB
    print("\n💾 Подключение к YDB...")
    ydb_client = YDBClient()
    ydb_client.connect()
    ydb_client.create_tables()
    
    # Собираем информацию о каналах и постах
    print("\n" + "=" * 70)
    print("🔄 Сбор данных")
    print("=" * 70)
    
    all_channels: list[ChannelInfo] = []
    all_posts: list[PostInfo] = []
    
    stats = {
        "channels_processed": 0,
        "channels_with_posts": 0,
        "total_posts": 0,
        "errors": 0,
    }
    
    for i, (dialog, entity) in enumerate(channel_dialogs, 1):
        channel_id = entity.id
        channel_title = entity.title
        channel_username = entity.username
        
        print(f"\n[{i}/{len(channel_dialogs)}] {channel_title[:50]}")
        
        try:
            # Получаем дату последней активности
            last_activity = await get_last_message_date(client, entity)
            
            # Получаем количество участников (если доступно)
            participants_count = None
            if hasattr(entity, 'participants_count'):
                participants_count = entity.participants_count
            
            # Создаём информацию о канале
            channel_info = ChannelInfo(
                channel_id=channel_id,
                title=channel_title,
                username=channel_username,
                url=f"https://t.me/{channel_username}" if channel_username else None,
                participants_count=participants_count,
                first_seen_at=now,  # Будет перезаписано при UPSERT только если новый
                last_activity_at=last_activity,
                ingested_at=now,
            )
            all_channels.append(channel_info)
            
            # Получаем посты
            posts = await fetch_channel_posts(client, entity, since)
            
            if posts:
                all_posts.extend(posts)
                stats["channels_with_posts"] += 1
                print(f"   ✅ {len(posts)} постов")
            else:
                print(f"   ⏭️  нет постов за период")
            
            stats["channels_processed"] += 1
            stats["total_posts"] += len(posts)
            
        except Exception as e:
            print(f"   ❌ Ошибка: {e}")
            stats["errors"] += 1
        
        # Пауза между запросами
        await asyncio.sleep(API_DELAY)
    
    await client.disconnect()
    print("\n✅ Telegram: отключено")
    
    # Записываем в YDB
    print("\n" + "=" * 70)
    print("📤 Запись в YDB")
    print("=" * 70)
    
    # Записываем каналы
    print(f"\n📋 Записываем {len(all_channels)} каналов...")
    channels_written = ydb_client.upsert_channels(all_channels)
    print(f"   ✅ Записано: {channels_written}")
    
    # Записываем посты батчами
    print(f"\n📝 Записываем {len(all_posts)} постов...")
    posts_written = 0
    
    for i in range(0, len(all_posts), BATCH_SIZE):
        batch = all_posts[i:i + BATCH_SIZE]
        written = ydb_client.upsert_posts(batch)
        posts_written += written
        
        progress = min(i + BATCH_SIZE, len(all_posts))
        print(f"   Прогресс: {progress}/{len(all_posts)} ({progress * 100 // len(all_posts)}%)")
    
    print(f"   ✅ Записано постов: {posts_written}")
    
    ydb_client.disconnect()
    
    # Финальная статистика
    print("\n" + "=" * 70)
    print("📊 ИТОГИ")
    print("=" * 70)
    print(f"   Каналов обработано:    {stats['channels_processed']}")
    print(f"   Каналов с постами:     {stats['channels_with_posts']}")
    print(f"   Всего постов собрано:  {stats['total_posts']}")
    print(f"   Записано в YDB:")
    print(f"      - каналов:          {channels_written}")
    print(f"      - постов:           {posts_written}")
    print(f"   Ошибок:                {stats['errors']}")
    print("\n✅ Инжест завершён!")
    
    # Статистика по каналам
    if all_posts:
        print("\n📊 Топ-10 каналов по количеству постов:")
        channel_stats = {}
        for post in all_posts:
            channel_stats[post.channel_title] = channel_stats.get(post.channel_title, 0) + 1
        
        for channel, count in sorted(channel_stats.items(), key=lambda x: -x[1])[:10]:
            print(f"   • {channel[:40]}: {count} постов")


if __name__ == "__main__":
    asyncio.run(ingest_all())
