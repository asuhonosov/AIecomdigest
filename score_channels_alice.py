#!/usr/bin/env python3
"""
Score Channels with YandexGPT
Прогоняет каналы через YandexGPT для оценки релевантности.
"""

import json
import time
import re
from datetime import datetime, timezone
from typing import Optional

import requests
import ydb

from config import (
    YDB_ENDPOINT,
    YDB_DATABASE,
    YDB_SA_KEY_FILE,
    YC_FOLDER_ID,
    TABLE_CHANNEL_PACKS,
    TABLE_CHANNELS_SCORED,
    YANDEX_GPT_ENDPOINT,
    YANDEX_GPT_MODEL,
    YANDEX_GPT_API_KEY,
    YANDEX_GPT_PRICE_PER_1K,
    API_DELAY,
)


# ============================================================================
# Prompts
# ============================================================================

SYSTEM_PROMPT = """Ты — аналитик рынка AI и e-commerce. Твоя задача — оценить релевантность Telegram-канала для мониторинга ключевых тем.

Оценивай по следующим критериям:
- AI в e-commerce и retail
- AI агенты и agentic commerce
- Payments / checkout / fintech
- Партнерские запуски и рыночные сигналы
- Продуктовые и технологические новости в сфере AI

Отвечай СТРОГО в формате JSON без дополнительного текста:
{
  "ai_relevance": <0-100>,
  "ecom_relevance": <0-100>,
  "total_score": <0-100>,
  "tags": ["tag1", "tag2"],
  "topics": ["topic1", "topic2"],
  "rationale": "1-2 предложения объяснения"
}

Где:
- ai_relevance: насколько канал про AI (0-100)
- ecom_relevance: насколько канал про e-commerce/payments/retail (0-100)
- total_score: общая релевантность = round(0.55*ai_relevance + 0.45*ecom_relevance)
- tags: ключевые теги (payments, agents, checkout, partnerships, retail, marketplaces, fintech, agentic, ml, llm, product, news)
- topics: основные темы канала
- rationale: краткое объяснение оценки"""

USER_PROMPT_TEMPLATE = """Оцени этот Telegram-канал:

{pack_text}

Верни только JSON."""


# ============================================================================
# YandexGPT Client
# ============================================================================

class YandexGPTClient:
    """Клиент для YandexGPT API."""
    
    def __init__(self, api_key: str, folder_id: str):
        self.api_key = api_key
        self.folder_id = folder_id
        self.endpoint = YANDEX_GPT_ENDPOINT
        self.model_uri = f"gpt://{folder_id}/{YANDEX_GPT_MODEL}"
    
    def complete(self, system_prompt: str, user_prompt: str, max_tokens: int = 1000) -> dict:
        """
        Вызывает YandexGPT API.
        Возвращает dict с result, prompt_tokens, completion_tokens.
        """
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Api-Key {self.api_key}",
            "x-folder-id": self.folder_id,
        }
        
        payload = {
            "modelUri": self.model_uri,
            "completionOptions": {
                "stream": False,
                "temperature": 0.3,
                "maxTokens": str(max_tokens),
            },
            "messages": [
                {"role": "system", "text": system_prompt},
                {"role": "user", "text": user_prompt},
            ]
        }
        
        response = requests.post(
            self.endpoint,
            headers=headers,
            json=payload,
            timeout=60
        )
        
        if response.status_code == 429:
            raise RateLimitError("Rate limit exceeded")
        
        response.raise_for_status()
        
        data = response.json()
        
        # Извлекаем результат
        result_text = ""
        if "result" in data:
            alternatives = data["result"].get("alternatives", [])
            if alternatives:
                result_text = alternatives[0].get("message", {}).get("text", "")
        
        # Извлекаем usage
        usage = data.get("result", {}).get("usage", {})
        prompt_tokens = int(usage.get("inputTextTokens", 0))
        completion_tokens = int(usage.get("completionTokens", 0))
        
        return {
            "result": result_text,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }


class RateLimitError(Exception):
    pass


# ============================================================================
# JSON Parser
# ============================================================================

