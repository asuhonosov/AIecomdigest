#!/usr/bin/env python3
"""
Build Channel Packs
Упаковывает все посты каждого канала в текстовый пакет для анализа LLM.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Optional

import ydb
import tiktoken

from config import (
    YDB_ENDPOINT,
    YDB_DATABASE,
    YDB_SA_KEY_FILE,
    TABLE_CHANNELS,
    TABLE_POSTS_RAW,
    TABLE_CHANNEL_PACKS,
    DAYS_BACK,
    BATCH_SIZE,
    YANDEX_GPT_MAX_TOKENS,
)


# ============================================================================
# Token Estimation
# ============================================================================

def estimate_tokens(text: str) -> int:
    """Оценивает количество токенов в тексте."""
    try:
        # Используем cl100k_base как приближение
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        # Fallback: ~4 символа на токен для русского
        return len(text) // 3


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """Обрезает текст до указанного количества токенов."""
    try:
        enc = tiktoken.get_encoding("cl100k_base")
        tokens = enc.encode(text)
        if len(tokens) <= max_tokens:
            return text
        return enc.decode(tokens[:max_tokens])
    except Exception:
        # Fallback
        max_chars = max_tokens * 3
        return text[:max_chars]


# ============================================================================
# YDB Client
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
    
    def get_all_channels(self) -> list[dict]:
        """Получает все каналы."""
        def query(session):
            result = session.transaction().execute(
                f"""
                SELECT channel_id, title, username, url, participants_count, last_activity_at
                FROM {TABLE_CHANNELS}
                ORDER BY channel_id
                """,
                commit_tx=True
            )
            return [dict(row) for row in result[0].rows]
        
        return self.pool.retry_operation_sync(query)
    
    def get_channel_posts(self, channel_id: int, since: datetime, limit: int = 200) -> list[dict]:
        """Получает посты канала за период (с лимитом)."""
        def query(session):
            query_text = f"""
                DECLARE $channel_id AS Int64;
                DECLARE $since AS Timestamp;
                DECLARE $limit AS Uint64;
                
                SELECT post_id, post_url, text, published_at, views, forwards, replies
                FROM {TABLE_POSTS_RAW}
                WHERE channel_id = $channel_id AND published_at >= $since
                ORDER BY published_at DESC
                LIMIT $limit
            """
            prepared = session.prepare(query_text)
            result = session.transaction().execute(
                prepared,
                {
                    "$channel_id": channel_id,
                    "$since": since,
                    "$limit": limit,
                },
                commit_tx=True
            )
            return [dict(row) for row in result[0].rows]
        
        try:
            return self.pool.retry_operation_sync(query)
        except Exception as e:
            print(f"⚠️ Error getting posts: {e}")
            return []
    
    def create_packs_table(self):
        """Создаёт таблицу tg_channel_packs."""
        def create(session):
            session.execute_scheme(f"""
                CREATE TABLE IF NOT EXISTS {TABLE_CHANNEL_PACKS} (
                    channel_id Int64,
                    title Utf8,
                    username Utf8,
                    url Utf8,
                    pack_text Utf8,
                    posts_in_pack Int32,
                    token_estimate Int32,
                    built_at Timestamp,
                    PRIMARY KEY (channel_id)
                )
            """)
        
        self.pool.retry_operation_sync(create)
        print(f"✅ Таблица {TABLE_CHANNEL_PACKS} готова")
    
    def upsert_pack(self, pack: dict):
        """Сохраняет пакет канала."""
        def upsert(session):
            query = f"""
                DECLARE $channel_id AS Int64;
                DECLARE $title AS Utf8;
                DECLARE $username AS Utf8;
                DECLARE $url AS Utf8;
                DECLARE $pack_text AS Utf8;
                DECLARE $posts_in_pack AS Int32;
                DECLARE $token_estimate AS Int32;
                DECLARE $built_at AS Timestamp;
                
                UPSERT INTO {TABLE_CHANNEL_PACKS} (
                    channel_id, title, username, url, 
                    pack_text, posts_in_pack, token_estimate, built_at
                ) VALUES (
                    $channel_id, $title, $username, $url,
                    $pack_text, $posts_in_pack, $token_estimate, $built_at
                )
            """
            prepared = session.prepare(query)
            session.transaction().execute(
                prepared,
                {
                    "$channel_id": pack["channel_id"],
                    "$title": pack["title"] or "",
                    "$username": pack["username"] or "",
                    "$url": pack["url"] or "",
                    "$pack_text": pack["pack_text"],
                    "$posts_in_pack": pack["posts_in_pack"],
                    "$token_estimate": pack["token_estimate"],
                    "$built_at": pack["built_at"],
                },
                commit_tx=True
            )
        
        self.pool.retry_operation_sync(upsert)


# ============================================================================
# Pack Builder
# ============================================================================

def calculate_engagement(views: Optional[int], forwards: Optional[int], replies: Optional[int]) -> int:
    """Вычисляет engagement score."""
    v = views or 0
    f = forwards or 0
    r = replies or 0
    return v + 5 * f + 3 * r


def build_pack_text(channel: dict, posts: list[dict], max_tokens: int) -> tuple[str, int]:
    """
    Строит текстовый пакет для канала.
    Возвращает (pack_text, actual_token_count).
    """
    # Заголовок канала
    header = f"""Channel:
