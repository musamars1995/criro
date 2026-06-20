import asyncio
import re
import html
import logging
import os
import csv
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, types
from aiogram.filters import CommandStart, Command
from aiogram.enums import ParseMode
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, FSInputFile
import aiohttp
from aiohttp import web

from google.oauth2 import service_account
from google.auth.transport.requests import Request

import database as db

# Загружаем переменные окружения
load_dotenv()

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN")
WEBAPP_PORT = int(os.getenv("PORT", os.getenv("WEBAPP_PORT", "8080")))
WEBAPP_HOST = os.getenv("WEBAPP_HOST", "0.0.0.0")
TEST_FUNNEL_USER_ID = int(os.getenv("TEST_FUNNEL_USER_ID", "6957477607"))

# Создаем папку для медиафайлов, если её нет
MEDIA_DIR = os.path.join(os.path.dirname(__file__), "media")
os.makedirs(MEDIA_DIR, exist_ok=True)

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler()
    ]
)

# Инициализируем бота и базу данных
bot = Bot(token=TG_BOT_TOKEN)
dp = Dispatcher()
db.init_db()

# --- Google Sheets Authentication Helpers ---
def get_auth_token(creds_json):
    """Синхронное получение токена доступа Google Sheets (выполняется в пуле потоков)."""
    info = json.loads(creds_json)
    creds = service_account.Credentials.from_service_account_info(
        info,
        scopes=['https://www.googleapis.com/auth/spreadsheets']
    )
    creds.refresh(Request())
    return creds.token

async def sync_to_google_sheet_bg(name, age, niche, username, user_id):
    """Асинхронная отправка данных анкеты в Google Таблицы."""
    enabled = db.get_setting("gsheet_enabled", "false") == "true"
    if not enabled:
        return
        
    spreadsheet_id = db.get_setting("gsheet_spreadsheet_id")
    creds_json = db.get_setting("gsheet_credentials_json")
    sheet_name = db.get_setting("gsheet_sheet_name", "Sheet1")
    
    if not spreadsheet_id or not creds_json:
        logging.warning("Google Sheets включен, но ID таблицы или JSON-ключ не настроены.")
        return
        
    try:
        token = await asyncio.get_running_loop().run_in_executor(
            None, get_auth_token, creds_json
        )
        
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{sheet_name}!A:F:append?valueInputOption=USER_ENTERED"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
        body = {
            "values": [[
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                str(user_id),
                f"@{username}" if username else "",
                name,
                int(age),
                niche
            ]]
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=body, headers=headers) as resp:
                if resp.status == 200:
                    logging.info(f"Данные пользователя {user_id} успешно отправлены в Google Таблицы.")
                else:
                    err_body = await resp.text()
                    logging.error(f"Ошибка Google Sheets API при синхронизации: {resp.status} - {err_body}")
    except Exception as e:
        logging.error(f"Не удалось выполнить синхронизацию с Google Таблицами: {e}")

# --- Вспомогательные функции ---
def get_current_time_in_tz(offset_msk):
    """Возвращает текущую дату и время в выбранном часовом поясе (относительно МСК/UTC+3)."""
    utc_now = datetime.now(timezone.utc)
    tz_delta = timedelta(hours=3 + offset_msk)
    return utc_now + tz_delta

