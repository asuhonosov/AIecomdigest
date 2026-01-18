#!/usr/bin/env python3
"""
Централизованный клиент для работы с YandexGPT (Alice AI).
Используется всеми скриптами проекта для AI-вызовов.
"""

import json
import re
import time
import requests
from dataclasses import dataclass
from typing import Optional
from config import (
    YC_FOLDER_ID,
    YANDEX_GPT_ENDPOINT,
    YANDEX_GPT_MODEL,
    YANDEX_GPT_API_KEY,
    YANDEX_GPT_PRICE_PER_1K,
    YANDEX_GPT_MAX_TOKENS,
)


@dataclass
class AIResponse:
    """Результат AI-вызова."""
    success: bool
    text: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    raw_response: Optional[dict] = None
    error: Optional[str] = None


class AliceClient:
    """Клиент для работы с YandexGPT."""
    
    def __init__(
        self,
        api_key: str = YANDEX_GPT_API_KEY,
        folder_id: str = YC_FOLDER_ID,
        model: str = YANDEX_GPT_MODEL,
        max_tokens: int = YANDEX_GPT_MAX_TOKENS,
        price_per_1k: float = YANDEX_GPT_PRICE_PER_1K,
    ):
        self.api_key = api_key
        self.folder_id = folder_id
        self.model = model
        self.max_tokens = max_tokens
        self.price_per_1k = price_per_1k
        self.endpoint = YANDEX_GPT_ENDPOINT
        
        # Статистика
        self.total_requests = 0
        self.total_tokens = 0
        self.total_cost = 0.0
        self.errors = 0
    
    def _estimate_tokens(self, text: str) -> int:
        """Грубая оценка токенов (4 символа ≈ 1 токен для русского)."""
        return len(text) // 3
    
    def _calculate_cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        """Расчёт стоимости запроса."""
        total = prompt_tokens + completion_tokens
        return (total / 1000) * self.price_per_1k
    
    def complete(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        retries: int = 2,
        retry_delay: float = 2.0,
    ) -> AIResponse:
        """
        Выполнить completion запрос к YandexGPT.
        
        Args:
            prompt: Пользовательский промпт
            system_prompt: Системный промпт (опционально)
            temperature: Температура генерации (0-1)
            max_tokens: Максимум токенов в ответе
            retries: Количество повторных попыток при ошибке
            retry_delay: Задержка между попытками (секунды)
        
        Returns:
            AIResponse с результатом
        """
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
        
        last_error = None
        
        for attempt in range(retries + 1):
            try:
                response = requests.post(
                    self.endpoint,
                    headers=headers,
                    json=payload,
                    timeout=120,
                )
                
                if response.status_code == 429:
                    # Rate limit - ждём дольше
                    if attempt < retries:
                        time.sleep(retry_delay * (attempt + 2))
                        continue
                    return AIResponse(
                        success=False,
                        text="",
                        prompt_tokens=0,
                        completion_tokens=0,
                        total_tokens=0,
                        cost_usd=0.0,
                        error="Rate limit exceeded",
                    )
                
                if response.status_code != 200:
                    last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                    if attempt < retries:
                        time.sleep(retry_delay)
                        continue
                    self.errors += 1
                    return AIResponse(
                        success=False,
                        text="",
                        prompt_tokens=0,
                        completion_tokens=0,
                        total_tokens=0,
                        cost_usd=0.0,
                        error=last_error,
                    )
                
                data = response.json()
                
                # Извлекаем текст ответа
                result = data.get("result", {})
                alternatives = result.get("alternatives", [])
                if not alternatives:
                    last_error = "No alternatives in response"
                    if attempt < retries:
                        time.sleep(retry_delay)
                        continue
                    self.errors += 1
                    return AIResponse(
                        success=False,
                        text="",
                        prompt_tokens=0,
                        completion_tokens=0,
                        total_tokens=0,
                        cost_usd=0.0,
                        raw_response=data,
                        error=last_error,
                    )
                
                text = alternatives[0].get("message", {}).get("text", "")
                
                # Извлекаем информацию о токенах
                usage = result.get("usage", {})
                prompt_tokens = int(usage.get("inputTextTokens", 0))
                completion_tokens = int(usage.get("completionTokens", 0))
                
                # Если токены не вернулись - оцениваем
                if prompt_tokens == 0:
                    prompt_tokens = self._estimate_tokens(prompt)
                    if system_prompt:
                        prompt_tokens += self._estimate_tokens(system_prompt)
                if completion_tokens == 0:
                    completion_tokens = self._estimate_tokens(text)
                
                total_tokens = prompt_tokens + completion_tokens
                cost = self._calculate_cost(prompt_tokens, completion_tokens)
                
                # Обновляем статистику
                self.total_requests += 1
                self.total_tokens += total_tokens
                self.total_cost += cost
                
                return AIResponse(
                    success=True,
                    text=text,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    cost_usd=cost,
                    raw_response=data,
                )
                
            except requests.exceptions.Timeout:
                last_error = "Request timeout"
                if attempt < retries:
                    time.sleep(retry_delay)
                    continue
            except requests.exceptions.RequestException as e:
                last_error = f"Request error: {str(e)}"
                if attempt < retries:
                    time.sleep(retry_delay)
                    continue
            except Exception as e:
                last_error = f"Unexpected error: {str(e)}"
                if attempt < retries:
                    time.sleep(retry_delay)
                    continue
        
        self.errors += 1
        return AIResponse(
            success=False,
            text="",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            cost_usd=0.0,
            error=last_error,
        )
    
    def complete_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 2000,
        retries: int = 2,
    ) -> tuple[Optional[dict], AIResponse]:
        """
        Выполнить запрос и распарсить JSON из ответа.
        
        Returns:
            Tuple[parsed_json или None, AIResponse]
        """
        response = self.complete(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            retries=retries,
        )
        
        if not response.success:
            return None, response
        
        # Пытаемся извлечь JSON из ответа
        text = response.text
        
        # Ищем JSON в тексте
        json_match = re.search(r'\{[\s\S]*\}', text)
        if json_match:
            try:
                parsed = json.loads(json_match.group())
                return parsed, response
            except json.JSONDecodeError:
                pass
        
        # Пробуем распарсить весь текст
        try:
            # Убираем markdown code blocks
            clean_text = re.sub(r'```json?\s*', '', text)
            clean_text = re.sub(r'```\s*', '', clean_text)
            parsed = json.loads(clean_text.strip())
            return parsed, response
        except json.JSONDecodeError:
            pass
        
        return None, response
    
    def get_stats(self) -> dict:
        """Получить статистику использования."""
        return {
            "total_requests": self.total_requests,
            "total_tokens": self.total_tokens,
            "total_cost_usd": round(self.total_cost, 4),
            "errors": self.errors,
        }
    
    def print_stats(self):
        """Вывести статистику в консоль."""
        stats = self.get_stats()
        print(f"\n📊 AI Stats:")
        print(f"   Запросов: {stats['total_requests']}")
        print(f"   Токенов: {stats['total_tokens']}")
        print(f"   Стоимость: ${stats['total_cost_usd']:.4f}")
        if stats['errors'] > 0:
            print(f"   ⚠️ Ошибок: {stats['errors']}")


# Глобальный экземпляр для удобства
_client: Optional[AliceClient] = None


def get_client() -> AliceClient:
    """Получить глобальный экземпляр клиента."""
    global _client
    if _client is None:
        _client = AliceClient()
    return _client