def parse_llm_response(text: str) -> Optional[dict]:
    """Парсит JSON из ответа LLM."""
    # Пытаемся найти JSON в тексте
    text = text.strip()
    
    # Убираем markdown code blocks
    if text.startswith("```"):
        lines = text.split("\n")
        # Убираем первую и последнюю строку с ```
        lines = [l for l in lines if not l.strip().startswith("```")]
        text = "\n".join(lines)
    
    # Ищем JSON объект
    match = re.search(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass
    
    # Прямой парсинг
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def validate_score(data: dict) -> dict:
    """Валидирует и нормализует score данные."""
    result = {
        "ai_relevance": max(0, min(100, int(data.get("ai_relevance", 0)))),
        "ecom_relevance": max(0, min(100, int(data.get("ecom_relevance", 0)))),
        "total_score": 0,
        "tags": data.get("tags", []) if isinstance(data.get("tags"), list) else [],
        "topics": data.get("topics", []) if isinstance(data.get("topics"), list) else [],
        "rationale": str(data.get("rationale", ""))[:500],
    }
    
    # Пересчитываем total_score
    result["total_score"] = round(0.55 * result["ai_relevance"] + 0.45 * result["ecom_relevance"])
    
    return result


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
    
    def get_channel_packs(self) -> list[dict]:
        """Получает все пакеты каналов."""
        def query(session):
            result = session.transaction().execute(
                f"""
                SELECT channel_id, title, username, url, pack_text, posts_in_pack, token_estimate
                FROM {TABLE_CHANNEL_PACKS}
                ORDER BY channel_id
                """,
                commit_tx=True
            )
            return [dict(row) for row in result[0].rows]
        
        return self.pool.retry_operation_sync(query)
    
    def get_scored_channels(self) -> set[int]:
        """Получает ID уже оцененных каналов."""
        def query(session):
            result = session.transaction().execute(
                f"SELECT channel_id FROM {TABLE_CHANNELS_SCORED}",
                commit_tx=True
            )
            return {row.channel_id for row in result[0].rows}
        
        try:
            return self.pool.retry_operation_sync(query)
        except Exception:
            return set()
    
    def create_scored_table(self):
        """Создаёт таблицу tg_channels_scored."""
        def create(session):
            session.execute_scheme(f"""
                CREATE TABLE IF NOT EXISTS {TABLE_CHANNELS_SCORED} (
                    channel_id Int64,
                    title Utf8,
                    username Utf8,
                    url Utf8,
                    ai_relevance Int32,
                    ecom_relevance Int32,
                    total_score Int32,
                    tags Utf8,
                    topics Utf8,
                    rationale Utf8,
                    model Utf8,
                    prompt_tokens Int32,
                    completion_tokens Int32,
                    estimated_cost_usd Double,
                    scored_at Timestamp,
                    PRIMARY KEY (channel_id)
                )
            """)
        
        self.pool.retry_operation_sync(create)
        print(f"✅ Таблица {TABLE_CHANNELS_SCORED} готова")
    
    def upsert_score(self, score: dict):
        """Сохраняет оценку канала."""
        def upsert(session):
            query = f"""
                DECLARE $channel_id AS Int64;
                DECLARE $title AS Utf8;
                DECLARE $username AS Utf8;
                DECLARE $url AS Utf8;
                DECLARE $ai_relevance AS Int32;
                DECLARE $ecom_relevance AS Int32;
                DECLARE $total_score AS Int32;
                DECLARE $tags AS Utf8;
                DECLARE $topics AS Utf8;
                DECLARE $rationale AS Utf8;
                DECLARE $model AS Utf8;
                DECLARE $prompt_tokens AS Int32;
                DECLARE $completion_tokens AS Int32;
                DECLARE $estimated_cost_usd AS Double;
                DECLARE $scored_at AS Timestamp;
                
                UPSERT INTO {TABLE_CHANNELS_SCORED} (
                    channel_id, title, username, url,
                    ai_relevance, ecom_relevance, total_score,
                    tags, topics, rationale,
                    model, prompt_tokens, completion_tokens, estimated_cost_usd, scored_at
                ) VALUES (
                    $channel_id, $title, $username, $url,
                    $ai_relevance, $ecom_relevance, $total_score,
                    $tags, $topics, $rationale,
                    $model, $prompt_tokens, $completion_tokens, $estimated_cost_usd, $scored_at
                )
            """
            prepared = session.prepare(query)
            session.transaction().execute(
                prepared,
                {
                    "$channel_id": score["channel_id"],
                    "$title": score["title"] or "",
                    "$username": score["username"] or "",
                    "$url": score["url"] or "",
                    "$ai_relevance": score["ai_relevance"],
                    "$ecom_relevance": score["ecom_relevance"],
                    "$total_score": score["total_score"],
                    "$tags": json.dumps(score["tags"], ensure_ascii=False),
                    "$topics": json.dumps(score["topics"], ensure_ascii=False),
                    "$rationale": score["rationale"],
                    "$model": score["model"],
                    "$prompt_tokens": score["prompt_tokens"],
                    "$completion_tokens": score["completion_tokens"],
                    "$estimated_cost_usd": score["estimated_cost_usd"],
                    "$scored_at": score["scored_at"],
                },
                commit_tx=True
            )
        
        self.pool.retry_operation_sync(upsert)


# ============================================================================
# Main
# ============================================================================

def main():
    print("=" * 70)
    print("🤖 Score Channels with YandexGPT")
    print("=" * 70)
    
    # Проверяем API ключ
    if not YANDEX_GPT_API_KEY:
        print("\n❌ YANDEX_GPT_API_KEY не задан!")
        print("   Добавьте в .env: YANDEX_GPT_API_KEY=ваш_ключ")
        print("   Получить ключ: https://console.cloud.yandex.ru/")
        return
    
    print(f"   Model: {YANDEX_GPT_MODEL}")
    print(f"   Folder: {YC_FOLDER_ID}")
    
    # Подключаемся
    ydb_client = YDBClient()
    ydb_client.connect()
    ydb_client.create_scored_table()
    
    gpt_client = YandexGPTClient(YANDEX_GPT_API_KEY, YC_FOLDER_ID)
    
    # Загружаем пакеты
    print("\n📋 Загружаем пакеты каналов...")
    packs = ydb_client.get_channel_packs()
    print(f"   Найдено пакетов: {len(packs)}")
    
    # Получаем уже оцененные
    scored_ids = ydb_client.get_scored_channels()
    print(f"   Уже оценено: {len(scored_ids)}")
    
    # Фильтруем
    to_score = [p for p in packs if p["channel_id"] not in scored_ids]
    print(f"   К оценке: {len(to_score)}")
    
    if not to_score:
        print("\n✅ Все каналы уже оценены!")
        ydb_client.disconnect()
        return
    
    # Оцениваем
    print("\n" + "=" * 70)
    print("🔄 Оценка каналов")
    print("=" * 70)
    
    now = datetime.now(timezone.utc)
    stats = {
        "processed": 0,
        "errors": 0,
        "total_tokens": 0,
        "total_cost": 0.0,
    }
    
    for i, pack in enumerate(to_score, 1):
        channel_id = pack["channel_id"]
        title = (pack.get("title") or "")[:40]
        
        print(f"\n[{i}/{len(to_score)}] {title}...", end=" ")
        
        # Формируем промпт
        pack_text = pack.get("pack_text", "")
        
        # Ограничиваем размер пакета для промпта
        if len(pack_text) > 15000:
            pack_text = pack_text[:15000] + "\n...[truncated]"
        
        user_prompt = USER_PROMPT_TEMPLATE.format(pack_text=pack_text)
        
        # Вызываем LLM с retry
        max_retries = 3
        result = None
        
        for attempt in range(max_retries):
            try:
                response = gpt_client.complete(SYSTEM_PROMPT, user_prompt)
                
                parsed = parse_llm_response(response["result"])
                
                if parsed:
                    result = validate_score(parsed)
                    result["prompt_tokens"] = response["prompt_tokens"]
                    result["completion_tokens"] = response["completion_tokens"]
                    break
                else:
                    # Retry с более жёстким промптом
                    if attempt < max_retries - 1:
                        print("⚠️ retry...", end=" ")
                        user_prompt = user_prompt + "\n\nВАЖНО: верни ТОЛЬКО валидный JSON, без текста до или после."
                        time.sleep(2)
                
            except RateLimitError:
                print("⏳ rate limit...", end=" ")
                time.sleep(10)
            except Exception as e:
                print(f"❌ {str(e)[:30]}...", end=" ")
                if attempt < max_retries - 1:
                    time.sleep(5)
        
        if result:
            # Считаем стоимость
            total_tokens = result["prompt_tokens"] + result["completion_tokens"]
            cost = (total_tokens / 1000) * YANDEX_GPT_PRICE_PER_1K
            
            # Сохраняем
            score_record = {
                "channel_id": channel_id,
                "title": pack.get("title"),
                "username": pack.get("username"),
                "url": pack.get("url"),
                "ai_relevance": result["ai_relevance"],
                "ecom_relevance": result["ecom_relevance"],
                "total_score": result["total_score"],
                "tags": result["tags"],
                "topics": result["topics"],
                "rationale": result["rationale"],
                "model": YANDEX_GPT_MODEL,
                "prompt_tokens": result["prompt_tokens"],
                "completion_tokens": result["completion_tokens"],
                "estimated_cost_usd": cost,
                "scored_at": now,
            }
            
            ydb_client.upsert_score(score_record)
            
            stats["processed"] += 1
            stats["total_tokens"] += total_tokens
            stats["total_cost"] += cost
            
            print(f"✅ score={result['total_score']} | {total_tokens} tok | ${cost:.4f}")
        else:
            stats["errors"] += 1
            print("❌ не удалось оценить")
        
        # Пауза между запросами
        time.sleep(API_DELAY)
    
    ydb_client.disconnect()
    
    # Итоги
    print("\n" + "=" * 70)
    print("📊 ИТОГИ")
    print("=" * 70)
    print(f"   Оценено каналов: {stats['processed']}")
    print(f"   Ошибок: {stats['errors']}")
    print(f"   Всего токенов: {stats['total_tokens']:,}")
    print(f"   Общая стоимость: ${stats['total_cost']:.4f}")
    print("\n✅ Оценка завершена!")


if __name__ == "__main__":
    main()
