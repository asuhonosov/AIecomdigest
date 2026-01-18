#!/usr/bin/env python3
"""
Telegram Login Script
Создаёт сессию Telethon (tg.session) для последующего использования.
При первом запуске спросит телефон, код и 2FA (если включена).
"""

import os
import asyncio
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

# Загружаем переменные окружения
load_dotenv()

API_ID = int(os.getenv("TELEGRAM_API_ID"))
API_HASH = os.getenv("TELEGRAM_API_HASH")
SESSION_NAME = "tg"


async def main():
    """Интерактивный логин в Telegram."""
    print("=" * 50)
    print("Telegram Login")
    print("=" * 50)
    
    client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
    
    await client.connect()
    
    if await client.is_user_authorized():
        me = await client.get_me()
        print(f"\n✅ Уже авторизован как: {me.first_name} (@{me.username or 'без username'})")
        print(f"   ID: {me.id}")
        print(f"   Сессия сохранена в: {SESSION_NAME}.session")
    else:
        print("\n📱 Требуется авторизация...")
        phone = input("Введите номер телефона (с кодом страны, например +79001234567): ")
        
        await client.send_code_request(phone)
        
        code = input("Введите код из Telegram: ")
        
        try:
            await client.sign_in(phone, code)
        except SessionPasswordNeededError:
            print("\n🔐 Включена двухфакторная аутентификация")
            password = input("Введите 2FA пароль: ")
            await client.sign_in(password=password)
        
        me = await client.get_me()
        print(f"\n✅ Успешно авторизован как: {me.first_name} (@{me.username or 'без username'})")
        print(f"   ID: {me.id}")
        print(f"   Сессия сохранена в: {SESSION_NAME}.session")
    
    await client.disconnect()
    print("\n✅ Готово! Теперь можно запускать другие скрипты.")


if __name__ == "__main__":
    asyncio.run(main())