def get_funnel_keyboard(button_text, button_url):
    """Создает инлайн-клавиатуру на основе настроек шага воронки."""
    if not button_text:
        return None
    
    keyboard = []
    if button_url:
        url_lower = button_url.strip().lower()
        if url_lower.startswith("http://") or url_lower.startswith("https://"):
            keyboard.append([InlineKeyboardButton(text=button_text, url=button_url.strip())])
        elif url_lower == "/anketa" or "anketa" in url_lower:
            keyboard.append([InlineKeyboardButton(text=button_text, callback_data="start_anketa")])
        else:
            keyboard.append([InlineKeyboardButton(text=button_text, callback_data="start_anketa")])
    else:
        keyboard.append([InlineKeyboardButton(text=button_text, callback_data="start_anketa")])
        
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def convert_markdown_to_html(text: str) -> str:
    """Конвертирует внутренний Markdown-диалект в HTML для Telegram Bot API."""
    if not text:
        return ""

    protected: list[str] = []

    def protect(fragment: str) -> str:
        idx = len(protected)
        protected.append(fragment)
        return f"\x00PH{idx}\x00"

    # 1. Кастомные эмодзи Telegram: ![символ](tg://emoji?id=123)
    def repl_emoji_md(match: re.Match) -> str:
        emoji_char = match.group(1) or "⭐"
        emoji_id = match.group(2)
        return protect(f'<tg-emoji emoji-id="{emoji_id}">{html.escape(emoji_char)}</tg-emoji>')

    text = re.sub(r'!\[(.*?)\]\(tg://emoji\?id=(\d+)\)', repl_emoji_md, text)

    # 2. Короткая запись эмодзи: {emoji:123} или {emoji:123:⭐}
    def repl_emoji_short(match: re.Match) -> str:
        emoji_id = match.group(1)
        emoji_char = match.group(2) if match.group(2) is not None else "⭐"
        return protect(f'<tg-emoji emoji-id="{emoji_id}">{html.escape(emoji_char)}</tg-emoji>')

    text = re.sub(r'\{emoji:(\d+)(?::([^}]*))?\}', repl_emoji_short, text)

    # 3. Ссылки [текст](url)
    links: list[tuple[str, str]] = []

    def mask_link(match: re.Match) -> str:
        links.append((match.group(1), match.group(2)))
        return f"\x00LK{len(links) - 1}\x00"

    text = re.sub(r'\[([^\]]+)\]\((https?://[^)\s]+)\)', mask_link, text)
    text = re.sub(r'\[([^\]]+)\]\((tg://[^)\s]+)\)', mask_link, text)

    # 4. Инлайн-код — защищаем от дальнейшей обработки
    codes: list[str] = []

    def mask_code(match: re.Match) -> str:
        codes.append(match.group(1))
        return f"\x00CD{len(codes) - 1}\x00"

    text = re.sub(r'`([^`\n]+)`', mask_code, text)

    # 5. Экранируем HTML-символы
    text = html.escape(text, quote=False)

    # 6. Форматирование (порядок важен: от более специфичного к общему)
    text = re.sub(r'\|\|(.+?)\|\|', r'<tg-spoiler>\1</tg-spoiler>', text, flags=re.DOTALL)
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text, flags=re.DOTALL)
    text = re.sub(r'__(.+?)__', r'<u>\1</u>', text, flags=re.DOTALL)
    text = re.sub(r'~~(.+?)~~', r'<s>\1</s>', text, flags=re.DOTALL)
    text = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'<i>\1</i>', text, flags=re.DOTALL)
    text = re.sub(r'(?<!_)_(?!_)(.+?)(?<!_)_(?!_)', r'<i>\1</i>', text, flags=re.DOTALL)

    # 7. Восстанавливаем код, ссылки и эмодзи
    for i, code_text in enumerate(codes):
        text = text.replace(f"\x00CD{i}\x00", f"<code>{html.escape(code_text)}</code>")

    for i, (link_text, link_url) in enumerate(links):
        safe_url = html.escape(link_url, quote=True)
        safe_text = html.escape(link_text)
        text = text.replace(f"\x00LK{i}\x00", f'<a href="{safe_url}">{safe_text}</a>')

    for i, fragment in enumerate(protected):
        text = text.replace(f"\x00PH{i}\x00", fragment)

    return text

