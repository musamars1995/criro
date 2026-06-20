import sqlite3
import os
from datetime import datetime, timezone, timedelta

DB_PATH = os.path.join(os.path.dirname(__file__), "voronka_db.sqlite")

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_db_connection() as conn:
        # Таблица пользователей
        conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            survey_status TEXT,
            survey_temp_name TEXT,
            survey_temp_age INTEGER
        )
        """)
        
        # Миграция: Если старая таблица funnel_messages существует с колонкой step_number, удалим её для пересоздания
        cursor = conn.cursor()
        has_old_schema = False
        try:
            cursor.execute("SELECT step_number FROM funnel_messages LIMIT 1")
            has_old_schema = True
        except sqlite3.OperationalError:
            pass
            
        if has_old_schema:
            cursor.execute("DROP TABLE funnel_messages")
            conn.commit()
            
        # Новая таблица запланированных постов автоворонки
        conn.execute("""
        CREATE TABLE IF NOT EXISTS funnel_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            button_text TEXT,
            button_url TEXT,
            first_send_at TEXT NOT NULL, -- Формат: 'YYYY-MM-DD HH:MM:SS'
            repeat_hours INTEGER,        -- Интервал повтора в часах (1-24) или NULL
            next_send_at TEXT,           -- Время следующей отправки в формате 'YYYY-MM-DD HH:MM:SS'
            status TEXT DEFAULT 'active',-- 'active' (активен), 'completed' (завершен)
            media_type TEXT DEFAULT 'text', -- 'text' (только текст), 'photo' (изображение), 'video' (видео)
            media_url TEXT               -- Ссылка на фото/видео или локальный путь
        )
        """)
        
        # Миграция: Проверяем наличие колонок media_type и media_url в БД для поддержки бесшовного обновления
        for col_name in ["media_type", "media_url"]:
            try:
                cursor.execute(f"SELECT {col_name} FROM funnel_messages LIMIT 1")
            except sqlite3.OperationalError:
                cursor.execute(f"ALTER TABLE funnel_messages ADD COLUMN {col_name} TEXT")
                conn.commit()
        
        # Таблица ответов на анкеты
        conn.execute("""
        CREATE TABLE IF NOT EXISTS survey_responses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            name TEXT,
            age INTEGER,
            niche TEXT,
            submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        
        # Таблица системных настроек
        conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """)
        conn.commit()

    # Инициализируем настройки по умолчанию, если необходимо
    pass

# --- Пользователи ---
def add_user(user_id, username, first_name):
    with get_db_connection() as conn:
        conn.execute("""
        INSERT INTO users (user_id, username, first_name)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username = excluded.username,
            first_name = excluded.first_name
        """, (user_id, username, first_name))
        conn.commit()

def get_user(user_id):
    with get_db_connection() as conn:
        return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

def get_all_user_ids():
    """Возвращает список ID всех пользователей, запустивших бота."""
    with get_db_connection() as conn:
        rows = conn.execute("SELECT user_id FROM users").fetchall()
        return [r["user_id"] for r in rows]

def update_user_survey(user_id, status, temp_name=None, temp_age=None):
    with get_db_connection() as conn:
        conn.execute("""
        UPDATE users
        SET survey_status = ?, survey_temp_name = COALESCE(?, survey_temp_name), survey_temp_age = COALESCE(?, survey_temp_age)
        WHERE user_id = ?
        """, (status, temp_name, temp_age, user_id))
        conn.commit()

def reset_user_survey(user_id):
    with get_db_connection() as conn:
        conn.execute("""
        UPDATE users
        SET survey_status = NULL, survey_temp_name = NULL, survey_temp_age = NULL
        WHERE user_id = ?
        """, (user_id,))
        conn.commit()

# --- Управление запланированными публикациями ---
def get_funnel_messages():
    """Возвращает все запланированные публикации."""
    with get_db_connection() as conn:
        rows = conn.execute("SELECT * FROM funnel_messages ORDER BY next_send_at ASC, id ASC").fetchall()
        return [dict(r) for r in rows]

def get_funnel_message_by_id(msg_id):
    """Возвращает публикацию по ID."""
    with get_db_connection() as conn:
        row = conn.execute("SELECT * FROM funnel_messages WHERE id = ?", (msg_id,)).fetchone()
        return dict(row) if row else None

def add_funnel_message(content, button_text, button_url, first_send_at, repeat_hours, media_type='text', media_url=None):
    """Создает запланированную публикацию с опциональным медиа."""
    with get_db_connection() as conn:
        conn.execute("""
        INSERT INTO funnel_messages (content, button_text, button_url, first_send_at, repeat_hours, next_send_at, status, media_type, media_url)
        VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
        """, (content, button_text or None, button_url or None, first_send_at, repeat_hours, first_send_at, media_type or 'text', media_url or None))
        conn.commit()

def update_funnel_message(msg_id, content, button_text, button_url, first_send_at, repeat_hours, status, media_type, media_url):
    """Обновляет параметры запланированной публикации с опциональным медиа."""
    with get_db_connection() as conn:
        current = conn.execute("SELECT first_send_at FROM funnel_messages WHERE id = ?", (msg_id,)).fetchone()
        if not current:
            return False
            
        next_send = first_send_at
        if current["first_send_at"] != first_send_at:
            next_send = first_send_at
            
        conn.execute("""
        UPDATE funnel_messages
        SET content = ?, button_text = ?, button_url = ?, first_send_at = ?, repeat_hours = ?, next_send_at = ?, status = ?, media_type = ?, media_url = ?
        WHERE id = ?
        """, (content, button_text or None, button_url or None, first_send_at, repeat_hours, next_send, status, media_type, media_url, msg_id))
        conn.commit()
        return True

def delete_funnel_message(msg_id):
    """Удаляет запланированную публикацию."""
    with get_db_connection() as conn:
        conn.execute("DELETE FROM funnel_messages WHERE id = ?", (msg_id,))
        conn.commit()

# --- Планировщик отправки ---
def get_due_posts(now_tz_str):
    """Возвращает посты, время отправки которых наступило."""
    with get_db_connection() as conn:
        rows = conn.execute("""
        SELECT * FROM funnel_messages
        WHERE status = 'active' AND next_send_at <= ?
        """, (now_tz_str,)).fetchall()
        return [dict(r) for r in rows]

def update_post_next_send(msg_id, next_send_tz_str, status):
    """Обновляет время следующей отправки или переводит пост в завершенные."""
    with get_db_connection() as conn:
        conn.execute("""
        UPDATE funnel_messages
        SET next_send_at = ?, status = ?
        WHERE id = ?
        """, (next_send_tz_str, status, msg_id))
        conn.commit()

# --- Ответы на анкеты ---
def save_survey_response(user_id, username, name, age, niche):
    with get_db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO survey_responses (user_id, username, name, age, niche)
        VALUES (?, ?, ?, ?, ?)
        """, (user_id, username, name, age, niche))
        conn.commit()
        return cursor.lastrowid

def get_survey_responses():
    with get_db_connection() as conn:
        rows = conn.execute("SELECT * FROM survey_responses ORDER BY submitted_at DESC").fetchall()
        return [dict(r) for r in rows]

# --- Системные настройки ---
def set_setting(key, value):
    with get_db_connection() as conn:
        conn.execute("""
        INSERT INTO settings (key, value)
        VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (key, str(value)))
        conn.commit()

def get_setting(key, default=None):
    with get_db_connection() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

# --- Общая статистика ---
def get_stats():
    with get_db_connection() as conn:
        total_users = conn.execute("SELECT COUNT(*) as count FROM users").fetchone()["count"]
        total_surveys = conn.execute("SELECT COUNT(*) as count FROM survey_responses").fetchone()["count"]
        
        # Статистика по статусам публикаций
        active_posts = conn.execute("SELECT COUNT(*) as count FROM funnel_messages WHERE status = 'active'").fetchone()["count"]
        completed_posts = conn.execute("SELECT COUNT(*) as count FROM funnel_messages WHERE status = 'completed'").fetchone()["count"]
        
        return {
            "total_users": total_users,
            "total_surveys": total_surveys,
            "active_posts": active_posts,
            "completed_posts": completed_posts
        }
