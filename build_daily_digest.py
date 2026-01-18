#!/usr/bin/env python3
"""
Daily Digest Builder v2.1

Создаёт дайджест с:
- AI-суммаризацией каждого поста (короткое описание для топов)
- Полным текстом для карточек
- Ранжированием по AI score + engagement
"""

import json
import math
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import ydb

from alice_client import AliceClient
from config import (
    YDB_ENDPOINT,
    YDB_DATABASE,
    YDB_SA_KEY_FILE,
    TABLE_POSTS_RAW,
    TABLE_DAILY_DIGESTS,
    API_DELAY,
)

# ============================================================================
# Конфигурация
# ============================================================================

TOP_N = 5
MAX_POSTS_TO_PROCESS = 50  # Максимум постов для AI-обработки

# Промпт для тегирования и суммаризации
PROCESS_PROMPT = """Проанализируй пост и верни JSON:
{
  "score": 0-100,
  "tags": ["тег1", "тег2"],
  "category": "product|partnership|tech|market|news|other",
  "summary": "Одно предложение, суть поста (макс 100 символов)"
}

score = важность для AI/e-commerce/fintech аудитории.
summary = краткая суть БЕЗ обрезки на полуслове.

Только JSON."""


# ============================================================================
# YDB Client
# ============================================================================

class YDBClient:
    def __init__(self):
        self.credentials = ydb.iam.ServiceAccountCredentials.from_file(YDB_SA_KEY_FILE)
        self.driver = ydb.Driver(
            ydb.DriverConfig(YDB_ENDPOINT, YDB_DATABASE, credentials=self.credentials)
        )
        self.driver.wait(timeout=15)
        self.pool = ydb.SessionPool(self.driver)
    
    def close(self):
        self.driver.stop()
    
    def get_focus_channel_ids(self) -> list[int]:
        focus_file = Path("channels_focus.json")
        if not focus_file.exists():
            return []
        with open(focus_file, "r", encoding="utf-8") as f:
            return [ch["channel_id"] for ch in json.load(f)]
    
    def get_posts_since(self, channel_ids: list[int], since: datetime, limit: int = 500) -> list[dict]:
        if not channel_ids:
            return []
        
        posts = []
        
        def fetch(session):
            ids_str = ", ".join(str(i) for i in channel_ids)
            query = f"""
                SELECT 
                    channel_id, channel_title, post_id, post_url,
                    text, published_at, views, forwards, replies
                FROM {TABLE_POSTS_RAW}
                WHERE channel_id IN ({ids_str})
                  AND published_at >= Timestamp('{since.isoformat()}')
                ORDER BY published_at DESC
                LIMIT {limit}
            """
            result = session.transaction().execute(query, commit_tx=True)
            for row in result[0].rows:
                posts.append({
                    "channel_id": row.channel_id,
                    "channel_title": row.channel_title or "",
                    "post_id": row.post_id,
                    "post_url": row.post_url or "",
                    "text": row.text or "",
                    "published_at": row.published_at,
                    "views": row.views or 0,
                    "forwards": row.forwards or 0,
                    "replies": row.replies or 0,
                })
        
        self.pool.retry_operation_sync(fetch)
        return posts
    
    def save_digest(self, digest: dict):
        def upsert(session):
            date_str = digest["date"]
            session.transaction().execute(f"""
                UPSERT INTO {TABLE_DAILY_DIGESTS} (
                    digest_date, created_at, executive_summary, 
                    channels_count, posts_count, raw_json
                ) VALUES (
                    Date('{date_str}'),
                    CurrentUtcTimestamp(),
                    '',
                    {digest.get("stats", {}).get("channels", 0)},
                    {digest.get("stats", {}).get("posts_today", 0)},
                    '{json.dumps(digest, ensure_ascii=False).replace("'", "''")}'
                )
            """, commit_tx=True)
        self.pool.retry_operation_sync(upsert)


# ============================================================================
# Post Processing
# ============================================================================

def calculate_engagement(post: dict) -> int:
    views = post.get("views", 0) or 0
    forwards = post.get("forwards", 0) or 0
    replies = post.get("replies", 0) or 0
    return views + forwards * 10 + replies * 5


def process_post_with_ai(ai: AliceClient, post: dict) -> dict:
    """Добавить AI-теги и summary к посту."""
    text = (post.get("text") or "")[:1500]
    channel = post.get("channel_title", "")
    
    prompt = f"Канал: {channel}\n\n{text}"
    
    result, response = ai.complete_json(
        prompt=prompt,
        system_prompt=PROCESS_PROMPT,
        temperature=0.1,
        max_tokens=300,
    )
    
    if result:
        post["ai_score"] = result.get("score", 50)
        post["tags"] = result.get("tags", [])
        post["category"] = result.get("category", "other")
        post["summary"] = result.get("summary", "")
    else:
        post["ai_score"] = 50
        post["tags"] = []
        post["category"] = "other"
        post["summary"] = ""
    
    return post


def calculate_final_score(post: dict) -> float:
    engagement = calculate_engagement(post)
    ai_score = post.get("ai_score", 50)
    engagement_norm = min(100, math.log10(max(1, engagement)) * 20)
    return 0.6 * ai_score + 0.4 * engagement_norm