async def send_funnel_message_safe(user_id, content, button_text, button_url, media_type='text', media_url=None):
    """Отправляет сообщение (текст, фото или видео) пользователю с обработкой ошибок."""
    kb = get_funnel_keyboard(button_text, button_url)
    
    # Разрешаем медиа-вход (URL, Telegram File ID или локальный файл)
    media_input = None
    if media_url:
        media_url_clean = media_url.strip()
        
        # Попробуем определить, лежит ли файл локально в папке media (даже если передан полный URL)
        filename = os.path.basename(media_url_clean)
        local_path = os.path.join(MEDIA_DIR, filename)
        
        if os.path.exists(local_path):
            media_input = FSInputFile(local_path)
        elif media_url_clean.startswith("http://") or media_url_clean.startswith("https://"):
            media_input = media_url_clean
        elif os.path.exists(media_url_clean):
            # Локальный файл на диске
            media_input = FSInputFile(media_url_clean)
        elif os.path.exists(os.path.join(os.path.dirname(__file__), media_url_clean)):
            # Относительный локальный путь (например, 'media/filename.jpg')
            media_input = FSInputFile(os.path.join(os.path.dirname(__file__), media_url_clean))
        else:
            # Считаем, что это готовый Telegram File ID
            media_input = media_url_clean

    html_content = convert_markdown_to_html(content)

    try:
        if media_type in ('photo', 'video') and media_input:
            if len(content) <= 1024:
                # Отправляем медиа с описанием в одном сообщении
                if media_type == 'photo':
                    await bot.send_photo(chat_id=user_id, photo=media_input, caption=html_content, reply_markup=kb, parse_mode=ParseMode.HTML)
                else:
                    await bot.send_video(chat_id=user_id, video=media_input, caption=html_content, reply_markup=kb, parse_mode=ParseMode.HTML)
            else:
                # Если текст слишком длинный для описания, отправляем медиа отдельно, а текст отдельно с клавиатурой
                if media_type == 'photo':
                    await bot.send_photo(chat_id=user_id, photo=media_input)
                else:
                    await bot.send_video(chat_id=user_id, video=media_input)
                await bot.send_message(chat_id=user_id, text=html_content, reply_markup=kb, parse_mode=ParseMode.HTML)
        else:
            await bot.send_message(chat_id=user_id, text=html_content, reply_markup=kb, parse_mode=ParseMode.HTML)
        return True
    except Exception as e:
        logging.warning(f"Ошибка HTML-разметки при отправке пользователю {user_id}: {e}")
        try:
            # Фолбэк на обычный текст при ошибках разметки HTML
            if media_type in ('photo', 'video') and media_input:
                if len(content) <= 1024:
                    if media_type == 'photo':
                        await bot.send_photo(chat_id=user_id, photo=media_input, caption=content, reply_markup=kb)
                    else:
                        await bot.send_video(chat_id=user_id, video=media_input, caption=content, reply_markup=kb)
                else:
                    if media_type == 'photo':
                        await bot.send_photo(chat_id=user_id, photo=media_input)
                    else:
                        await bot.send_video(chat_id=user_id, video=media_input)
                    await bot.send_message(chat_id=user_id, text=content, reply_markup=kb)
            else:
                await bot.send_message(chat_id=user_id, text=content, reply_markup=kb)
            return True
        except Exception as e:
            logging.warning(f"Не удалось отправить медиа/сообщение пользователю {user_id}: {e}")
            return False

# --- Обработчики Telegram Bot ---
@dp.message(CommandStart())
async def command_start_handler(message: types.Message) -> None:
    user_id = message.from_user.id
    username = message.from_user.username
    first_name = message.from_user.first_name
    
    db.add_user(user_id, username, first_name)
    db.reset_user_survey(user_id)
    
    await message.answer(
        f"Привет, {first_name}! 👋\n\nВы успешно запустили бота. Ожидайте публикации полезного контента! 🚀\n\n"
        "Вы можете заполнить анкету прямо сейчас с помощью команды /anketa."
    )

