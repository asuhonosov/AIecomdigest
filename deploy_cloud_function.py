#!/usr/bin/env python3
"""
Деплой Cloud Function в Yandex Cloud.

Этот скрипт:
1. Упаковывает код функции в ZIP
2. Создаёт/обновляет функцию в Yandex Cloud
3. Создаёт Timer Trigger для ежедневного запуска
"""

import json
import subprocess
import os
import shutil
import tempfile
from pathlib import Path
from datetime import datetime

from config import YC_FOLDER_ID

# ============================================================================
# Конфигурация
# ============================================================================

FUNCTION_NAME = "aiecomdigest-daily"
TRIGGER_NAME = "aiecomdigest-daily-trigger"
SERVICE_ACCOUNT_ID = "ajedi5g017i64h730h1e"

# Время запуска (UTC): 6:00 утра = 9:00 МСК
# Формат Yandex Cloud: минуты часы день_месяца месяц день_недели год
CRON_EXPRESSION = "0 6 * * ? *"

# Пути
CLOUD_FUNCTION_DIR = Path("cloud_function")
ZIP_FILE = Path("function.zip")


# ============================================================================
# Функции
# ============================================================================

def run_yc(*args, capture=True) -> str:
    """Выполнить команду yc."""
    cmd = ["yc"] + list(args) + ["--folder-id", YC_FOLDER_ID]
    print(f"   $ {' '.join(cmd)}")
    
    if capture:
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"   ❌ Error: {result.stderr}")
            raise Exception(result.stderr)
        return result.stdout
    else:
        subprocess.run(cmd, check=True)
        return ""


def get_focus_channel_ids() -> list:
    """Получить список ID каналов из channels_focus.json."""
    focus_file = Path("channels_focus.json")
    if not focus_file.exists():
        print("   ⚠️ channels_focus.json не найден")
        return []
    
    with open(focus_file, "r", encoding="utf-8") as f:
        channels = json.load(f)
    
    return [ch["channel_id"] for ch in channels]


def get_s3_credentials() -> tuple:
    """Получить S3 credentials из файла или создать новый."""
    # Проверяем, есть ли сохранённый ключ
    key_file = Path("s3_key.json")
    if key_file.exists():
        try:
            with open(key_file, "r") as f:
                key_data = json.load(f)
            access_key = key_data["access_key"]["key_id"]
            secret_key = key_data["secret"]
            if secret_key and not secret_key.startswith("YCX"):  # Not masked
                print(f"   ✅ Используем ключ из s3_key.json: {access_key}")
                return access_key, secret_key
        except:
            pass
    
    # Создаём новый ключ
    print("   🔑 Создаём новый access key...")
    result = subprocess.run(
        ["yc", "iam", "access-key", "create",
         "--service-account-id", SERVICE_ACCOUNT_ID,
         "--folder-id", YC_FOLDER_ID,
         "--format", "json"],
        capture_output=True, text=True, check=True
    )
    
    key_data = json.loads(result.stdout)
    access_key = key_data["access_key"]["key_id"]
    secret_key = key_data["secret"]
    
    print(f"   ✅ Access Key: {access_key}")
    print(f"   ✅ Secret Key: {secret_key[:10]}...")
    
    # Сохраняем для повторного использования
    with open("s3_key.json", "w") as f:
        json.dump(key_data, f, indent=2)
    print("   💾 Сохранено в s3_key.json")
    
    return access_key, secret_key


def get_yandex_gpt_api_key() -> str:
    """Получить API ключ для YandexGPT."""
    from dotenv import load_dotenv
    load_dotenv()
    
    api_key = os.environ.get("YANDEX_GPT_API_KEY", "")
    if not api_key:
        print("   ⚠️ YANDEX_GPT_API_KEY не найден в .env")
    return api_key


