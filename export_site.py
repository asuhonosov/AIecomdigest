#!/usr/bin/env python3
"""
Export Site — генерация статического сайта для деплоя.

Берёт последний daily digest и генерирует готовый статический сайт
в папку /dist, готовый к деплою на:
- Yandex Object Storage
- GitHub Pages
- Cloudflare Pages
- Netlify
- и т.д.
"""

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional
import glob


# ============================================================================
# Конфигурация
# ============================================================================

# Папка с исходниками сайта
SITE_DIR = Path("site")

# Папка для выходных файлов
DIST_DIR = Path("dist")

# Паттерн для поиска файлов дайджеста
DIGEST_PATTERN = "daily_digest_*.json"


# ============================================================================
# Функции
# ============================================================================

def find_latest_digest() -> Optional[Path]:
    """Найти самый свежий файл дайджеста."""
    digests = glob.glob(DIGEST_PATTERN)
    
    if not digests:
        return None
    
    # Сортируем по имени (даты в формате YYYY_MM_DD)
    digests.sort(reverse=True)
    return Path(digests[0])


def clean_dist():
    """Очистить папку dist."""
    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True)


def copy_site_assets():
    """Скопировать статические файлы сайта."""
    if not SITE_DIR.exists():
        raise FileNotFoundError(f"Папка {SITE_DIR} не найдена!")
    
    # Копируем HTML
    shutil.copy(SITE_DIR / "index.html", DIST_DIR / "index.html")
    
    # Копируем CSS
    shutil.copy(SITE_DIR / "style.css", DIST_DIR / "style.css")
    
    # Копируем JS
    shutil.copy(SITE_DIR / "app.js", DIST_DIR / "app.js")


def copy_digest(digest_path: Path):
    """Скопировать дайджест как digest.json."""
    shutil.copy(digest_path, DIST_DIR / "digest.json")


def generate_robots_txt():
    """Генерируем robots.txt."""
    content = """User-agent: *
Allow: /

Sitemap: sitemap.xml
"""
    (DIST_DIR / "robots.txt").write_text(content)


def generate_sitemap(base_url: str = ""):
    """Генерируем простой sitemap.xml."""
    today = datetime.now().strftime("%Y-%m-%d")
    content = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
    <url>
        <loc>{base_url}/</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>1.0</priority>
    </url>
</urlset>
"""
    (DIST_DIR / "sitemap.xml").write_text(content)


def generate_manifest():
    """Генерируем manifest.json для PWA."""
    manifest = {
        "name": "AI Commerce Digest",
        "short_name": "AIDigest",
        "description": "Персональный AI-брифинг по e-commerce, fintech и agentic commerce",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0a0a0f",
        "theme_color": "#00ff9d",
        "icons": []
    }
    
    with open(DIST_DIR / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def generate_404():
    """Генерируем простую 404 страницу."""
    content = """<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>404 — AI Commerce Digest</title>
    <style>
        body {
            font-family: system-ui, sans-serif;
            background: #0a0a0f;
            color: #e8e8ed;
            display: flex;
            align-items: center;
            justify-content: center;
            min-height: 100vh;
            margin: 0;
        }
        .container {
            text-align: center;
        }
        h1 {
            font-size: 6rem;
            color: #00ff9d;
            margin: 0;
        }
        p {
            color: #9898a8;
            margin: 1rem 0 2rem;
        }
        a {
            color: #00d4ff;
            text-decoration: none;
        }
        a:hover {
            color: #00ff9d;
        }
    </style>
</head>
<body>
    <div class="container">
        <h1>404</h1>
        <p>Страница не найдена</p>
        <a href="/">← Вернуться на главную</a>
    </div>
</body>
</html>
"""
    (DIST_DIR / "404.html").write_text(content)


def print_digest_info(digest_path: Path):
    """Вывести информацию о дайджесте."""
    with open(digest_path, "r", encoding="utf-8") as f:
        digest = json.load(f)
    
    print(f"   📅 Дата: {digest.get('date', 'Unknown')}")
    print(f"   📡 Каналов: {digest.get('channels_count', 0)}")
    print(f"   📝 Постов: {digest.get('posts_count', 0)}")
    print(f"   💭 Sentiment: {digest.get('sentiment', 'neutral')}")


def print_dist_structure():
    """Вывести структуру папки dist."""
    print("\n📂 Структура /dist:")
    for path in sorted(DIST_DIR.rglob("*")):
        if path.is_file():
            rel_path = path.relative_to(DIST_DIR)
            size = path.stat().st_size
            print(f"   {rel_path} ({size:,} bytes)")


# ============================================================================
# Main
# ============================================================================

def main():
    print("=" * 70)
    print("🚀 Export Site — генерация статического сайта")
    print("=" * 70)
    
    # 1. Ищем последний дайджест
    print("\n🔍 Ищем последний дайджест...")
    digest_path = find_latest_digest()
    
    if not digest_path:
        print("❌ Не найден ни один файл daily_digest_*.json")
        print("   Сначала запустите: python build_daily_digest.py")
        return 1
    
    print(f"   Найден: {digest_path}")
    print_digest_info(digest_path)
    
    # 2. Очищаем dist
    print("\n🧹 Очищаем /dist...")
    clean_dist()
    print("   ✅ Готово")
    
    # 3. Копируем файлы сайта
    print("\n📄 Копируем файлы сайта...")
    try:
        copy_site_assets()
        print("   ✅ index.html")
        print("   ✅ style.css")
        print("   ✅ app.js")
    except FileNotFoundError as e:
        print(f"❌ Ошибка: {e}")
        return 1
    
    # 4. Копируем дайджест
    print("\n📋 Копируем дайджест...")
    copy_digest(digest_path)
    print("   ✅ digest.json")
    
    # 5. Генерируем дополнительные файлы
    print("\n🔧 Генерируем дополнительные файлы...")
    generate_robots_txt()
    print("   ✅ robots.txt")
    
    generate_sitemap()
    print("   ✅ sitemap.xml")
    
    generate_manifest()
    print("   ✅ manifest.json")
    
    generate_404()
    print("   ✅ 404.html")
    
    # 6. Показываем структуру
    print_dist_structure()
    
    # 7. Инструкции
    print("\n" + "=" * 70)
    print("✅ Сайт готов к деплою!")
    print("=" * 70)
    print("""
📦 Папка /dist содержит полный статический сайт.

🚀 Деплой:

   Yandex Object Storage:
   $ yc storage s3api cp --recursive dist/ s3://your-bucket/

   GitHub Pages:
   $ cp -r dist/* docs/
   $ git add docs && git commit -m "Update digest" && git push

   Netlify / Cloudflare Pages:
   Просто укажите папку 'dist' в настройках билда.

   Локальный просмотр:
   $ cd dist && python -m http.server 8080
   Откройте: http://localhost:8080
""")
    
    return 0


if __name__ == "__main__":
    exit(main())