@dp.message(Command("anketa"))
async def command_anketa_handler(message: types.Message) -> None:
    user_id = message.from_user.id
    db.add_user(user_id, message.from_user.username, message.from_user.first_name)
    
    db.update_user_survey(user_id, "waiting_name")
    await message.answer("Давайте заполним анкету! 📝\n\n**Как вас зовут?** (Введите ваше имя)")

@dp.callback_query(lambda c: c.data == "start_anketa")
async def callback_start_anketa(callback: types.CallbackQuery) -> None:
    user_id = callback.from_user.id
    db.add_user(user_id, callback.from_user.username, callback.from_user.first_name)
    
    db.update_user_survey(user_id, "waiting_name")
    await callback.answer()
    await callback.message.answer("Давайте заполним анкету! 📝\n\n**Как вас зовут?** (Введите ваше имя)")

@dp.message()
async def message_router_handler(message: types.Message) -> None:
    user_id = message.from_user.id
    user_text = message.text
    if not user_text:
        return
        
    user_info = db.get_user(user_id)
    if not user_info:
        db.add_user(user_id, message.from_user.username, message.from_user.first_name)
        user_info = db.get_user(user_id)
        
    status = user_info["survey_status"]
    
    if status == "waiting_name":
        name = user_text.strip()[:100]
        db.update_user_survey(user_id, "waiting_age", temp_name=name)
        await message.answer(f"Рад знакомству, {name}! 😊\n\n**Сколько вам лет?** (Введите числом)")
        return
        
    elif status == "waiting_age":
        age_str = user_text.strip()
        if not age_str.isdigit():
            await message.answer("Пожалуйста, введите возраст числом (например: 25).")
            return
            
        age = int(age_str)
        if age < 1 or age > 120:
            await message.answer("Пожалуйста, введите реальный возраст (от 1 до 120).")
            return
            
        db.update_user_survey(user_id, "waiting_niche", temp_age=age)
        await message.answer("Супер! И последний вопрос:\n\n**Какая у вас ниша?** (Сфера деятельности, например: IT, маркетинг, дизайн)")
        return
        
    elif status == "waiting_niche":
        niche = user_text.strip()[:200]
        name = user_info["survey_temp_name"]
        age = user_info["survey_temp_age"]
        username = message.from_user.username
        
        db.save_survey_response(user_id, username, name, age, niche)
        db.reset_user_survey(user_id)
        
        await message.answer("Спасибо! Ваша анкета успешно сохранена. 🎉")
        asyncio.create_task(sync_to_google_sheet_bg(name, age, niche, username, user_id))
        return
        
    await message.answer("Используйте команду /anketa, чтобы заполнить анкету, или /start для перезапуска.")

# --- Фоновая задача рассылки запланированных сообщений ---
async def funnel_scheduler_loop():
    logging.info("Фоновый планировщик публикаций запущен.")
    while True:
        try:
            offset_msk = int(db.get_setting("timezone_offset_msk", "0"))
            now_in_tz = get_current_time_in_tz(offset_msk)
            now_tz_str = now_in_tz.strftime("%Y-%m-%d %H:%M:%S")
            
            # Логируем время раз в 5 минут, чтобы убедиться в правильности часового пояса
            loop = asyncio.get_running_loop()
            if not hasattr(loop, '_last_sched_log') or loop.time() - loop._last_sched_log > 300:
                loop._last_sched_log = loop.time()
                logging.info(f"[Планировщик] Проверка публикаций. Время в часовом поясе МСК+{offset_msk}: {now_tz_str}")
                
            due_posts = db.get_due_posts(now_tz_str)
            
            if due_posts:
                user_ids = db.get_all_user_ids()
                
                for post in due_posts:
                    post_id = post["id"]
                    logging.info(f"Начало отправки публикации ID {post_id} для {len(user_ids)} пользователей...")
                    
                    for user_id in user_ids:
                        await send_funnel_message_safe(
                            user_id=user_id,
                            content=post["content"],
                            button_text=post["button_text"],
                            button_url=post["button_url"],
                            media_type=post.get("media_type", "text"),
                            media_url=post.get("media_url")
                        )
                        await asyncio.sleep(0.05)
                    
                    repeat_hours = post["repeat_hours"]
                    if repeat_hours and repeat_hours > 0:
                        next_send = now_in_tz + timedelta(hours=repeat_hours)
                        next_send_str = next_send.strftime("%Y-%m-%d %H:%M:%S")
                        db.update_post_next_send(post_id, next_send_str, "active")
                        logging.info(f"Публикация ID {post_id} успешно разослана. Повтор запланирован на {next_send_str}.")
                    else:
                        db.update_post_next_send(post_id, None, "completed")
                        logging.info(f"Публикация ID {post_id} успешно разослана единоразово и завершена.")
        except Exception as e:
            logging.error(f"Ошибка в фоновом планировщике: {e}")
            
        await asyncio.sleep(15) # Проверка каждые 15 секунд

