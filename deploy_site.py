#!/usr/bin/env python3
"""
Deploy Site to Yandex Object Storage.

Загружает статический сайт из /dist в Yandex Object Storage
и настраивает его как статический веб-сайт.
"""

import os
import json
import subprocess
from pathlib import Path
from typing import Optional

import boto3
from botocore.config import Config

from config import YC_FOLDER_ID, YDB_SA_KEY_FILE

# Конфигурация
BUCKET_NAME = "aiecomdigest-site"
DIST_DIR = Path("dist")
REGION = "ru-central1"
ENDPOINT_URL = "https://storage.yandexcloud.net"

# MIME типы для файлов
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


SERVICE_ACCOUNT_ID = "ajedi5g017i64h730h1e"


def get_s3_credentials() -> tuple:
    """Создать новый статический ключ для S3."""
    print("   🔑 Создаём access key...")
    result = subprocess.run(
        [
            "yc", "iam", "access-key", "create",
            "--service-account-id", SERVICE_ACCOUNT_ID,
            "--format", "json"
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    
    key_data = json.loads(result.stdout)
    access_key = key_data["access_key"]["key_id"]
    secret_key = key_data["secret"]
    
    print(f"   ✅ Access Key: {access_key}")
    return access_key, secret_key


def get_s3_client(access_key: str, secret_key: str):
    """Создать S3 клиент для Yandex Object Storage."""
    return boto3.client(
        "s3",
        endpoint_url=ENDPOINT_URL,
        region_name=REGION,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4"),
    )


def get_content_type(file_path: Path) -> str:
    """Определить MIME тип файла."""
    suffix = file_path.suffix.lower()
    return CONTENT_TYPES.get(suffix, "application/octet-stream")


def upload_file(s3_client, file_path: Path, key: str):
    """Загрузить файл в S3."""
    content_type = get_content_type(file_path)
    
    with open(file_path, "rb") as f:
        s3_client.put_object(
            Bucket=BUCKET_NAME,
            Key=key,
            Body=f.read(),
            ContentType=content_type,
        )


def configure_website(s3_client):
    """Настроить бакет как статический веб-сайт."""
    website_config = {
        "IndexDocument": {"Suffix": "index.html"},
        "ErrorDocument": {"Key": "404.html"},
    }
    
    s3_client.put_bucket_website(
        Bucket=BUCKET_NAME,
        WebsiteConfiguration=website_config,
    )


def deploy():
    """Выполнить деплой сайта."""
    print("=" * 70)
    print("🚀 Deploy to Yandex Object Storage")
    print("=" * 70)
    print(f"   Bucket: {BUCKET_NAME}")
    print(f"   Folder: {YC_FOLDER_ID}")
    
    # Проверяем наличие dist
    if not DIST_DIR.exists():
        print(f"\n❌ Папка {DIST_DIR} не найдена!")
        print("   Сначала запустите: python export_site.py")
        return 1
    
    # Получаем credentials
    print("\n🔐 Получаем credentials...")
    try:
        access_key, secret_key = get_s3_credentials()
    except Exception as e:
        print(f"❌ Ошибка получения credentials: {e}")
        return 1
    
    # Создаём S3 клиент
    print("\n📡 Подключаемся к Object Storage...")
    s3_client = get_s3_client(access_key, secret_key)
    
    # Настраиваем веб-хостинг
    print("\n🌐 Настраиваем веб-хостинг...")
    try:
        configure_website(s3_client)
        print("   ✅ Website configuration applied")
    except Exception as e:
        print(f"   ⚠️ Не удалось настроить веб-хостинг: {e}")
    
    # Загружаем файлы
    print("\n📤 Загружаем файлы...")
    files = list(DIST_DIR.rglob("*"))
    files = [f for f in files if f.is_file()]
    
    for i, file_path in enumerate(files, 1):
        key = str(file_path.relative_to(DIST_DIR))
        print(f"   [{i}/{len(files)}] {key}")
        
        try:
            upload_file(s3_client, file_path, key)
        except Exception as e:
            print(f"      ❌ Ошибка: {e}")
    
    # Результат
    website_url = f"https://{BUCKET_NAME}.website.yandexcloud.net"
    storage_url = f"https://storage.yandexcloud.net/{BUCKET_NAME}/index.html"
    
    print("\n" + "=" * 70)
    print("✅ Деплой завершён!")
    print("=" * 70)
    print(f"""
🌐 Ваш сайт доступен по адресам:

   Website endpoint (рекомендуется):
   {website_url}

   Storage endpoint:
   {storage_url}

📝 Примечание:
   Website endpoint может заработать через 1-2 минуты после настройки.
""")
    
    return 0


if __name__ == "__main__":
    exit(deploy())
