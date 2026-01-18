/**
 * AI Commerce Digest v2.2
 * - Summary везде (топы + карточки)
 * - Полный текст только по клику в Telegram
 */

const CONFIG = {
    digestFile: 'digest.json',
    dateLocale: 'ru-RU',
};

// ============================================================================
// Utils
// ============================================================================

function formatDate(dateStr) {
    if (!dateStr) return '';
    try {
        return new Date(dateStr).toLocaleDateString(CONFIG.dateLocale, {
            weekday: 'long', day: 'numeric', month: 'long'
        });
    } catch { return dateStr; }
}

function formatTime(dateStr) {
    if (!dateStr) return '';
    try {
        return new Date(dateStr).toLocaleTimeString(CONFIG.dateLocale, {
            hour: '2-digit', minute: '2-digit'
        });
    } catch { return ''; }
}

function escapeHtml(text) {
    if (!text) return '';
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function formatNumber(num) {
    if (!num) return '0';
    if (num >= 1000000) return (num / 1000000).toFixed(1) + 'M';
    if (num >= 1000) return (num / 1000).toFixed(1) + 'K';
    return num.toString();
}

function getCategoryName(cat) {
    const names = {
        'product': '🚀 Продукт',
        'partnership': '🤝 Партнёрство',
        'tech': '⚙️ Технологии',
        'market': '📊 Рынок',
        'news': '📰 Новости',
        'other': '📌 Разное',
    };
    return names[cat] || '📌 Разное';
}

// ============================================================================
// News of the Day
// ============================================================================

function renderNewsOfDay(post) {
    const container = document.getElementById('news-of-day');
    if (!container || !post) {
        if (container) container.style.display = 'none';
        return;
    }
    
    const url = post.url || '#';
    const summary = post.summary || '';
    
    container.innerHTML = `
        <a href="${escapeHtml(url)}" target="_blank" rel="noopener" class="news-day-card">
            <div class="news-day-left">
                <span class="news-day-badge">🔥 Новость дня</span>
                <span class="news-day-channel">${escapeHtml(post.channel || '')}</span>
            </div>
            <div class="news-day-text">${escapeHtml(summary)}</div>
            <div class="news-day-arrow">→</div>
        </a>
    `;
    container.style.display = 'block';
}

// ============================================================================
// Top Lists
// ============================================================================

function renderTopItem(post) {
    const url = post.url || '#';
    const category = post.category || 'other';
    const summary = post.summary || '';
    
    return `
        <a href="${escapeHtml(url)}" target="_blank" rel="noopener" class="top-item">
            <div class="top-item-header">
                <span class="top-item-channel">${escapeHtml(post.channel || '')}</span>
                <span class="top-item-score">${post.score || 0}</span>
            </div>
            <div class="top-item-text">${escapeHtml(summary)}</div>
            <div class="top-item-footer">
                <span class="tag ${category}">${getCategoryName(category)}</span>
                <span class="top-item-action">Открыть →</span>
            </div>
        </a>
    `;
}

function renderTopList(containerId, posts, countId, totalCount) {
    const container = document.getElementById(containerId);
    const countEl = document.getElementById(countId);
    
    if (!container) return;
    
    if (!posts || posts.length === 0) {
        container.innerHTML = '<div class="empty-small">Нет постов</div>';
        if (countEl) countEl.textContent = '0';
        return;
    }
    
    container.innerHTML = posts.map(renderTopItem).join('');
    if (countEl) countEl.textContent = totalCount || posts.length;
}

// ============================================================================
// Post Cards — ТОЛЬКО SUMMARY
// ============================================================================

function renderPostCard(post) {
    const url = post.url || '#';
    const tags = (post.tags || []).slice(0, 4);
    const category = post.category || 'other';
    const time = formatTime(post.published_at);
    
    // Используем ТОЛЬКО summary
    const summary = post.summary || '';
    
    return `
        <a href="${escapeHtml(url)}" target="_blank" rel="noopener" class="post-card">
            <div class="post-header">
                <div class="post-source">
                    <span class="post-channel">${escapeHtml(post.channel || '')}</span>
                    ${time ? `<span class="post-time">🕐 ${time}</span>` : ''}
                </div>
                <div class="post-meta">
                    <span class="post-score">⚡ ${post.score || 0}</span>
                    <span class="post-views">👁 ${formatNumber(post.views)}</span>
                </div>
            </div>
            
            <div class="post-summary">${escapeHtml(summary)}</div>
            
            <div class="post-footer">
                <div class="post-tags">
                    <span class="tag ${category}">${getCategoryName(category)}</span>
                    ${tags.map(t => `<span class="tag">${escapeHtml(t)}</span>`).join('')}
                </div>
                <span class="post-action">Читать в Telegram →</span>
            </div>
        </a>
    `;
}

function renderAllPosts(posts) {
    const container = document.getElementById('all-posts');
    const totalEl = document.getElementById('posts-total');
    
    if (!container) return;
    
    if (!posts || posts.length === 0) {
        container.innerHTML = '<div class="empty-state"><p>Сегодня пока нет постов</p></div>';
        if (totalEl) totalEl.textContent = '0 постов';
        return;
    }
    
    container.innerHTML = posts.map(renderPostCard).join('');
    if (totalEl) totalEl.textContent = `${posts.length} постов`;
}

function renderDate(dateStr) {
    const el = document.getElementById('digest-date');
    if (el) el.textContent = formatDate(dateStr);
}

// ============================================================================
// Main
// ============================================================================

async function loadDigest() {
    const response = await fetch(CONFIG.digestFile);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return await response.json();
}

async function render() {
    try {
        const digest = await loadDigest();
        
        renderDate(digest.date);
        
        // Новость дня
        if (digest.top_day && digest.top_day.length > 0) {
            renderNewsOfDay(digest.top_day[0]);
        }
        
        // Топы
        const topDayRest = (digest.top_day || []).slice(1);
        renderTopList('top-day', topDayRest, 'count-day', digest.stats?.posts_today);
        renderTopList('top-week', digest.top_week, 'count-week', digest.stats?.posts_week);
        renderTopList('top-month', digest.top_month, 'count-month', digest.stats?.posts_month);
        
        // Все посты
        const allTodayRest = (digest.all_today || []).slice(1);
        renderAllPosts(allTodayRest);
        
        console.log('✅ Digest loaded:', digest.date);
        
    } catch (error) {
        console.error('Error:', error);
        document.getElementById('all-posts').innerHTML = `<div class="empty-state"><p>Ошибка: ${error.message}</p></div>`;
    }
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', render);
} else {
    render();
}