# --- aiohttp Web Server Routes ---
routes = web.RouteTableDef()

@routes.get('/')
async def handle_index(request):
    """Отдает главную страницу админ-панели."""
    html_path = os.path.join(os.path.dirname(__file__), "templates", "index.html")
    if not os.path.exists(html_path):
        return web.Response(text="Шаблон templates/index.html не найден!", status=404)
        
    with open(html_path, "r", encoding="utf-8") as f:
        content = f.read()
    return web.Response(text=content, content_type='text/html')

@routes.post('/api/upload')
async def upload_file_api(request):
    """Принимает файл от панели администратора и сохраняет его на локальный диск."""
    try:
        reader = await request.multipart()
        field = await reader.next()
        if not field or field.name != 'file':
            return web.json_response({"status": "error", "message": "Файл не найден в запросе!"}, status=400)
            
        filename = field.filename
        ext = os.path.splitext(filename)[1]
        unique_filename = f"{uuid.uuid4()}{ext}"
        filepath = os.path.join(MEDIA_DIR, unique_filename)
        
        # Записываем на диск
        with open(filepath, 'wb') as f:
            while True:
                chunk = await field.read_chunk()
                if not chunk:
                    break
                f.write(chunk)
                
        cdn_base_url = db.get_setting("cdn_base_url", "").strip()
        if cdn_base_url:
            if cdn_base_url.endswith("/"):
                cdn_base_url = cdn_base_url[:-1]
            relative_path = f"{cdn_base_url}/media/{unique_filename}"
        else:
            relative_path = f"media/{unique_filename}"
            
        return web.json_response({"status": "ok", "url": relative_path, "filename": filename})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)

@routes.get('/api/stats')
async def get_stats_api(request):
    """Возвращает общую статистику и шаги воронки."""
    stats = db.get_stats()
    funnel = db.get_funnel_messages()
    return web.json_response({
        "stats": stats,
        "funnel": funnel
    })

@routes.get('/api/funnel')
async def get_funnel_api(request):
    """Возвращает запланированные публикации."""
    funnel = db.get_funnel_messages()
    return web.json_response(funnel)

