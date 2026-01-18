#!/usr/bin/env python3
"""
Yandex Cloud Function Handler для автоматического ежедневного дайджеста.

Запускается по Timer Trigger раз в день.
Выполняет:
1. Сборку daily digest из YDB
2. Генерацию статического сайта
3. Деплой в Object Storage
"""

import json
import math
import time
import os
import logging
from datetime import datetime, timezone, timedelta
from typing import Optional
from io import StringIO

import ydb
import requests
import boto3
from botocore.config import Config

# Настраиваем логирование
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# ============================================================================
# Конфигурация (из переменных окружения)
# ============================================================================

YC_FOLDER_ID = os.environ.get("YC_FOLDER_ID", "b1gcnsnn140q2ic8n8lf")
YDB_ENDPOINT = os.environ.get("YDB_ENDPOINT", "grpcs://ydb.serverless.yandexcloud.net:2135")
YDB_DATABASE = os.environ.get("YDB_DATABASE", "/ru-central1/b1gqo5egofau8oig1tfs/etneu2d9kc3hfpccijq3")

# YandexGPT
YANDEX_GPT_ENDPOINT = os.environ.get(
    "YANDEX_GPT_ENDPOINT",
    "https://llm.api.cloud.yandex.net/foundationModels/v1/completion"
)
YANDEX_GPT_MODEL = os.environ.get("YANDEX_GPT_MODEL", "yandexgpt/latest")
YANDEX_GPT_API_KEY = os.environ.get("YANDEX_GPT_API_KEY", "")

# S3
S3_BUCKET = os.environ.get("S3_BUCKET", "aiecomdigest-site")
S3_ACCESS_KEY = os.environ.get("S3_ACCESS_KEY", "")
S3_SECRET_KEY = os.environ.get("S3_SECRET_KEY", "")

# Focus channels (JSON list of channel IDs)
FOCUS_CHANNELS_JSON = os.environ.get("FOCUS_CHANNELS", "[]")

# Таблицы
TABLE_POSTS_RAW = "tg_posts_raw"
TABLE_DAILY_DIGESTS = "daily_digests"

# Настройки digest
TOP_N = 5
MAX_POSTS_TO_PROCESS = 50
API_DELAY = 0.5


# ============================================================================
# AI Client (YandexGPT)
# ============================================================================

