#!/usr/bin/env python3
"""
Select Focus Channels
Отбирает финальный список каналов для мониторинга.
"""

import json
from datetime import datetime, timezone

import ydb

from config import (
    YDB_ENDPOINT,
    YDB_DATABASE,
    YDB_SA_KEY_FILE,
    TABLE_CHANNELS,
    TABLE_CHANNELS_SCORED,
    FOCUS_MIN_SCORE,
    FOCUS_ALT_MIN_SCORE,
    FOCUS_PRIORITY_TAGS,
)


# ============================================================================
# YDB Client
# ============================================================================

class YDBClient:
    """Клиент для работы с YDB."""
    
    def __init__(self):
        self.driver = None
        self.pool = None
    
    def connect(self):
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
        if self.driver:
            self.driver.stop()
    
    def get_scored_channels(self) -> list[dict]:
        """Получает все оцененные каналы."""
        def query(session):
            result = session.transaction().execute(
                f"""
                SELECT 
                    channel_id, title, username, url,
                    ai_relevance, ecom_relevance, total_score,
                    tags, topics, rationale
                FROM {TABLE_CHANNELS_SCORED}
                ORDER BY total_score DESC
                """,
                commit_tx=True
            )
            return [dict(row) for row in result[0].rows]
        
        return self.pool.retry_operation_sync(query)
    
    def get_channel_activity(self) -> dict[int, datetime]:
        """Получает last_activity_at для каналов."""
        def query(session):
            result = session.transaction().execute(
                f"SELECT channel_id, last_activity_at FROM {TABLE_CHANNELS}",
                commit_tx=True
            )
            return {row.channel_id: row.last_activity_at for row in result[0].rows}
        
        return self.pool.retry_operation_sync(query)


# ============================================================================
# Selection Logic
# ============================================================================

def has_priority_tag(tags_json: str, priority_tags: list[str]) -> bool:
    """Проверяет наличие приоритетных тегов."""
    try:
        tags = json.loads(tags_json) if tags_json else []
        tags_lower = [t.lower() for t in tags]
        return any(pt.lower() in tags_lower for pt in priority_tags)
    except Exception:
        return False


def select_focus_channels(scored_channels: list[dict], activity_map: dict[int, datetime]) -> list[dict]:
    """
    Отбирает каналы по критериям:
    - total_score >= FOCUS_MIN_SCORE
    ИЛИ
    - total_score >= FOCUS_ALT_MIN_SCORE И есть приоритетные теги
    """
    selected = []
    
    for ch in scored_channels:
        score = ch.get("total_score", 0)
        tags_json = ch.get("tags", "[]")
        
        # Проверяем основной критерий
        if score >= FOCUS_MIN_SCORE:
            reason = f"score >= {FOCUS_MIN_SCORE}"
        elif score >= FOCUS_ALT_MIN_SCORE and has_priority_tag(tags_json, FOCUS_PRIORITY_TAGS):
            reason = f"score >= {FOCUS_ALT_MIN_SCORE} + priority tags"
        else:
            continue
        
        # Добавляем активность
        channel_id = ch["channel_id"]
        last_activity = activity_map.get(channel_id)
        
        # Конвертируем в строку если это datetime
        if last_activity and hasattr(last_activity, 'isoformat'):
            last_activity_str = last_activity.isoformat()
        elif last_activity:
            last_activity_str = str(last_activity)
        else:
            last_activity_str = None
        
        # Парсим tags и topics
        try:
            tags = json.loads(tags_json) if tags_json else []
        except Exception:
            tags = []
        
        try:
            topics = json.loads(ch.get("topics", "[]")) if ch.get("topics") else []
        except Exception:
            topics = []
        
        selected.append({
            "channel_id": channel_id,
            "title": ch.get("title", ""),
            "username": ch.get("username", ""),
            "url": ch.get("url", ""),
            "total_score": score,
            "ai_relevance": ch.get("ai_relevance", 0),
            "ecom_relevance": ch.get("ecom_relevance", 0),
            "tags": tags,
            "topics": topics,
            "rationale": ch.get("rationale", ""),
            "last_activity_at": last_activity_str,
            "selection_reason": reason,
        })
    
    # Сортируем: total_score desc, last_activity desc
    selected.sort(key=lambda x: (
        -x["total_score"],
        x["last_activity_at"] or "",
    ), reverse=True)
    
    return selected


