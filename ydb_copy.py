#!/usr/bin/env python3
"""
Копирование данных между YDB базами.
"""

import ydb
from datetime import datetime, timezone

# Источник (старая база)
SRC_ENDPOINT = "grpcs://ydb.serverless.yandexcloud.net:2135"
SRC_DATABASE = "/ru-central1/b1gqo5egofau8oig1tfs/etnr7j2v3j6id4qvcue3"
SRC_KEY_FILE = "authorized_key.json"

# Назначение (новая база в папке b1gcnsnn140q2ic8n8lf)
DST_ENDPOINT = "grpcs://ydb.serverless.yandexcloud.net:2135"
DST_DATABASE = "/ru-central1/b1gqo5egofau8oig1tfs/etneu2d9kc3hfpccijq3"
DST_KEY_FILE = "authorized_key (5).json"

BATCH_SIZE = 100


def get_driver(endpoint, database, key_file):
    credentials = ydb.iam.ServiceAccountCredentials.from_file(key_file)
    driver = ydb.Driver(ydb.DriverConfig(endpoint, database, credentials=credentials))
    driver.wait(timeout=15)
    return driver


def create_tables(pool):
    """Создаёт таблицы в целевой базе."""
    def create_channels(session):
        session.execute_scheme("""
            CREATE TABLE IF NOT EXISTS tg_channels (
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
    
    def create_posts(session):
        session.execute_scheme("""
            CREATE TABLE IF NOT EXISTS tg_posts_raw (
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
    
    pool.retry_operation_sync(create_channels)
    print("✅ Таблица tg_channels создана")
    pool.retry_operation_sync(create_posts)
    print("✅ Таблица tg_posts_raw создана")


def copy_channels(src_pool, dst_pool):
    """Копирует каналы."""
    print("\n📋 Копируем каналы...")
    
    # Читаем из источника
    def read_channels(session):
        result = session.transaction().execute(
            "SELECT * FROM tg_channels",
            commit_tx=True
        )
        return list(result[0].rows)
    
    channels = src_pool.retry_operation_sync(read_channels)
    print(f"   Прочитано: {len(channels)}")
    
    if not channels:
        return 0
    
    # Пишем в назначение
    def write_channels(session):
        rows = []
        for ch in channels:
            rows.append({
                "channel_id": ch.channel_id,
                "title": ch.title or "",
                "username": ch.username or "",
                "url": ch.url or "",
                "participants_count": ch.participants_count or 0,
                "first_seen_at": ch.first_seen_at or datetime.now(timezone.utc),
                "last_activity_at": ch.last_activity_at or datetime.now(timezone.utc),
                "ingested_at": ch.ingested_at or datetime.now(timezone.utc),
            })
        
        query = """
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
            
            UPSERT INTO tg_channels
            SELECT * FROM AS_TABLE($rows);
        """
        prepared = session.prepare(query)
        session.transaction().execute(prepared, {"$rows": rows}, commit_tx=True)
    
    dst_pool.retry_operation_sync(write_channels)
    print(f"   ✅ Записано: {len(channels)}")
    return len(channels)


def copy_posts(src_pool, dst_pool):
    """Копирует посты батчами."""
    print("\n📝 Копируем посты...")
    
    # Сначала получаем количество
    def count_posts(session):
        result = session.transaction().execute(
            "SELECT COUNT(*) as cnt FROM tg_posts_raw",
            commit_tx=True
        )
        return result[0].rows[0].cnt
    
    total = src_pool.retry_operation_sync(count_posts)
    print(f"   Всего постов: {total}")
    
    if total == 0:
        return 0
    
    # Читаем и пишем батчами
    offset = 0
    written = 0
    
    while offset < total:
        # Читаем батч
        def read_batch(session, off=offset):
            result = session.transaction().execute(
                f"SELECT * FROM tg_posts_raw ORDER BY channel_id, post_id LIMIT {BATCH_SIZE} OFFSET {off}",
                commit_tx=True
            )
            return list(result[0].rows)
        
        posts = src_pool.retry_operation_sync(read_batch)
        
        if not posts:
            break
        
        # Пишем батч
        def write_batch(session):
            rows = []
            for p in posts:
                rows.append({
                    "channel_id": p.channel_id,
                    "post_id": p.post_id,
                    "channel_title": p.channel_title or "",
                    "post_url": p.post_url or "",
                    "text": (p.text or "")[:65000],
                    "published_at": p.published_at or datetime.now(timezone.utc),
                    "views": p.views or 0,
                    "forwards": p.forwards or 0,
                    "replies": p.replies or 0,
                    "raw_json": (p.raw_json or "{}")[:65000],
                    "ingested_at": p.ingested_at or datetime.now(timezone.utc),
                })
            
            query = """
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
                
                UPSERT INTO tg_posts_raw
                SELECT * FROM AS_TABLE($rows);
            """
            prepared = session.prepare(query)
            session.transaction().execute(prepared, {"$rows": rows}, commit_tx=True)
        
        dst_pool.retry_operation_sync(write_batch)
        
        written += len(posts)
        offset += BATCH_SIZE
        print(f"   Прогресс: {written}/{total} ({written * 100 // total}%)")
    
    print(f"   ✅ Записано: {written}")
    return written


def main():
    print("=" * 60)
    print("🔄 Копирование данных между YDB базами")
    print("=" * 60)
    print(f"\n📤 Источник: {SRC_DATABASE}")
    print(f"📥 Назначение: {DST_DATABASE}")
    
    # Подключаемся к источнику
    print("\n🔌 Подключение к источнику...")
    src_driver = get_driver(SRC_ENDPOINT, SRC_DATABASE, SRC_KEY_FILE)
    src_pool = ydb.SessionPool(src_driver)
    print("   ✅ Подключено")
    
    # Подключаемся к назначению
    print("\n🔌 Подключение к назначению...")
    dst_driver = get_driver(DST_ENDPOINT, DST_DATABASE, DST_KEY_FILE)
    dst_pool = ydb.SessionPool(dst_driver)
    print("   ✅ Подключено")
    
    # Создаём таблицы в назначении
    print("\n📊 Создание таблиц...")
    create_tables(dst_pool)
    
    # Копируем данные
    channels = copy_channels(src_pool, dst_pool)
    posts = copy_posts(src_pool, dst_pool)
    
    # Закрываем соединения
    src_driver.stop()
    dst_driver.stop()
    
    print("\n" + "=" * 60)
    print("✅ Копирование завершено!")
    print("=" * 60)
    print(f"   Каналов: {channels}")
    print(f"   Постов: {posts}")


if __name__ == "__main__":
    main()