class AliceClient:
    """Клиент для работы с YandexGPT."""
    
    def __init__(self):
        self.api_key = YANDEX_GPT_API_KEY
        self.folder_id = YC_FOLDER_ID
        self.model = YANDEX_GPT_MODEL
        self.endpoint = YANDEX_GPT_ENDPOINT
        
        self.total_requests = 0
        self.total_tokens = 0
        self.total_cost = 0.0
        self.errors = 0
    
    def complete_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 500,
    ) -> tuple:
        """Выполнить запрос и вернуть JSON."""
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Api-Key {self.api_key}",
            "x-folder-id": self.folder_id,
        }
        
        messages = []
        if system_prompt:
            messages.append({"role": "system", "text": system_prompt})
        messages.append({"role": "user", "text": prompt})
        
        payload = {
            "modelUri": f"gpt://{self.folder_id}/{self.model}",
            "completionOptions": {
                "stream": False,
                "temperature": temperature,
                "maxTokens": str(max_tokens),
            },
            "messages": messages,
        }
        
        try:
            response = requests.post(
                self.endpoint,
                headers=headers,
                json=payload,
                timeout=60,
            )
            
            if response.status_code != 200:
                self.errors += 1
                logger.error(f"YandexGPT error: {response.status_code} - {response.text[:200]}")
                return None, None
            
            data = response.json()
            result = data.get("result", {})
            alternatives = result.get("alternatives", [])
            
            if not alternatives:
                self.errors += 1
                return None, None
            
            text = alternatives[0].get("message", {}).get("text", "")
            
            # Token info
            usage = result.get("usage", {})
            prompt_tokens = int(usage.get("inputTextTokens", len(prompt) // 3))
            completion_tokens = int(usage.get("completionTokens", len(text) // 3))
            
            self.total_requests += 1
            self.total_tokens += prompt_tokens + completion_tokens
            self.total_cost += (prompt_tokens + completion_tokens) / 1000 * 0.0032
            
            # Parse JSON from response
            import re
            json_match = re.search(r'\{[\s\S]*\}', text)
            if json_match:
                try:
                    parsed = json.loads(json_match.group())
                    return parsed, text
                except json.JSONDecodeError:
                    pass
            
            return None, text
            
        except Exception as e:
            self.errors += 1
            logger.error(f"AI request error: {e}")
            return None, None
    
    def get_stats(self) -> dict:
        return {
            "total_requests": self.total_requests,
            "total_tokens": self.total_tokens,
            "total_cost_usd": round(self.total_cost, 4),
            "errors": self.errors,
        }


# ============================================================================
# YDB Client
# ============================================================================

class YDBClient:
    """Клиент для работы с YDB."""
    
    def __init__(self):
        # Используем metadata credentials для Cloud Function
        self.credentials = ydb.iam.MetadataUrlCredentials()
        self.driver = ydb.Driver(
            ydb.DriverConfig(YDB_ENDPOINT, YDB_DATABASE, credentials=self.credentials)
        )
        self.driver.wait(timeout=15)
        self.pool = ydb.SessionPool(self.driver)
    
    def close(self):
        self.driver.stop()
    
    def get_focus_channel_ids(self) -> list:
        """Получить список focus каналов из env."""
        try:
            return json.loads(FOCUS_CHANNELS_JSON)
        except:
            return []
    
    def get_posts_since(self, channel_ids: list, since: datetime, limit: int = 500) -> list:
        """Получить посты из YDB."""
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
        """Сохранить дайджест в YDB."""
        def upsert(session):
            date_str = digest["date"]
            raw_json = json.dumps(digest, ensure_ascii=False).replace("'", "''")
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
                    '{raw_json}'
                )
            """, commit_tx=True)
        self.pool.retry_operation_sync(upsert)


# ============================================================================
# Digest Builder
# ============================================================================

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
    
    result, _ = ai.complete_json(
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
        "text": post.get("text", ""),
        "summary": post.get("summary", ""),
        "url": post.get("post_url", ""),
        "published_at": published,
        "views": post.get("views", 0),
        "forwards": post.get("forwards", 0),
        "score": round(post.get("final_score", 0), 1),
        "tags": post.get("tags", []),
        "category": post.get("category", "other"),
    }


def build_digest(ydb_client: YDBClient, ai_client: AliceClient) -> dict:
    """Построить дайджест."""
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    
    day_ago = now - timedelta(hours=24)
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)
    
    logger.info(f"Building digest for {today}")
    
    channel_ids = ydb_client.get_focus_channel_ids()
    logger.info(f"Focus channels: {len(channel_ids)}")
    
    if not channel_ids:
        return {"date": today, "top_day": [], "top_week": [], "top_month": [], "all_today": [], "stats": {}}
    
    # Загружаем посты
    logger.info("Loading posts from YDB...")
    all_posts = ydb_client.get_posts_since(channel_ids, month_ago, limit=1000)
    
    posts_day = [p for p in all_posts if p["published_at"] and p["published_at"] >= day_ago.timestamp() * 1_000_000]
    posts_week = [p for p in all_posts if p["published_at"] and p["published_at"] >= week_ago.timestamp() * 1_000_000]
    
    logger.info(f"Posts: day={len(posts_day)}, week={len(posts_week)}, month={len(all_posts)}")
    
    # AI-обработка
    logger.info("Processing posts with AI...")
    posts_to_process = posts_day[:MAX_POSTS_TO_PROCESS]
    
    for i, post in enumerate(posts_to_process, 1):
        logger.info(f"[{i}/{len(posts_to_process)}] {post['channel_title'][:30]}")
        process_post_with_ai(ai_client, post)
        time.sleep(API_DELAY)
    
    # Fallback для остальных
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
# Site Generator
# ============================================================================

INDEX_HTML = '''<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>AI Commerce Digest</title>
    <link rel="stylesheet" href="style.css">
</head>
<body>
    <div class="container">
        <header>
            <div class="brand">
                <span class="logo">⚡</span>
                <h1>AI Commerce Digest</h1>
            </div>
            <p class="date" id="date"></p>
        </header>

        <section class="news-of-the-day" id="news-of-the-day"></section>

        <div class="tops-grid">
            <section class="top-section">
                <h2>🔥 Топ за день</h2>
                <div id="top-day" class="posts-list"></div>
            </section>
            <section class="top-section">
                <h2>📈 Топ за неделю</h2>
                <div id="top-week" class="posts-list"></div>
            </section>
            <section class="top-section">
                <h2>🌟 Топ за месяц</h2>
                <div id="top-month" class="posts-list"></div>
            </section>
        </div>

        <section class="all-posts">
            <h2>📋 Все посты за сегодня</h2>
            <div id="all-today" class="posts-grid"></div>
        </section>

        <footer>
            <p>Автоматический AI-дайджест • Обновляется ежедневно</p>
        </footer>
    </div>
    <script src="app.js"></script>
</body>
</html>'''

STYLE_CSS = '''* {
    margin: 0;
    padding: 0;
    box-sizing: border-box;
}

body {
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    background: linear-gradient(135deg, #0a0a0f 0%, #1a1a2e 100%);
    color: #e8e8ed;
    min-height: 100vh;
    line-height: 1.6;
}

.container {
    max-width: 1400px;
    margin: 0 auto;
    padding: 2rem;
}

header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 2rem;
    padding-bottom: 1rem;
    border-bottom: 1px solid rgba(255,255,255,0.1);
}

.brand {
    display: flex;
    align-items: center;
    gap: 1rem;
}

.logo {
    font-size: 2rem;
}

h1 {
    font-size: 1.8rem;
    background: linear-gradient(90deg, #00ff9d, #00d4ff);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
}

.date {
    color: #9898a8;
}

.news-of-the-day {
    background: linear-gradient(135deg, rgba(0,255,157,0.1), rgba(0,212,255,0.1));
    border: 1px solid rgba(0,255,157,0.3);
    border-radius: 12px;
    padding: 1.5rem;
    margin-bottom: 2rem;
}

.news-of-the-day h3 {
    color: #00ff9d;
    margin-bottom: 0.5rem;
}

.news-of-the-day a {
    color: #00d4ff;
    text-decoration: none;
}

.tops-grid {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 1.5rem;
    margin-bottom: 2rem;
}

@media (max-width: 900px) {
    .tops-grid {
        grid-template-columns: 1fr;
    }
}

.top-section {
    background: rgba(255,255,255,0.03);
    border-radius: 12px;
    padding: 1.5rem;
    border: 1px solid rgba(255,255,255,0.08);
}

.top-section h2 {
    font-size: 1.1rem;
    margin-bottom: 1rem;
    color: #fff;
}

.posts-list {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
}

.post-item {
    padding: 0.75rem;
    background: rgba(255,255,255,0.02);
    border-radius: 8px;
    transition: background 0.2s;
}

.post-item:hover {
    background: rgba(255,255,255,0.05);
}

.post-item a {
    color: #e8e8ed;
    text-decoration: none;
    display: block;
}

.post-item .channel {
    color: #00d4ff;
    font-size: 0.85rem;
    margin-bottom: 0.25rem;
}

.post-item .summary {
    font-size: 0.9rem;
}

.post-item .score {
    display: inline-block;
    background: rgba(0,255,157,0.2);
    color: #00ff9d;
    padding: 0.15rem 0.4rem;
    border-radius: 4px;
    font-size: 0.75rem;
    margin-top: 0.5rem;
}

.all-posts h2 {
    margin-bottom: 1.5rem;
}

.posts-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(350px, 1fr));
    gap: 1.5rem;
}

.post-card {
    background: rgba(255,255,255,0.03);
    border: 1px solid rgba(255,255,255,0.08);
    border-radius: 12px;
    padding: 1.5rem;
    transition: border-color 0.2s;
}

.post-card:hover {
    border-color: rgba(0,212,255,0.3);
}

.post-card .channel {
    color: #00d4ff;
    font-size: 0.85rem;
    margin-bottom: 0.5rem;
}

.post-card .summary {
    font-size: 1rem;
    margin-bottom: 1rem;
}

.post-card .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    margin-bottom: 1rem;
}

.post-card .tag {
    background: rgba(0,212,255,0.1);
    color: #00d4ff;
    padding: 0.2rem 0.5rem;
    border-radius: 4px;
    font-size: 0.75rem;
}

.post-card .btn {
    display: inline-block;
    background: linear-gradient(90deg, #00ff9d, #00d4ff);
    color: #0a0a0f;
    padding: 0.5rem 1rem;
    border-radius: 6px;
    text-decoration: none;
    font-weight: 600;
    font-size: 0.85rem;
}

footer {
    margin-top: 3rem;
    padding-top: 1.5rem;
    border-top: 1px solid rgba(255,255,255,0.1);
    text-align: center;
    color: #9898a8;
}'''

APP_JS = '''document.addEventListener("DOMContentLoaded", async () => {
    const resp = await fetch("digest.json");
    const data = await resp.json();

    document.getElementById("date").textContent = data.date;

    // News of the day
    const newsEl = document.getElementById("news-of-the-day");
    if (data.top_day && data.top_day.length > 0) {
        const top = data.top_day[0];
        newsEl.innerHTML = `
            <h3>🔥 Новость дня</h3>
            <p><strong>${top.channel}</strong>: ${top.summary || top.text.slice(0, 150)}...</p>
            <a href="${top.url}" target="_blank">Открыть →</a>
        `;
    }

    // Render top lists
    function renderTop(containerId, posts) {
        const el = document.getElementById(containerId);
        el.innerHTML = posts.map(p => `
            <div class="post-item">
                <a href="${p.url}" target="_blank">
                    <div class="channel">${p.channel}</div>
                    <div class="summary">${p.summary || p.text.slice(0, 100)}...</div>
                    <span class="score">${p.score}</span>
                </a>
            </div>
        `).join("");
    }

    renderTop("top-day", data.top_day || []);
    renderTop("top-week", data.top_week || []);
    renderTop("top-month", data.top_month || []);

    // All posts
    const allEl = document.getElementById("all-today");
    allEl.innerHTML = (data.all_today || []).map(p => `
        <div class="post-card">
            <div class="channel">${p.channel}</div>
            <div class="summary">${p.summary || p.text.slice(0, 200)}...</div>
            <div class="tags">
                ${(p.tags || []).map(t => `<span class="tag">${t}</span>`).join("")}
            </div>
            <a class="btn" href="${p.url}" target="_blank">Открыть в Telegram</a>
        </div>
    `).join("");
});'''


def generate_site_files(digest: dict) -> dict:
    """Генерирует файлы сайта в памяти."""
    return {
        "index.html": INDEX_HTML,
        "style.css": STYLE_CSS,
        "app.js": APP_JS,
        "digest.json": json.dumps(digest, ensure_ascii=False, indent=2),
        "robots.txt": "User-agent: *\nAllow: /",
        "404.html": "<h1>404 Not Found</h1><a href='/'>Home</a>",
    }


# ============================================================================
# S3 Uploader
# ============================================================================

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def upload_to_s3(files: dict):
    """Загрузить файлы в S3."""
    if not S3_ACCESS_KEY or not S3_SECRET_KEY:
        logger.error("S3 credentials not configured")
        return False
    
    s3 = boto3.client(
        "s3",
        endpoint_url="https://storage.yandexcloud.net",
        region_name="ru-central1",
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        config=Config(signature_version="s3v4"),
    )
    
    for filename, content in files.items():
        ext = "." + filename.split(".")[-1] if "." in filename else ""
        content_type = CONTENT_TYPES.get(ext, "application/octet-stream")
        
        if isinstance(content, str):
            content = content.encode("utf-8")
        
        try:
            s3.put_object(
                Bucket=S3_BUCKET,
                Key=filename,
                Body=content,
                ContentType=content_type,
            )
            logger.info(f"Uploaded: {filename}")
        except Exception as e:
            logger.error(f"Failed to upload {filename}: {e}")
            return False
    
    # Configure website
    try:
        s3.put_bucket_website(
            Bucket=S3_BUCKET,
            WebsiteConfiguration={
                "IndexDocument": {"Suffix": "index.html"},
                "ErrorDocument": {"Key": "404.html"},
            }
        )
    except Exception as e:
        logger.warning(f"Could not configure website: {e}")
    
    return True


# ============================================================================
# Handler (Entry Point)
# ============================================================================

def handler(event, context):
    """
    Yandex Cloud Function entry point.
    
    Args:
        event: Trigger event data
        context: Function context
    
    Returns:
        dict with statusCode and body
    """
    logger.info("=" * 60)
    logger.info("Starting daily digest generation")
    logger.info("=" * 60)
    
    try:
        # 1. Initialize clients
        logger.info("Initializing YDB client...")
        ydb_client = YDBClient()
        
        logger.info("Initializing AI client...")
        ai_client = AliceClient()
        
        # 2. Build digest
        logger.info("Building digest...")
        digest = build_digest(ydb_client, ai_client)
        
        # 3. Save to YDB
        logger.info("Saving to YDB...")
        ydb_client.save_digest(digest)
        
        # 4. Generate site files
        logger.info("Generating site files...")
        files = generate_site_files(digest)
        
        # 5. Upload to S3
        logger.info("Uploading to S3...")
        upload_success = upload_to_s3(files)
        
        # 6. Cleanup
        ydb_client.close()
        
        # 7. Result
        result = {
            "date": digest["date"],
            "posts_today": digest["stats"]["posts_today"],
            "ai_stats": digest["ai_stats"],
            "upload_success": upload_success,
            "url": f"https://{S3_BUCKET}.website.yandexcloud.net",
        }
        
        logger.info("=" * 60)
        logger.info(f"Digest completed: {result}")
        logger.info("=" * 60)
        
        return {
            "statusCode": 200,
            "body": json.dumps(result, ensure_ascii=False),
        }
        
    except Exception as e:
        logger.error(f"Error: {e}", exc_info=True)
        return {
            "statusCode": 500,
            "body": json.dumps({"error": str(e)}),
        }