# ============================================================================
# Output
# ============================================================================

def save_full_json(channels: list[dict], filename: str):
    """Сохраняет полную информацию о каналах."""
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(channels, f, ensure_ascii=False, indent=2)
    print(f"💾 Сохранено: {filename} ({len(channels)} каналов)")


def save_minimal_json(channels: list[dict], filename: str):
    """Сохраняет минимальную информацию (title + url)."""
    minimal = [
        {"title": ch["title"], "url": ch["url"]}
        for ch in channels
    ]
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(minimal, f, ensure_ascii=False, indent=2)
    print(f"💾 Сохранено: {filename} ({len(minimal)} каналов)")


def print_top_channels(channels: list[dict], top_n: int = 30):
    """Выводит топ каналов в консоль."""
    print(f"\n🏆 ТОП-{top_n} каналов для мониторинга:")
    print("-" * 80)
    
    for i, ch in enumerate(channels[:top_n], 1):
        title = ch["title"][:35] if ch["title"] else "N/A"
        username = f"@{ch['username']}" if ch.get("username") else ""
        score = ch["total_score"]
        ai = ch["ai_relevance"]
        ecom = ch["ecom_relevance"]
        tags = ", ".join(ch["tags"][:3]) if ch["tags"] else "-"
        
        print(f"{i:2}. [{score:3}] {title:35} {username:20}")
        print(f"        AI:{ai:3} | Ecom:{ecom:3} | Tags: {tags}")
    
    print("-" * 80)


# ============================================================================
# Main
# ============================================================================

def main():
    print("=" * 70)
    print("🎯 Select Focus Channels")
    print("=" * 70)
    print(f"   Мин. score: {FOCUS_MIN_SCORE}")
    print(f"   Альт. score с тегами: {FOCUS_ALT_MIN_SCORE}")
    print(f"   Приоритетные теги: {', '.join(FOCUS_PRIORITY_TAGS)}")
    
    # Подключаемся
    client = YDBClient()
    client.connect()
    
    # Загружаем данные
    print("\n📋 Загружаем оценки каналов...")
    scored = client.get_scored_channels()
    print(f"   Всего оценено: {len(scored)}")
    
    print("\n📋 Загружаем активность каналов...")
    activity = client.get_channel_activity()
    print(f"   Данные активности: {len(activity)}")
    
    client.disconnect()
    
    # Отбираем
    print("\n🔍 Применяем фильтры...")
    focus = select_focus_channels(scored, activity)
    print(f"   Отобрано каналов: {len(focus)}")
    
    if not focus:
        print("\n⚠️ Не найдено подходящих каналов!")
        print("   Возможно, нужно снизить порог score или расширить теги.")
        return
    
    # Сохраняем
    print("\n💾 Сохраняем результаты...")
    save_full_json(focus, "channels_focus.json")
    save_minimal_json(focus, "channels_focus_min.json")
    
    # Выводим топ
    print_top_channels(focus, 30)
    
    # Статистика
    print("\n📊 Статистика:")
    avg_score = sum(ch["total_score"] for ch in focus) / len(focus)
    avg_ai = sum(ch["ai_relevance"] for ch in focus) / len(focus)
    avg_ecom = sum(ch["ecom_relevance"] for ch in focus) / len(focus)
    
    print(f"   Всего focus каналов: {len(focus)}")
    print(f"   Средний total_score: {avg_score:.1f}")
    print(f"   Средний AI relevance: {avg_ai:.1f}")
    print(f"   Средний Ecom relevance: {avg_ecom:.1f}")
    
    # Распределение по тегам
    tag_counts = {}
    for ch in focus:
        for tag in ch["tags"]:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    
    if tag_counts:
        print("\n   Топ тегов:")
        for tag, count in sorted(tag_counts.items(), key=lambda x: -x[1])[:10]:
            print(f"      {tag}: {count}")
    
    print("\n✅ Готово!")


if __name__ == "__main__":
    main()