title: {channel.get('title', '')}
username: {channel.get('username', '')}
url: {channel.get('url', '')}
participants_count: {channel.get('participants_count', 'N/A')}
last_activity_at: {channel.get('last_activity_at', 'N/A')}

Posts:
"""
    
    # Собираем посты
    posts_texts = []
    for post in posts:
        engagement = calculate_engagement(
            post.get('views'),
            post.get('forwards'),
            post.get('replies')
        )
        
        pub_date = post.get('published_at')
        if pub_date:
            date_str = pub_date.strftime('%Y-%m-%d %H:%M') if hasattr(pub_date, 'strftime') else str(pub_date)[:16]
        else:
            date_str = "N/A"
        
        post_url = post.get('post_url', '')
        text = post.get('text', '') or ''
        
        # Ограничиваем длину одного поста
        if len(text) > 2000:
            text = text[:2000] + "..."
        
        post_block = f"""[{date_str}] | engagement: {engagement} | {post_url}
{text}

---
"""
        posts_texts.append(post_block)
    
    # Собираем полный текст
    full_text = header + "\n".join(posts_texts)
    
    # Проверяем токены и обрезаем если нужно
    token_count = estimate_tokens(full_text)
    
    if token_count > max_tokens:
        # Оставляем место для header (~500 токенов)
        available_for_posts = max_tokens - 500
        
        # Обрезаем посты, сохраняя заголовок
        truncated_posts = []
        current_tokens = 0
        
        for post_text in posts_texts:
            post_tokens = estimate_tokens(post_text)
            if current_tokens + post_tokens > available_for_posts:
                break
            truncated_posts.append(post_text)
            current_tokens += post_tokens
        
        full_text = header + "\n".join(truncated_posts)
        token_count = estimate_tokens(full_text)
    
    return full_text, token_count


# ============================================================================
# Main
# ============================================================================

def main():
    print("=" * 70)
    print("🔨 Build Channel Packs")
    print("=" * 70)
    
    # Настройки
    max_tokens = YANDEX_GPT_MAX_TOKENS - 1000  # Оставляем запас для промпта
    since = datetime.now(timezone.utc) - timedelta(days=DAYS_BACK)
    
    print(f"   Период: последние {DAYS_BACK} дней")
    print(f"   Макс. токенов на пакет: {max_tokens}")
    
    # Подключаемся к YDB
    client = YDBClient()
    client.connect()
    client.create_packs_table()
    
    # Получаем каналы
    print("\n📋 Загружаем каналы...")
    channels = client.get_all_channels()
    print(f"   Найдено каналов: {len(channels)}")
    
    # Строим пакеты
    print("\n" + "=" * 70)
    print("🔄 Строим пакеты")
    print("=" * 70)
    
    now = datetime.now(timezone.utc)
    stats = {
        "processed": 0,
        "with_posts": 0,
        "total_posts": 0,
        "total_tokens": 0,
    }
    
    for i, channel in enumerate(channels, 1):
        channel_id = channel["channel_id"]
        title = channel.get("title", "")[:50]
        
        print(f"\n[{i}/{len(channels)}] {title}...", end=" ")
        
        # Получаем посты
        posts = client.get_channel_posts(channel_id, since)
        
        if not posts:
            print("⏭️ нет постов")
            continue
        
        # Строим пакет
        pack_text, token_count = build_pack_text(channel, posts, max_tokens)
        
        # Сохраняем
        pack = {
            "channel_id": channel_id,
            "title": channel.get("title"),
            "username": channel.get("username"),
            "url": channel.get("url"),
            "pack_text": pack_text,
            "posts_in_pack": len(posts),
            "token_estimate": token_count,
            "built_at": now,
        }
        
        client.upsert_pack(pack)
        
        stats["processed"] += 1
        stats["with_posts"] += 1
        stats["total_posts"] += len(posts)
        stats["total_tokens"] += token_count
        
        print(f"✅ {len(posts)} постов, ~{token_count} токенов")
    
    client.disconnect()
    
    # Итоги
    print("\n" + "=" * 70)
    print("📊 ИТОГИ")
    print("=" * 70)
    print(f"   Каналов обработано: {stats['processed']}")
    print(f"   Каналов с постами: {stats['with_posts']}")
    print(f"   Всего постов: {stats['total_posts']}")
    print(f"   Всего токенов: {stats['total_tokens']:,}")
    print(f"   Средне токенов/канал: {stats['total_tokens'] // max(stats['with_posts'], 1):,}")
    print("\n✅ Пакеты построены!")


if __name__ == "__main__":
    main()
