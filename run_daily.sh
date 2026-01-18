#!/bin/bash
# ============================================================================
# AIecomdigest — Daily Update Script
# ============================================================================
# Запускать ежедневно через cron:
#   0 9 * * * /path/to/run_daily.sh >> /path/to/logs/daily.log 2>&1
# ============================================================================

set -e

# Директория проекта
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# Активируем виртуальное окружение
source .venv/bin/activate

# Логирование
echo "========================================"
echo "🚀 AIecomdigest Daily Update"
echo "📅 $(date '+%Y-%m-%d %H:%M:%S')"
echo "========================================"

# 1. Инжест новых постов из Telegram
echo ""
echo "📥 Step 1: Ingest from Telegram..."
python tg_ingest_raw.py

# 2. Создание дайджеста
echo ""
echo "📰 Step 2: Build digest..."
python build_daily_digest.py

# 3. Экспорт сайта
echo ""
echo "📦 Step 3: Export site..."
python export_site.py

# 4. Деплой
echo ""
echo "🚀 Step 4: Deploy..."
python deploy_site.py

echo ""
echo "========================================"
echo "✅ Done at $(date '+%Y-%m-%d %H:%M:%S')"
echo "========================================"