def create_zip():
    """Создать ZIP-архив с кодом функции."""
    print("\n📦 Создаём ZIP-архив...")
    
    if ZIP_FILE.exists():
        ZIP_FILE.unlink()
    
    # Создаём временную директорию для сборки
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        
        # Копируем handler.py
        shutil.copy(CLOUD_FUNCTION_DIR / "handler.py", tmp_path / "handler.py")
        
        # Копируем requirements.txt
        shutil.copy(CLOUD_FUNCTION_DIR / "requirements.txt", tmp_path / "requirements.txt")
        
        # Создаём ZIP
        shutil.make_archive("function", "zip", tmp_path)
    
    print(f"   ✅ Создан: {ZIP_FILE} ({ZIP_FILE.stat().st_size:,} bytes)")


def create_or_update_function(env_vars: dict):
    """Создать или обновить функцию."""
    print("\n🚀 Создаём/обновляем функцию...")
    
    # Проверяем, существует ли функция
    try:
        result = run_yc("serverless", "function", "get", "--name", FUNCTION_NAME, "--format", "json")
        function_data = json.loads(result)
        function_id = function_data["id"]
        print(f"   ℹ️ Функция существует: {function_id}")
        exists = True
    except:
        print("   ℹ️ Функция не найдена, создаём новую...")
        exists = False
    
    if not exists:
        # Создаём функцию
        result = run_yc(
            "serverless", "function", "create",
            "--name", FUNCTION_NAME,
            "--format", "json"
        )
        function_data = json.loads(result)
        function_id = function_data["id"]
        print(f"   ✅ Функция создана: {function_id}")
    
    # Создаём версию функции
    print("\n📤 Загружаем код функции...")
    
    # Формируем команду с отдельными --environment для каждой переменной
    cmd = [
        "yc", "serverless", "function", "version", "create",
        "--function-name", FUNCTION_NAME,
        "--runtime", "python312",
        "--entrypoint", "handler.handler",
        "--memory", "512m",
        "--execution-timeout", "600s",
        "--source-path", str(ZIP_FILE),
        "--service-account-id", SERVICE_ACCOUNT_ID,
        "--folder-id", YC_FOLDER_ID,
        "--format", "json"
    ]
    
    # Добавляем переменные окружения по одной
    for key, value in env_vars.items():
        cmd.extend(["--environment", f"{key}={value}"])
    
    print(f"   $ yc serverless function version create ...")
    result = subprocess.run(cmd, capture_output=True, text=True)
    
    if result.returncode != 0:
        print(f"   ❌ Error: {result.stderr}")
        raise Exception(result.stderr)
    
    version_data = json.loads(result.stdout)
    version_id = version_data["id"]
    print(f"   ✅ Версия создана: {version_id}")
    
    return function_id


def create_timer_trigger(function_id: str):
    """Создать Timer Trigger для ежедневного запуска."""
    print("\n⏰ Создаём Timer Trigger...")
    
    # Проверяем, существует ли триггер
    try:
        result = run_yc("serverless", "trigger", "get", "--name", TRIGGER_NAME, "--format", "json")
        trigger_data = json.loads(result)
        trigger_id = trigger_data["id"]
        print(f"   ℹ️ Триггер существует: {trigger_id}")
        
        # Удаляем старый триггер
        print("   🗑️ Удаляем старый триггер...")
        run_yc("serverless", "trigger", "delete", "--name", TRIGGER_NAME)
    except:
        pass
    
    # Создаём новый триггер
    cmd = [
        "yc", "serverless", "trigger", "create", "timer",
        "--name", TRIGGER_NAME,
        "--cron-expression", CRON_EXPRESSION,
        "--invoke-function-name", FUNCTION_NAME,
        "--invoke-function-service-account-id", SERVICE_ACCOUNT_ID,
        "--folder-id", YC_FOLDER_ID,
        "--format", "json"
    ]
    
    print(f"   $ {' '.join(cmd[:10])}...")
    result = subprocess.run(cmd, capture_output=True, text=True)
    
    if result.returncode != 0:
        print(f"   ❌ Error: {result.stderr}")
        raise Exception(result.stderr)
    
    trigger_data = json.loads(result.stdout)
    trigger_id = trigger_data["id"]
    print(f"   ✅ Триггер создан: {trigger_id}")
    print(f"   📅 Расписание: {CRON_EXPRESSION} (UTC)")