@routes.post('/api/funnel')
async def create_funnel_api(request):
    """Создает новую публикацию в воронке."""
    try:
        data = await request.json()
        content = data.get("content", "").strip()
        button_text = data.get("button_text", "").strip() or None
        button_url = data.get("button_url", "").strip() or None
        first_send_at = data.get("first_send_at", "").strip() # 'YYYY-MM-DD HH:MM:SS'
        repeat_hours = data.get("repeat_hours") # Integer or null
        media_type = data.get("media_type", "text")
        media_url = data.get("media_url", "").strip() or None
        
        if repeat_hours is not None and repeat_hours != "":
            repeat_hours = int(repeat_hours)
            if repeat_hours < 1 or repeat_hours > 24:
                return web.json_response({"status": "error", "message": "Интервал повтора должен быть в пределах от 1 до 24 часов!"}, status=400)
        else:
            repeat_hours = None
                
        if not content:
            return web.json_response({"status": "error", "message": "Текст сообщения не может быть пустым!"}, status=400)
            
        if not first_send_at:
            return web.json_response({"status": "error", "message": "Необходимо указать дату и время первой публикации!"}, status=400)
            
        try:
            # Надежный парсинг даты из ISO-формата от datetime-local
            parsed_dt = datetime.fromisoformat(first_send_at.replace(" ", "T"))
            first_send_at = parsed_dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception as e:
            logging.error(f"Ошибка парсинга даты: {e}")
            return web.json_response({"status": "error", "message": "Неверный формат даты и времени!"}, status=400)
            
        db.add_funnel_message(content, button_text, button_url, first_send_at, repeat_hours, media_type, media_url)
        return web.json_response({"status": "ok"})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)

@routes.put('/api/funnel/{id}')
async def update_funnel_api(request):
    """Обновляет параметры запланированной публикации."""
    try:
        msg_id = int(request.match_info['id'])
        data = await request.json()
        content = data.get("content", "").strip()
        button_text = data.get("button_text", "").strip() or None
        button_url = data.get("button_url", "").strip() or None
        first_send_at = data.get("first_send_at", "").strip()
        repeat_hours = data.get("repeat_hours")
        status = data.get("status", "active")
        media_type = data.get("media_type", "text")
        media_url = data.get("media_url", "").strip() or None
        
        if repeat_hours is not None and repeat_hours != "":
            repeat_hours = int(repeat_hours)
            if repeat_hours < 1 or repeat_hours > 24:
                return web.json_response({"status": "error", "message": "Интервал повтора должен быть в пределах от 1 до 24 часов!"}, status=400)
        else:
            repeat_hours = None
            
        if not content:
            return web.json_response({"status": "error", "message": "Текст сообщения не может быть пустым!"}, status=400)
            
        if not first_send_at:
            return web.json_response({"status": "error", "message": "Необходимо указать дату и время первой публикации!"}, status=400)
            
        try:
            # Надежный парсинг даты из ISO-формата от datetime-local
            parsed_dt = datetime.fromisoformat(first_send_at.replace(" ", "T"))
            first_send_at = parsed_dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception as e:
            logging.error(f"Ошибка парсинга даты: {e}")
            return web.json_response({"status": "error", "message": "Неверный формат даты и времени!"}, status=400)
            
        success = db.update_funnel_message(msg_id, content, button_text, button_url, first_send_at, repeat_hours, status, media_type, media_url)
        if success:
            return web.json_response({"status": "ok"})
        else:
            return web.json_response({"status": "error", "message": "Публикация не найдена"}, status=404)
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)

@routes.delete('/api/funnel/{id}')
async def delete_funnel_api(request):
    """Удаляет публикацию."""
    try:
        msg_id = int(request.match_info['id'])
        db.delete_funnel_message(msg_id)
        return web.json_response({"status": "ok"})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)

@routes.post('/api/funnel/test')
async def test_funnel_api(request):
    """Отправляет тестовое сообщение воронки одному пользователю."""
    try:
        data = await request.json()
        content = data.get("content", "").strip()
        button_text = data.get("button_text", "").strip() or None
        button_url = data.get("button_url", "").strip() or None
        media_type = data.get("media_type", "text")
        media_url = data.get("media_url", "").strip() or None

        if not content:
            return web.json_response({"status": "error", "message": "Текст сообщения не может быть пустым!"}, status=400)
        if media_type != 'text' and not media_url:
            return web.json_response({"status": "error", "message": "Укажите медиафайл для тестовой отправки!"}, status=400)

        success = await send_funnel_message_safe(
            user_id=TEST_FUNNEL_USER_ID,
            content=content,
            button_text=button_text,
            button_url=button_url,
            media_type=media_type,
            media_url=media_url
        )
        if success:
            return web.json_response({
                "status": "ok",
                "message": f"Тестовое сообщение отправлено пользователю {TEST_FUNNEL_USER_ID}"
            })
        return web.json_response({
            "status": "error",
            "message": f"Не удалось отправить тестовое сообщение пользователю {TEST_FUNNEL_USER_ID}. "
                       "Убедитесь, что пользователь запустил бота (/start), "
                       "а для премиум-эмодзи включена опция «Custom Emoji» в @BotFather."
        }, status=500)
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)