def format_post_for_output(post: dict) -> dict:
    pub_at = post.get("published_at")
    if pub_at:
        if isinstance(pub_at, datetime):
            published = pub_at.isoformat()
        else:
            dt = datetime.fromtimestamp(pub_at / 1_000_000, tz=timezone.utc)
            published = dt.isoformat()
    else:
        published = ""
    
    return {
        "channel": post.get("channel_title", ""),
        "text": post.get("text", ""),  # Полный текст
        "summary": post.get("summary", ""),  # AI-summary для топов
        "url": post.get("post_url", ""),
        "published_at": published,
        "views": post.get("views", 0),
        "forwards": post.get("forwards", 0),
        "score": round(post.get("final_score", 0), 1),
        "tags": post.get("tags", []),
        "category": post.get("category", "other"),
    }


# ============================================================================
# Digest Builder
# ============================================================================

def build_digest(ydb_client: YDBClient, ai_client: AliceClient) -> dict:
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    
    day_ago = now - timedelta(hours=24)
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)
    
    print(f"\n📅 Дата: {today}")
    
    channel_ids = ydb_client.get_focus_channel_ids()
    print(f"📡 Focus-каналов: {len(channel_ids)}")
    
    if not channel_ids:
        return {"date": today, "top_day": [], "top_week": [], "top_month": [], "all_today": [], "stats": {}}
    
    # Загружаем посты
    print("\n📥 Загружаем посты...")
    all_posts = ydb_client.get_posts_since(channel_ids, month_ago, limit=1000)
    
    posts_day = [p for p in all_posts if p["published_at"] and p["published_at"] >= day_ago.timestamp() * 1_000_000]
    posts_week = [p for p in all_posts if p["published_at"] and p["published_at"] >= week_ago.timestamp() * 1_000_000]
    
    print(f"   За день: {len(posts_day)}, за неделю: {len(posts_week)}, за месяц: {len(all_posts)}")
    
    # AI-обработка дневных постов
    print(f"\n🤖 AI-обработка постов...")
    posts_to_process = posts_day[:MAX_POSTS_TO_PROCESS]
    
    for i, post in enumerate(posts_to_process, 1):
        print(f"   [{i}/{len(posts_to_process)}] {post['channel_title'][:30]}...", end=" ")
        process_post_with_ai(ai_client, post)
        print(f"score={post.get('ai_score', 0)}, summary: {post.get('summary', '')[:40]}...")
        time.sleep(API_DELAY)
    
    # Для остальных — fallback
    for post in all_posts:
        if "ai_score" not in post:
            post["ai_score"] = 50
            post["tags"] = []
            post["category"] = "other"
            post["summary"] = ""
    
    # Финальные scores
    for post in all_posts:
        post["final_score"] = calculate_final_score(post)
    
    # Топы
    def get_top(posts: list, n: int) -> list:
        sorted_posts = sorted(posts, key=lambda p: p.get("final_score", 0), reverse=True)
        return [format_post_for_output(p) for p in sorted_posts[:n]]
    
    digest = {
        "date": today,
        "created_at": now.isoformat(),
        "top_day": get_top(posts_day, TOP_N),
        "top_week": get_top(posts_week, TOP_N),
        "top_month": get_top(all_posts, TOP_N),
        "all_today": get_top(posts_day, 100),
        "stats": {
            "posts_today": len(posts_day),
            "posts_week": len(posts_week),
            "posts_month": len(all_posts),
            "channels": len(channel_ids),
        },
        "ai_stats": ai_client.get_stats(),
    }
    
    return digest


# ============================================================================
# Main
# ============================================================================

def main():
    print("=" * 70)
    print("📰 Daily Digest Builder v2.1")
    print("=" * 70)
    
    ydb_client = YDBClient()
    print("✅ YDB подключен")
    
    ai_client = AliceClient()
    print("✅ AI клиент готов")
    
    try:
        digest = build_digest(ydb_client, ai_client)
        
        date_str = digest["date"].replace("-", "_")
        json_file = f"daily_digest_{date_str}.json"
        
        with open(json_file, "w", encoding="utf-8") as f:
            json.dump(digest, f, ensure_ascii=False, indent=2)
        print(f"\n💾 Сохранено: {json_file}")
        
        ydb_client.save_digest(digest)
        print("💾 Сохранено в YDB")
        
        print("\n" + "=" * 70)
        print("📊 ИТОГИ")
        print("=" * 70)
        print(f"   Постов: день={digest['stats']['posts_today']}, неделя={digest['stats']['posts_week']}, месяц={digest['stats']['posts_month']}")
        
        ai_client.print_stats()
        
        if digest["top_day"]:
            print("\n🏆 ТОП-5 ЗА ДЕНЬ:")
            for i, post in enumerate(digest["top_day"], 1):
                summary = post.get("summary") or post.get("text", "")[:60] + "..."
                print(f"   {i}. [{post['score']}] {post['channel']}: {summary}")
        
        print("\n✅ Готово!")
        
    finally:
        ydb_client.close()


if __name__ == "__main__":
    main()