def test_function():
    """Протестировать функцию."""
    print("\n🧪 Тестируем функцию...")
    
    result = run_yc(
        "serverless", "function", "invoke",
        "--name", FUNCTION_NAME,
        "--format", "json"
    )
    
    print("   ✅ Функция выполнена!")
    print(f"   Результат: {result[:500]}...")


# ============================================================================
# Main
# ============================================================================

def main():
    print("=" * 70)
    print("🚀 Deploy Cloud Function to Yandex Cloud")
    print("=" * 70)
    print(f"   Folder ID: {YC_FOLDER_ID}")
    print(f"   Function: {FUNCTION_NAME}")
    print(f"   Trigger: {TRIGGER_NAME}")
    print(f"   Schedule: {CRON_EXPRESSION} (UTC)")
    
    # 1. Получаем данные
    print("\n📋 Собираем конфигурацию...")
    
    channel_ids = get_focus_channel_ids()
    print(f"   Каналов: {len(channel_ids)}")
    
    s3_access_key, s3_secret_key = get_s3_credentials()
    yandex_gpt_key = get_yandex_gpt_api_key()
    
    # Переменные окружения для функции
    # FOCUS_CHANNELS - компактный JSON без пробелов
    channels_json = json.dumps(channel_ids, separators=(',', ':'))
    
    env_vars = {
        "YC_FOLDER_ID": YC_FOLDER_ID,
        "YDB_ENDPOINT": "grpcs://ydb.serverless.yandexcloud.net:2135",
        "YDB_DATABASE": "/ru-central1/b1gqo5egofau8oig1tfs/etneu2d9kc3hfpccijq3",
        "YANDEX_GPT_API_KEY": yandex_gpt_key,
        "YANDEX_GPT_MODEL": "yandexgpt/latest",
        "S3_BUCKET": "aiecomdigest-site",
        "S3_ACCESS_KEY": s3_access_key,
        "S3_SECRET_KEY": s3_secret_key or "REPLACE_WITH_SECRET",
        "FOCUS_CHANNELS": channels_json,
    }
    
    # 2. Создаём ZIP
    create_zip()
    
    # 3. Деплоим функцию
    function_id = create_or_update_function(env_vars)
    
    # 4. Создаём триггер
    create_timer_trigger(function_id)
    
    # 5. Результат
    print("\n" + "=" * 70)
    print("✅ Деплой завершён!")
    print("=" * 70)
    print(f"""
🎉 Ваша Cloud Function настроена и будет запускаться ежедневно!

📋 Детали:
   Function: {FUNCTION_NAME}
   Trigger: {TRIGGER_NAME}
   Schedule: {CRON_EXPRESSION} (UTC) = 09:00 MSK

🌐 После каждого запуска сайт обновится:
   https://aiecomdigest-site.website.yandexcloud.net

🧪 Протестировать вручную:
   yc serverless function invoke --name {FUNCTION_NAME}

📊 Посмотреть логи:
   yc log read --group-name /serverless/functions/{FUNCTION_NAME}

⚠️ Важно:
   Если S3_SECRET_KEY показывает "REPLACE_WITH_SECRET", 
   обновите его через консоль Yandex Cloud:
   https://console.cloud.yandex.ru/folders/{YC_FOLDER_ID}/functions
""")
    
    # Опционально: тестовый запуск
    try:
        response = input("\n🧪 Запустить тестовый вызов функции? (y/n): ")
        if response.lower() == "y":
            test_function()
    except:
        pass


if __name__ == "__main__":
    main()