@routes.post('/api/funnel/{id}/test')
async def test_funnel_by_id_api(request):
    """Отправляет сохранённую публикацию воронки одному пользователю для теста."""
    try:
        msg_id = int(request.match_info['id'])
        posts = db.get_funnel_messages()
        post = next((p for p in posts if p["id"] == msg_id), None)
        if not post:
            return web.json_response({"status": "error", "message": "Публикация не найдена"}, status=404)

        success = await send_funnel_message_safe(
            user_id=TEST_FUNNEL_USER_ID,
            content=post["content"],
            button_text=post["button_text"],
            button_url=post["button_url"],
            media_type=post.get("media_type", "text"),
            media_url=post.get("media_url")
        )
        if success:
            return web.json_response({
                "status": "ok",
                "message": f"Тестовое сообщение отправлено пользователю {TEST_FUNNEL_USER_ID}"
            })
        return web.json_response({
            "status": "error",
            "message": f"Не удалось отправить тестовое сообщение пользователю {TEST_FUNNEL_USER_ID}"
        }, status=500)
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)

@routes.get('/api/responses')
async def get_responses_api(request):
    """Возвращает все ответы анкет."""
    responses = db.get_survey_responses()
    return web.json_response(responses)

@routes.get('/api/download')
async def download_csv_api(request):
    """Генерирует и скачивает CSV с ответами анкеты."""
    responses = db.get_survey_responses()
    
    output = io.StringIO()
    output.write('\ufeff')
    
    writer = csv.writer(output, delimiter=';')
    writer.writerow(['Дата заполнения', 'Telegram ID', 'Имя пользователя', 'Имя', 'Возраст', 'Ниша'])
    
    for row in responses:
        writer.writerow([
            row['submitted_at'],
            row['user_id'],
            f"@{row['username']}" if row['username'] else "Нет",
            row['name'],
            row['age'],
            row['niche']
        ])
        
    response = web.Response(
        text=output.getvalue(),
        content_type='text/csv',
        headers={
            'Content-Disposition': 'attachment; filename="anketas.csv"'
        }
    )
    return response

@routes.get('/api/settings')
async def get_settings_api(request):
    """Возвращает настройки Google Таблиц и часового пояса."""
    enabled = db.get_setting("gsheet_enabled", "false")
    spreadsheet_id = db.get_setting("gsheet_spreadsheet_id", "")
    sheet_name = db.get_setting("gsheet_sheet_name", "Sheet1")
    credentials_json = db.get_setting("gsheet_credentials_json", "")
    timezone_offset_msk = int(db.get_setting("timezone_offset_msk", "0"))
    cdn_base_url = db.get_setting("cdn_base_url", "")
    
    has_credentials = len(credentials_json) > 0
    display_credentials = ""
    if has_credentials:
        try:
            creds_data = json.loads(credentials_json)
            display_credentials = f"Авторизован как: {creds_data.get('client_email', 'неизвестный аккаунт')}"
        except Exception:
            display_credentials = "Ключ настроен (ошибка чтения email)"
            
    return web.json_response({
        "gsheet_enabled": enabled == "true",
        "gsheet_spreadsheet_id": spreadsheet_id,
        "gsheet_sheet_name": sheet_name,
        "has_credentials": has_credentials,
        "display_credentials": display_credentials,
        "timezone_offset_msk": timezone_offset_msk,
        "cdn_base_url": cdn_base_url
    })

@routes.post('/api/settings')
async def save_settings_api(request):
    """Сохраняет настройки Google Таблиц и часового пояса."""
    try:
        data = await request.json()
        enabled = data.get("gsheet_enabled", False)
        spreadsheet_id = data.get("gsheet_spreadsheet_id", "").strip()
        sheet_name = data.get("sheet_name", "Sheet1").strip()
        credentials_json = data.get("gsheet_credentials_json", "").strip()
        timezone_offset_msk = data.get("timezone_offset_msk")
        cdn_base_url = data.get("cdn_base_url", "").strip()
        
        db.set_setting("gsheet_enabled", "true" if enabled else "false")
        if spreadsheet_id:
            db.set_setting("gsheet_spreadsheet_id", spreadsheet_id)
        if sheet_name:
            db.set_setting("gsheet_sheet_name", sheet_name)
        if timezone_offset_msk is not None:
            db.set_setting("timezone_offset_msk", str(int(timezone_offset_msk)))
        db.set_setting("cdn_base_url", cdn_base_url)
            
        if credentials_json:
            try:
                json.loads(credentials_json)
                db.set_setting("gsheet_credentials_json", credentials_json)
            except json.JSONDecodeError:
                return web.json_response({"status": "error", "message": "Поле приватного ключа должно быть валидным JSON-файлом!"}, status=400)
                
        return web.json_response({"status": "ok"})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)

@routes.post('/api/settings/test')
async def test_settings_api(request):
    """Проверяет подключение к Google Sheets API."""
    try:
        data = await request.json()
        spreadsheet_id = data.get("gsheet_spreadsheet_id", "").strip()
        credentials_json = data.get("gsheet_credentials_json", "").strip()
        
        if not credentials_json:
            credentials_json = db.get_setting("gsheet_credentials_json", "")
            
        if not spreadsheet_id or not credentials_json:
            return web.json_response({"status": "error", "message": "Необходимо указать ID таблицы и загрузить JSON-ключ!"}, status=400)
            
        token = await asyncio.get_running_loop().run_in_executor(
            None, get_auth_token, credentials_json
        )
        
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"
        headers = {
            "Authorization": f"Bearer {token}"
        }
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    spreadsheet_data = await resp.json()
                    title = spreadsheet_data.get("properties", {}).get("title", "Без названия")
                    return web.json_response({"status": "ok", "message": f"Соединение успешно установлено! Найдена таблица: \"{title}\""})
                else:
                    err_msg = await resp.text()
                    try:
                        err_json = json.loads(err_msg)
                        msg = err_json.get("error", {}).get("message", err_msg)
                    except Exception:
                        msg = err_msg
                    return web.json_response({"status": "error", "message": f"Ошибка Google Sheets API ({resp.status}): {msg}"}, status=400)
                    
    except Exception as e:
        return web.json_response({"status": "error", "message": f"Ошибка авторизации: {str(e)}"}, status=500)

# --- Инициализация и запуск сервисов ---
async def main() -> None:
    # 1. Запуск Web-сервера aiohttp
    app = web.Application()
    
    # Регистрация раздачи загруженных медиа-файлов
    app.router.add_static('/media/', path=MEDIA_DIR, name='media')
    
    app.add_routes(routes)
    
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, WEBAPP_HOST, WEBAPP_PORT)
    await site.start()
    logging.info(f"Панель администратора запущена на http://{WEBAPP_HOST}:{WEBAPP_PORT}")
    
    # 2. Запуск фонового планировщика отправки воронки
    asyncio.create_task(funnel_scheduler_loop())
    
    # 3. Запуск polling-процесса Telegram-бота
    logging.info("Бот автоворонки успешно запущен и готов к работе!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Бот остановлен.")
