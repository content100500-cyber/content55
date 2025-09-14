# -*- coding: utf-8 -*-

# =============================================================================
# --- 1. ИМПОРТЫ ---
# =============================================================================
import asyncio
import json
import logging
import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from io import BytesIO

# ВАЖНО: Установите библиотеку Pillow: pip install Pillow
from PIL import Image

import requests
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from openai import OpenAI
from telethon import TelegramClient
from telethon.errors import ChannelPrivateError
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument
from aiogram.enums import ChatMemberStatus
from dotenv import load_dotenv
from tenacity import retry, stop_after_attempt, wait_fixed
from aiogram.filters import Command
from tabulate import tabulate
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

load_dotenv()

from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

# =============================================================================
# --- 2. КОНФИГУРАЦИЯ ---
# =============================================================================
# Вставьте сюда ваши данные
TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY')
OPENAI_BASE_URL = os.getenv('OPENAI_BASE_URL')
API_ID = os.getenv('API_ID')
API_HASH = os.getenv('API_HASH')
GOOGLE_API_KEY = os.getenv('GOOGLE_API_KEY')
GOOGLE_CSE_ID = os.getenv('GOOGLE_CSE_ID')

# Webhook settings
RUN_MODE = os.getenv('RUN_MODE', 'polling')
WEBHOOK_HOST = os.getenv('WEBHOOK_HOST')
WEBHOOK_PATH = os.getenv('WEBHOOK_PATH')
WEB_SERVER_PORT = int(os.getenv('WEB_SERVER_PORT', 8080))

# Настройки путей
DB_PATH = 'data/bot_data.db'
SESSION_PATH = 'session/user_session'
MEDIA_DIR = 'media'
CHANNEL_PHOTOS_DIR = 'data/channel_photos'
SCHEDULER_TIMEZONE = "Asia/Novokuznetsk"

# =============================================================================
# --- 3. СОЗДАНИЕ ДИРЕКТОРИЙ И ЛОГГИРОВАНИЕ ---
# =============================================================================
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
os.makedirs(MEDIA_DIR, exist_ok=True)
os.makedirs(os.path.dirname(SESSION_PATH), exist_ok=True)
os.makedirs(CHANNEL_PHOTOS_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s - %(levelname)s - %(name)s - %(message)s',
    handlers=[
        logging.FileHandler("bot.log", encoding='utf-8'),
        logging.StreamHandler()
    ]
)

# =============================================================================
# --- 4. ШАБЛОНЫ ПРОМПТОВ ---
# =============================================================================
POST_TEMPLATE = """
Ты — SMM-специалист с 10-летним опытом. Твоя задача — написать текст для поста в Telegram-канал.
Используй только эти HTML-теги для форматирования: <b>, <i>, <u>, <s>, <code>, <pre>, <a href="...">.
Пост должен быть не длиннее 850 символов.
Пиши только сам текст поста, без лишних вступлений и комментариев.
Вот информация для поста:
- Стиль поста: {style}
- Цель поста: {goal}
- Детальное описание целевой аудитории (используй эту информацию для стиля и содержания): 
{audience}
- Основная тема (промпт): {prompt}
- Призыв к действию: {cta}
- Ссылка для вставки в пост: {link}

ВАЖНО: Весь текст поста должен быть написан на этом языке: {language}.
"""
EMOJI_HASHTAG_TEMPLATE = """
Добавь в начало и в середину текста эмодзи, которые подходят по смыслу.
В конец текста добавь 3-5 релевантных хештега.
Не меняй сам текст.
Исходный текст:
"{text}"
"""
PARAPHRASE_TEMPLATE = """
Ты — профессиональный рерайтер. Твоя задача — перефразировать следующий текст, сохранив его основной смысл, но адаптировав стиль и подачу под конкретную целевую аудиторию.
Используй синонимы, измени порядок слов, но не теряй ключевую идею.
Используй только HTML-теги для форматирования: <b>, <i>, <u>, <s>, <code>, <pre>, <a href="...">.
Новый текст должен быть не длиннее 850 символов.
Пиши только сам перефразированный текст, без лишних вступлений.

Вот информация для работы:
- Целевая аудитория, для которой нужно адаптировать текст: {audience}
- Оригинальный текст: "{text}"

ВАЖНО: Весь перефразированный текст должен быть на этом языке: {language}.
"""
IMAGE_PROMPT_TEMPLATE = "Напиши короткий, но детальный промпт на английском языке для генерации изображения в нейросети (например, Midjourney или DALL-E). Промпт должен идеально соответствовать содержанию и настроению следующего текста:\n\n{text}"
SEARCH_QUERY_TEMPLATE = "Создай 3-4 ключевых слова на русском языке для поиска изображения в Google Images, которые наилучшим образом отражают суть этого текста:\n\n{text}"

CAMPAIGN_PROMPT_TEMPLATE = """
Ты — SMM-стратег. Тебе нужно создать контент-план для Telegram-кампании.
Верни результат в виде чистого JSON-массива строк, где каждая строка — это готовый текст для поста.
Не добавляй ничего лишнего, только JSON.

**Информация о кампании:**
- **Основная тема:** {theme}
- **Количество постов:** {post_count}
- **Целевая аудитория:** {audience}
- **Стиль:** {style}
- **Язык:** {language}

**Пример ответа:**
[
  "Текст для первого поста...",
  "Текст для второго поста с развитием темы...",
  "Текст для третьего поста с призывом к действию..."
]
"""

# =============================================================================
# --- 5. ГЛОБАЛЬНЫЕ ОБЪЕКТЫ И КЛИЕНТЫ API ---
# =============================================================================
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
bot = Bot(token=TELEGRAM_TOKEN, default=DefaultBotProperties(parse_mode='HTML'))
scheduler = AsyncIOScheduler(timezone=SCHEDULER_TIMEZONE)
tg_client = TelegramClient(SESSION_PATH, API_ID, API_HASH)
telethon_lock = asyncio.Lock()
import httpx

openai_client = OpenAI(api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL, http_client=httpx.Client(verify=False))
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cursor = conn.cursor()


# =============================================================================
# --- 6. СОСТОЯНИЯ FSM ---
# =============================================================================
class RegisterChannel(StatesGroup):
    getting_post = State()
    getting_link = State()
    getting_photos = State()
    getting_audience_profession = State()
    getting_audience_location = State()
    getting_audience_age = State()
    getting_audience_interests = State()
    getting_channel_goal = State()
    getting_language = State()


class CreatePost(StatesGroup):
    source_choice = State()
    goal = State()
    audience = State()
    style = State()
    prompt = State()
    cta = State()
    link = State()
    variant_selection = State()  # New state for variant selection
    media_choice = State()
    media_upload = State()
    confirm = State()
    schedule_time = State()


class CampaignCreation(StatesGroup):
    channel_choice = State()
    theme = State()
    post_count = State()
    media_method = State()
    manual_confirmation = State()
    start_time = State()
    confirm = State()


class SpyingCampaign(StatesGroup):
    target_channel = State()
    source_channel = State()
    media_option = State()
    manual_confirmation = State()
    confirm = State()


class CopyPost(StatesGroup):
    link_input = State()
    action_choice = State()  # Choose between "list last posts" or "search"
    keyword_prompt = State()  # Ask for search keywords
    post_choice = State()
    media_choice = State()
    media_upload = State()
    confirm = State()
    schedule_time = State()


from translations import translations


# =============================================================================
# --- 7. ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ (API, DB, HTML) ---
# =============================================================================
def get_text(text_key: str, lang_code: str = 'ru') -> str:
    """
    Возвращает переведенный текст по ключу и языковому коду.
    Поддерживает fallback на 'en', если язык не найден, и на 'ru', если ключ не найден.
    """
    # Выбираем словарь для языка, если его нет - используем английский как запасной
    lang_dict = translations.get(lang_code, translations['en'])
    # Получаем текст. Если ключа нет в выбранном языке, ищем его в русском (основном)
    return lang_dict.get(text_key, translations['ru'].get(text_key, f"_{text_key}_"))


def setup_database():
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS channels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        channel_name TEXT NOT NULL,
        channel_id TEXT NOT NULL UNIQUE,
        description TEXT,
        link TEXT,
        avatar BLOB,
        audience_profession TEXT,
        audience_location TEXT,
        audience_age TEXT,
        audience_interests TEXT,
        channel_goal TEXT,
        language TEXT
    )''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS channel_photos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, channel_db_id INTEGER, photo_path TEXT,
        FOREIGN KEY (channel_db_id) REFERENCES channels (id)
    )''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS scheduled_posts (
        id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, channel_id TEXT NOT NULL,
        text TEXT, media TEXT, schedule_time TEXT NOT NULL,
        media_json TEXT
    )''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS published_posts (
        id TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        channel_id TEXT NOT NULL,
        text TEXT,
        media TEXT,
        publish_time TEXT NOT NULL,
        rating INTEGER
    )''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS analytics_data (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        member_count INTEGER
    )''')
    cursor.execute("DROP TABLE IF EXISTS campaigns")
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS campaigns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        channel_id TEXT NOT NULL,
        theme TEXT,
        post_count INTEGER,
        media_method TEXT,
        manual_confirmation BOOLEAN,
        start_time TEXT,
        status TEXT,
        current_post_index INTEGER DEFAULT 0,
        uploaded_media_json TEXT
    )''')
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS spying_campaigns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        target_channel_id TEXT NOT NULL,
        source_channel_link TEXT NOT NULL,
        manual_confirmation BOOLEAN,
        media_option TEXT,
        last_processed_post_id INTEGER,
        is_active BOOLEAN DEFAULT 1
    )''')
    conn.commit()


@retry(stop=stop_after_attempt(3), wait=wait_fixed(2))
async def generate_with_openai(prompt_text, model="gpt-3.5-turbo"):
    try:
        logging.info(f"Вызов OpenAI API с моделью {model}...")
        response = await asyncio.to_thread(
            openai_client.chat.completions.create,
            model=model, messages=[{"role": "user", "content": prompt_text}], n=1
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        logging.error(f"Ошибка при обращении к OpenAI: {e}")
        return None


@retry(stop=stop_after_attempt(3), wait=wait_fixed(2))
async def generate_multiple_variants(prompt_text, n, model="gpt-3.5-turbo"):
    """
    Генерирует `n` вариантов текста, делая `n` отдельных запросов к API.
    Это обходной путь для API-провайдеров, которые не поддерживают параметр n > 1.
    """
    logging.info(f"Запуск генерации {n} вариантов через отдельные запросы...")
    tasks = []
    for _ in range(n):
        # Каждый вызов generate_with_openai - это отдельный запрос
        tasks.append(generate_with_openai(prompt_text, model))

    try:
        variants = await asyncio.gather(*tasks)
        # Отфильтровываем None в случае ошибки в одном из запросов
        successful_variants = [v for v in variants if v is not None]
        logging.info(f"Успешно сгенерировано {len(successful_variants)} из {n} вариантов.")
        return successful_variants
    except Exception as e:
        logging.error(f"Ошибка при выполнении нескольких запросов к OpenAI: {e}")
        return None


@retry(stop=stop_after_attempt(3), wait=wait_fixed(2))
async def generate_image_with_openai(prompt, model="dall-e-3", size="1024x1024", n=1):
    try:
        logging.info(f"Вызов DALL-E API с промптом: {prompt[:50]}...")
        response = await asyncio.to_thread(
            openai_client.images.generate, model=model, prompt=prompt, n=n, size=size
        )
        return response.data[0].url
    except Exception as e:
        logging.error(f"Ошибка генерации изображения: {e}")
        return None


@retry(stop=stop_after_attempt(3), wait=wait_fixed(2))
async def search_google_image(query):
    """
    Ищет изображение в Google, проверяя MIME-тип и расширение файла, чтобы убедиться, что это прямое изображение.
    """
    VALID_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.webp')
    try:
        logging.info(f"Вызов Google Search API с запросом: {query}")
        url = "https://www.googleapis.com/customsearch/v1"
        params = {
            'key': GOOGLE_API_KEY,
            'cx': GOOGLE_CSE_ID,
            'q': query,
            'searchType': 'image',
            'num': 5,  # Запрашиваем 5 результатов для повышения шансов
            'safe': 'high'
        }

        response = await asyncio.to_thread(requests.get, url, params=params, timeout=10)
        response.raise_for_status()
        data = response.json()
        items = data.get('items', [])

        # Ищем первый результат, который является изображением
        for item in items:
            mime_type = item.get('mime', '')
            link = item.get('link', '')

            # Проверяем и MIME-тип, и расширение файла
            if mime_type.startswith('image/') and link.lower().endswith(VALID_EXTENSIONS):
                logging.info(f"Найдено подходящее изображение: {link} (MIME: {mime_type})")
                return link

        logging.warning(f"Google API не вернул подходящих изображений для запроса: {query}")
        return None

    except requests.exceptions.HTTPError as http_err:
        logging.error(f"HTTP ошибка при поиске в Google: {http_err} - {http_err.response.text}")
        return None
    except requests.exceptions.RequestException as e:
        # For other network issues like timeouts, connection errors
        logging.error(f"Ошибка сети при поиске в Google: {e}")
        return None
    except Exception as e:
        # For other errors like JSON decoding
        logging.error(f"Неожиданная ошибка при поиске в Google: {e}")
        return None


@retry(stop=stop_after_attempt(3), wait=wait_fixed(2))
async def download_and_clean_image(url):
    """
    Скачивает, проверяет и очищает изображение с помощью Pillow.
    Это решает проблему IMAGE_PROCESS_FAILED и ошибки 403 Forbidden.
    """
    try:
        logging.info(f"Скачивание изображения по URL: {url}")
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        }
        response = requests.get(url, stream=True, timeout=15, headers=headers)
        response.raise_for_status()

        # Читаем изображение в память
        image_data = BytesIO(response.content)

        # Открываем через Pillow для валидации и конвертации
        with Image.open(image_data) as img:
            # Конвертируем в RGB, чтобы избежать проблем с палитрой (PNG) или прозрачностью
            img = img.convert("RGB")

            # Сохраняем в новый буфер в формате JPEG
            output_buffer = BytesIO()
            img.save(output_buffer, format='JPEG')
            output_buffer.seek(0)

            # Сохраняем очищенный файл на диск
            file_path = os.path.join(MEDIA_DIR, f"{uuid.uuid4()}.jpg")
            with open(file_path, 'wb') as f:
                f.write(output_buffer.read())

            return file_path

    except requests.RequestException as e:
        logging.error(f"Ошибка скачивания файла: {e}")
        return None
    except Exception as e:
        # Эта ошибка сработает, если Pillow не сможет открыть файл (например, это не картинка)
        logging.error(f"Ошибка обработки изображения с помощью Pillow: {e}")
        return None


def clean_html(text):
    """
    Очищает текст от неподдерживаемых HTML-тегов, заменяя их на переносы строк,
    чтобы избежать ошибок парсинга в Telegram.
    """
    # Заменяем <p> и <br> теги на переносы строк
    text = re.sub(r'<p.*?>', '', text)  # Удаляем открывающий <p> тег, даже с атрибутами
    text = text.replace('</p>', '\n')
    text = text.replace('<br>', '\n').replace('<br/>', '\n')
    return text.strip()


# =============================================================================
# --- 8. ФУНКЦИИ ПУБЛИКАЦИИ И ПЛАНИРОВЩИКА ---
# =============================================================================
async def send_post_to_channel(channel_id, text, media_paths):
    cleaned_text = clean_html(text)
    if not media_paths:
        await bot.send_message(chat_id=channel_id, text=cleaned_text)
        return
    media_group = []
    try:
        first_media = types.InputMediaPhoto(media=types.FSInputFile(media_paths[0]), caption=cleaned_text)
        media_group.append(first_media)
        for path in media_paths[1:]:
            media_group.append(types.InputMediaPhoto(media=types.FSInputFile(path)))
        await bot.send_media_group(chat_id=channel_id, media=media_group)
    except TelegramBadRequest as e:
        if "can't be sent in a media group" in e.message or len(media_paths) == 1:
            await bot.send_photo(chat_id=channel_id, photo=types.FSInputFile(media_paths[0]), caption=cleaned_text)
        else:
            raise e


async def send_confirmation_job(post_id):
    logging.info(f"Отправка запроса на подтверждение для поста {post_id}")
    cursor.execute("SELECT user_id FROM scheduled_posts WHERE id=?", (post_id,))
    post_data = cursor.fetchone()
    if post_data:
        user_id = post_data[0]

        await bot.send_message(user_id, get_text('campaign_manual_confirmation_prompt', 'ru'))

        builder = InlineKeyboardBuilder()
        builder.button(text=get_text('publish_now_button', 'ru'), callback_data=f"publish_confirmed_{post_id}")
        await bot.send_message(user_id, "Опубликовать этот пост?", reply_markup=builder.as_markup())


@dp.callback_query(F.data.startswith("publish_confirmed_"))
async def publish_confirmed_post(callback: types.CallbackQuery):
    post_id = callback.data.split("_")[-1]
    await publish_post_job(post_id)
    await callback.message.edit_text("Пост опубликован!")

    # For regular campaigns, schedule the next post
    cursor.execute("SELECT campaign_id, post_order FROM campaign_posts WHERE id=?", (post_id,))
    data = cursor.fetchone()
    if data:
        campaign_id, post_index = data
        await schedule_next_post(campaign_id, post_index + 1)
    else:
        logging.info(
            f"Post {post_id} from a spying campaign was manually published. The scheduler will handle the next post.")


async def schedule_next_post(campaign_id: int, next_post_index: int):
    cursor.execute("SELECT post_count, start_time FROM campaigns WHERE id=?", (campaign_id,))
    camp_data = cursor.fetchone()
    if camp_data and next_post_index < camp_data[0]:
        post_count, start_time_iso = camp_data
        start_time = datetime.fromisoformat(start_time_iso)
        # Assuming a fixed interval of 1 day for simplicity
        next_schedule_time = start_time + timedelta(days=next_post_index)
        scheduler.add_job(generate_single_campaign_post, 'date', run_date=next_schedule_time,
                          args=[campaign_id, next_post_index], id=f"campaign_{campaign_id}_post_{next_post_index}")
        logging.info(f"Scheduled next post for campaign {campaign_id} at {next_schedule_time}")
    else:
        cursor.execute("UPDATE campaigns SET status='completed' WHERE id=?", (campaign_id,))
        conn.commit()
        logging.info(f"Campaign {campaign_id} completed.")


async def publish_post_job(post_id):
    logging.info(f"Выполняется запланированная задача для поста {post_id}")
    cursor.execute("SELECT user_id, channel_id, text, media FROM scheduled_posts WHERE id=?", (post_id,))
    post_data = cursor.fetchone()
    if post_data:
        user_id, channel_id, text, media_json = post_data
        media_paths = json.loads(media_json) if media_json else []
        try:
            await send_post_to_channel(channel_id, text, media_paths)
            await bot.send_message(user_id,
                                   f"✅ Ваш запланированный пост в канале (ID: {channel_id}) был успешно опубликован!")
        except Exception as e:
            await bot.send_message(user_id,
                                   f"⚠️ Не удалось опубликовать ваш запланированный пост в канале (ID: {channel_id}).\nПричина: {e}")
        finally:
            cursor.execute("DELETE FROM scheduled_posts WHERE id=?", (post_id,))
            conn.commit()
            for path in media_paths:
                if os.path.exists(path): os.remove(path)


async def send_reminder_job(user_id, channel_id):
    # We don't know the user's language here, so we default to Russian.
    # A more advanced implementation would store user language preference in a separate table.
    try:
        await bot.send_message(
            user_id,
            get_text('reminder_message', 'ru').format(channel_id=channel_id),
            parse_mode="Markdown"
        )
    except Exception as e:
        logging.error(f"Не удалось отправить напоминание пользователю {user_id}: {e}")


def load_scheduled_jobs():
    now = datetime.now(scheduler.timezone)

    # Load direct publication jobs
    cursor.execute("SELECT id, user_id, channel_id, schedule_time FROM scheduled_posts")
    post_jobs = cursor.fetchall()
    for job_id, user_id, channel_id, schedule_time_iso in post_jobs:
        schedule_time = datetime.fromisoformat(schedule_time_iso)
        if schedule_time.tzinfo is None:
            schedule_time = scheduler.timezone.localize(schedule_time)
        if schedule_time < now:
            cursor.execute("DELETE FROM scheduled_posts WHERE id=?", (job_id,))
        else:
            scheduler.add_job(publish_post_job, 'date', run_date=schedule_time, args=[job_id], id=job_id)
            reminder_time = schedule_time - timedelta(hours=1)
            if reminder_time > now:
                scheduler.add_job(
                    send_reminder_job, 'date', run_date=reminder_time,
                    args=[user_id, channel_id], id=f"{job_id}_reminder"
                )

    conn.commit()


# =============================================================================
# --- 9. ОБРАБОТЧИКИ (ХЕНДЛЕРЫ) ---
# =============================================================================

# --- Общие и управление каналами ---
@dp.message(CommandStart())
async def start(message: types.Message, state: FSMContext):
    await state.clear()
    lang = message.from_user.language_code
    builder = ReplyKeyboardBuilder()
    builder.row(
        types.KeyboardButton(text=get_text('create_post', lang)),
        types.KeyboardButton(text=get_text('copy_post', lang))
    )
    builder.row(
        types.KeyboardButton(text=get_text('my_channels', lang)),
        types.KeyboardButton(text=get_text('analytics_button', lang))
    )
    builder.row(
        types.KeyboardButton(text=get_text('create_campaign_button', lang)),
        types.KeyboardButton(text=get_text('create_spying_campaign_button', lang))
    )
    builder.row(
        types.KeyboardButton(text=get_text('manage_campaigns_button', lang))
    )
    await message.answer(get_text('welcome', lang), reply_markup=builder.as_markup(resize_keyboard=True))


@dp.message(F.text.in_([get_text('my_channels', 'ru'), get_text('my_channels', 'en')]))
async def my_channels(message: types.Message):
    user_id = message.from_user.id
    lang = message.from_user.language_code
    cursor.execute("SELECT channel_name, channel_id FROM channels WHERE user_id=?", (user_id,))
    channels = cursor.fetchall()
    builder = InlineKeyboardBuilder()
    if channels:
        text = get_text('your_registered_channels', lang)
        for name, ch_id in channels:
            builder.button(text=f"❌ {name}", callback_data=f"delete_channel_{ch_id}")
    else:
        text = get_text('no_channels_registered', lang)
    builder.button(text=get_text('register_new_channel_button', lang), callback_data="register_channel_start")
    builder.adjust(1)
    await message.answer(text, reply_markup=builder.as_markup())


@dp.message(Command("calendar"))
async def show_calendar(message: types.Message):
    user_id = message.from_user.id
    lang = message.from_user.language_code

    cursor.execute(
        "SELECT schedule_time, channel_id, text FROM scheduled_posts WHERE user_id=? ORDER BY schedule_time ASC",
        (user_id,))
    posts = cursor.fetchall()

    if not posts:
        await message.answer(get_text('calendar_no_posts', lang))
        return

    await message.answer(get_text('calendar_header', lang), parse_mode="Markdown")

    headers = [
        get_text('calendar_col_date', lang),
        get_text('calendar_col_channel', lang),
        get_text('calendar_col_text', lang)
    ]

    table_data = []
    for post in posts:
        schedule_time, channel_id, text = post
        # Format date and truncate text for readability
        formatted_time = datetime.fromisoformat(schedule_time).strftime('%Y-%m-%d %H:%M')
        truncated_text = (text[:40] + '...') if len(text) > 40 else text
        table_data.append([formatted_time, channel_id, truncated_text.replace('\n', ' ')])

    # Generate table using tabulate
    table = tabulate(table_data, headers=headers, tablefmt="grid")

    await message.answer(f"<pre>{table}</pre>", parse_mode="HTML")


# --- Spying Campaigns ---
@dp.message(
    F.text.in_([get_text('create_spying_campaign_button', 'ru'), get_text('create_spying_campaign_button', 'en')]))
async def spying_campaign_start(message: types.Message, state: FSMContext):
    await state.set_state(SpyingCampaign.target_channel)
    await select_channel_for_action(message, "spying")


@dp.callback_query(F.data.startswith("channel_selected_spying_"))
async def spying_campaign_target_channel_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    channel_id = callback.data.split("_")[-1]
    await state.update_data(target_channel_id=channel_id)
    await state.set_state(SpyingCampaign.source_channel)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('spying_campaign_ask_source_channel', lang),
                                     reply_markup=builder.as_markup())


@dp.message(SpyingCampaign.source_channel, F.text.startswith("https://t.me/"))
async def spying_campaign_source_channel_entered(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(source_channel_link=message.text)
    await state.set_state(SpyingCampaign.media_option)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('media_original_button', lang), callback_data="spying_media_original")
    builder.button(text=get_text('media_generate_button', lang), callback_data="spying_media_generate")
    builder.button(text=get_text('media_search_button', lang), callback_data="spying_media_search")
    builder.button(text=get_text('media_none_button', lang), callback_data="spying_media_none")
    builder.button(text=get_text('back', lang), callback_data="back_to_source_channel")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(1)
    await message.answer(get_text('spying_campaign_ask_media_option', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data.startswith("spying_media_"))
async def spying_campaign_media_option_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    media_option = callback.data.split("_")[-1]
    await state.update_data(media_option=media_option)
    await state.set_state(SpyingCampaign.manual_confirmation)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('yes', lang), callback_data="spying_manual_confirmation_yes")
    builder.button(text=get_text('no', lang), callback_data="spying_manual_confirmation_no")
    builder.button(text=get_text('back', lang), callback_data="back_to_media_option")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2, 2)
    await callback.message.edit_text(get_text('spying_campaign_ask_manual_confirmation', lang),
                                     reply_markup=builder.as_markup())


@dp.callback_query(F.data.startswith("spying_manual_confirmation_"))
async def spying_campaign_manual_confirmation_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    manual_confirmation = callback.data.split("_")[-1] == "yes"
    await state.update_data(manual_confirmation=manual_confirmation)
    await state.set_state(SpyingCampaign.confirm)
    data = await state.get_data()
    summary = (
        f"**Проверьте настройки следящей кампании:**\n\n"
        f"- **Целевой канал:** {data['target_channel_id']}\n"
        f"- **Исходный канал:** {data['source_channel_link']}\n"
        f"- **Опция медиа:** {data['media_option']}\n"
        f"- **Ручное подтверждение:** {'Да' if data['manual_confirmation'] else 'Нет'}"
    )
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('spying_campaign_confirm_button', lang), callback_data="spying_campaign_confirm")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(summary, reply_markup=builder.as_markup(), parse_mode="Markdown")


@dp.callback_query(F.data == "spying_campaign_confirm", StateFilter(SpyingCampaign.confirm))
async def spying_campaign_confirm(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await callback.message.edit_text(get_text('spying_campaign_launching', lang))
    data = await state.get_data()
    user_id = callback.from_user.id

    try:
        cursor.execute(
            """INSERT INTO spying_campaigns (user_id, target_channel_id, source_channel_link, manual_confirmation, media_option)
               VALUES (?, ?, ?, ?, ?)""",
            (
                user_id, data['target_channel_id'], data['source_channel_link'],
                data['manual_confirmation'], data['media_option']
            )
        )
        conn.commit()

        await callback.message.edit_text(get_text('spying_campaign_launched_successfully', lang))
        await state.clear()
    except Exception as e:
        logging.error(f"Ошибка при запуске следящей кампании: {e}")
        await callback.message.edit_text(get_text('spying_campaign_launch_error', lang))
        await state.clear()


# --- Campaign Management ---
@dp.message(F.text.in_([get_text('manage_campaigns_button', 'ru'), get_text('manage_campaigns_button', 'en')]))
async def manage_campaigns(message: types.Message):
    user_id = message.from_user.id
    lang = message.from_user.language_code

    cursor.execute("SELECT id, theme, status FROM campaigns WHERE user_id=?", (user_id,))
    regular_campaigns = cursor.fetchall()

    cursor.execute("SELECT id, source_channel_link, is_active FROM spying_campaigns WHERE user_id=?", (user_id,))
    spying_campaigns = cursor.fetchall()

    if not regular_campaigns and not spying_campaigns:
        await message.answer(get_text('no_active_campaigns', lang))
        return

    builder = InlineKeyboardBuilder()
    if regular_campaigns:
        await message.answer("<b>Обычные кампании:</b>")
        for camp_id, theme, status in regular_campaigns:
            text = f"Тема: {theme} (Статус: {status})"
            builder.button(text=f"Удалить: {theme}", callback_data=f"delete_campaign_{camp_id}")
            # Pause/Resume logic for regular campaigns is complex due to scheduler jobs, skipping for now.
        await message.answer(text, reply_markup=builder.as_markup())

    if spying_campaigns:
        await message.answer("<b>Следящие кампании:</b>")
        builder = InlineKeyboardBuilder()
        for camp_id, source_link, is_active in spying_campaigns:
            status_text = "Активна" if is_active else "На паузе"
            action_text = "Приостановить" if is_active else "Возобновить"
            action_callback = "pause" if is_active else "resume"

            text = f"Канал: {source_link} (Статус: {status_text})"
            builder.button(text=f"{action_text}: {source_link}", callback_data=f"{action_callback}_spying_{camp_id}")
            builder.button(text=f"Удалить: {source_link}", callback_data=f"delete_spying_{camp_id}")
        await message.answer(text, reply_markup=builder.as_markup())


# --- Campaign Management ---
@dp.message(F.text.in_([get_text('manage_campaigns_button', 'ru'), get_text('manage_campaigns_button', 'en')]))
async def manage_campaigns(message: types.Message):
    user_id = message.from_user.id
    lang = message.from_user.language_code

    cursor.execute("SELECT id, theme, status FROM campaigns WHERE user_id=?", (user_id,))
    regular_campaigns = cursor.fetchall()

    cursor.execute("SELECT id, source_channel_link, is_active FROM spying_campaigns WHERE user_id=?", (user_id,))
    spying_campaigns = cursor.fetchall()

    if not regular_campaigns and not spying_campaigns:
        await message.answer(get_text('no_active_campaigns', lang))
        return

    if regular_campaigns:
        await message.answer("<b>Обычные кампании:</b>")
        for camp_id, theme, status in regular_campaigns:
            builder = InlineKeyboardBuilder()
            text = f"Тема: {theme} (Статус: {status})"
            builder.button(text=f"Удалить: {theme}", callback_data=f"delete_campaign_{camp_id}")
            # Pause/Resume logic for regular campaigns is complex due to scheduler jobs, skipping for now.
            await message.answer(text, reply_markup=builder.as_markup())

    if spying_campaigns:
        await message.answer("<b>Следящие кампании:</b>")
        for camp_id, source_link, is_active in spying_campaigns:
            builder = InlineKeyboardBuilder()
            status_text = "Активна" if is_active else "На паузе"
            action_text = "Приостановить" if is_active else "Возобновить"
            action_callback = "pause_spying" if is_active else "resume_spying"

            text = f"Канал: {source_link} (Статус: {status_text})"
            builder.button(text=f"{action_text}", callback_data=f"{action_callback}_{camp_id}")
            builder.button(text="Удалить", callback_data=f"delete_spying_{camp_id}")
            await message.answer(text, reply_markup=builder.as_markup())


@dp.callback_query(F.data.startswith("pause_spying_"))
async def pause_spying_campaign(callback: types.CallbackQuery):
    camp_id = int(callback.data.split("_")[-1])
    cursor.execute("UPDATE spying_campaigns SET is_active = 0 WHERE id = ?", (camp_id,))
    conn.commit()
    await callback.answer("Кампания приостановлена.")
    await manage_campaigns(callback.message)


@dp.callback_query(F.data.startswith("resume_spying_"))
async def resume_spying_campaign(callback: types.CallbackQuery):
    camp_id = int(callback.data.split("_")[-1])
    cursor.execute("UPDATE spying_campaigns SET is_active = 1 WHERE id = ?", (camp_id,))
    conn.commit()
    await callback.answer("Кампания возобновлена.")
    await manage_campaigns(callback.message)


@dp.callback_query(F.data.startswith("delete_campaign_"))
async def delete_campaign(callback: types.CallbackQuery):
    camp_id = int(callback.data.split("_")[-1])
    # First, find all scheduled posts for this campaign to remove them from the scheduler
    cursor.execute("SELECT id FROM scheduled_posts WHERE id LIKE ?", (f"campaign_{camp_id}_post_%",))
    jobs_to_remove = cursor.fetchall()
    for (job_id,) in jobs_to_remove:
        try:
            scheduler.remove_job(job_id)
        except Exception as e:
            logging.warning(f"Could not remove job {job_id} from scheduler: {e}")

    # Then, delete the campaign and its posts from the database
    cursor.execute("DELETE FROM campaigns WHERE id=?", (camp_id,))
    cursor.execute("DELETE FROM scheduled_posts WHERE id LIKE ?", (f"campaign_{camp_id}_post_%",))
    conn.commit()
    await callback.answer("Кампания удалена.")
    await manage_campaigns(callback.message)


@dp.callback_query(F.data.startswith("delete_spying_"))
async def delete_spying_campaign(callback: types.CallbackQuery):
    camp_id = int(callback.data.split("_")[-1])
    cursor.execute("DELETE FROM spying_campaigns WHERE id=?", (camp_id,))
    conn.commit()
    await callback.answer("Следящая кампания удалена.")
    await manage_campaigns(callback.message)


# --- Кампании ---

@dp.message(F.text.in_([get_text('create_campaign_button', 'ru'), get_text('create_campaign_button', 'en')]))
async def campaign_start(message: types.Message, state: FSMContext):
    await state.set_state(CampaignCreation.channel_choice)
    await select_channel_for_action(message, "campaign")


@dp.callback_query(F.data.startswith("channel_selected_campaign_"))
async def campaign_channel_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    channel_id = callback.data.split("_")[-1]
    await state.update_data(target_channel_id=channel_id)
    await state.set_state(CampaignCreation.theme)

    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('campaign_ask_theme', lang), reply_markup=builder.as_markup())


@dp.message(CampaignCreation.theme, F.text)
async def campaign_theme_entered(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(campaign_theme=message.text)
    await state.set_state(CampaignCreation.post_count)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_campaign_theme")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await message.answer(get_text('campaign_ask_post_count', lang), reply_markup=builder.as_markup())


@dp.message(CampaignCreation.post_count, F.text)
async def campaign_post_count_entered(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    try:
        count = int(message.text)
        if not 3 <= count <= 30:
            raise ValueError
        await state.update_data(campaign_post_count=count)
        await state.set_state(CampaignCreation.media_method)
        builder = InlineKeyboardBuilder()
        builder.button(text=get_text('media_generate_button', lang), callback_data="media_method_generate")
        builder.button(text=get_text('media_search_button', lang), callback_data="media_method_search")
        builder.button(text=get_text('media_none_button', lang), callback_data="media_method_none")
        builder.button(text=get_text('back', lang), callback_data="back_to_campaign_post_count")
        builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
        builder.adjust(1)
        await message.answer(get_text('campaign_ask_media_method', lang), reply_markup=builder.as_markup())
    except (ValueError, TypeError):
        await message.answer(get_text('campaign_invalid_post_count', lang))


@dp.callback_query(F.data.startswith("media_method_"))
async def campaign_media_method_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    media_method = callback.data.split("_")[-1]
    await state.update_data(media_method=media_method)
    await state.set_state(CampaignCreation.manual_confirmation)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('yes', lang), callback_data="manual_confirmation_yes")
    builder.button(text=get_text('no', lang), callback_data="manual_confirmation_no")
    builder.button(text=get_text('back', lang), callback_data="back_to_media_method")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2, 2)
    await callback.message.edit_text(get_text('campaign_ask_manual_confirmation', lang),
                                     reply_markup=builder.as_markup())


@dp.callback_query(F.data.startswith("manual_confirmation_"))
async def campaign_manual_confirmation_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    manual_confirmation = callback.data.split("_")[-1] == "yes"
    await state.update_data(manual_confirmation=manual_confirmation)
    await state.set_state(CampaignCreation.start_time)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_manual_confirmation")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('campaign_ask_start_time', lang), reply_markup=builder.as_markup())


@dp.message(CampaignCreation.start_time, F.text)
async def campaign_start_time_entered(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    try:
        start_time = datetime.strptime(message.text, "%Y-%m-%d %H:%M")
        localized_start_time = scheduler.timezone.localize(start_time)
        if localized_start_time < datetime.now(scheduler.timezone):
            await message.answer(get_text('schedule_invalid_date', lang))
            return
        await state.update_data(campaign_start_time=localized_start_time.isoformat())
        await state.set_state(CampaignCreation.confirm)
        data = await state.get_data()
        summary = (
            f"**Проверьте настройки кампании:**\n\n"
            f"- **Тема:** {data['campaign_theme']}\n"
            f"- **Количество постов:** {data['campaign_post_count']}\n"
            f"- **Метод медиа:** {data['media_method']}\n"
            f"- **Ручное подтверждение:** {'Да' if data['manual_confirmation'] else 'Нет'}\n"
            f"- **Время начала:** {message.text}"
        )
        builder = InlineKeyboardBuilder()
        builder.button(text=get_text('campaign_confirm_button', lang), callback_data="campaign_confirm")
        builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
        await message.answer(summary, reply_markup=builder.as_markup(), parse_mode="Markdown")
    except ValueError:
        await message.answer(get_text('schedule_invalid_format', lang))


@dp.callback_query(F.data == "campaign_confirm", StateFilter(CampaignCreation.confirm))
async def campaign_confirm(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await callback.message.edit_text(get_text('campaign_launching', lang))
    data = await state.get_data()
    user_id = callback.from_user.id

    try:
        cursor.execute(
            """INSERT INTO campaigns (user_id, channel_id, theme, post_count, media_method, manual_confirmation, start_time, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id, data['target_channel_id'], data['campaign_theme'],
                data['campaign_post_count'], data['media_method'],
                data['manual_confirmation'], data['campaign_start_time'], 'active'
            )
        )
        campaign_id = cursor.lastrowid
        conn.commit()

        start_time = datetime.fromisoformat(data['campaign_start_time'])
        scheduler.add_job(generate_single_campaign_post, 'date', run_date=start_time, args=[campaign_id, 0],
                          id=f"campaign_{campaign_id}_post_0")

        await callback.message.edit_text(get_text('campaign_launched_successfully', lang))
        await state.clear()
    except Exception as e:
        logging.error(f"Ошибка при запуске кампании: {e}")
        await callback.message.edit_text(get_text('campaign_launch_error', lang))
        await state.clear()


# --- Аналитика (реализация через Telethon) ---
async def create_subscriber_growth_graph(channel_id: str, channel_name: str) -> str | None:
    cursor.execute(
        "SELECT timestamp, member_count FROM analytics_data WHERE channel_id=? ORDER BY timestamp ASC",
        (channel_id,)
    )
    data = cursor.fetchall()
    if len(data) < 2:
        return None
    timestamps, counts = zip(*data)
    dates = [datetime.fromisoformat(ts) for ts in timestamps]
    plt.style.use('dark_background')
    fig, ax = plt.subplots(figsize=(10, 6))
    ax.plot(dates, counts, marker='o', linestyle='-', color='#8E44AD')
    ax.set_title(f'Динамика подписчиков: {channel_name}', color='white', fontsize=16)
    ax.set_xlabel('Дата', color='white', fontsize=12)
    ax.set_ylabel('Кол-во подписчиков', color='white', fontsize=12)
    ax.grid(True, which='both', linestyle='--', linewidth=0.5, color='gray')
    ax.tick_params(axis='x', colors='white', rotation=45)
    ax.tick_params(axis='y', colors='white')
    plt.setp(ax.spines.values(), color='gray')
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y-%m-%d'))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator())
    fig.tight_layout()
    file_path = os.path.join(MEDIA_DIR, f"growth_{channel_id}_{uuid.uuid4()}.png")
    plt.savefig(file_path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return file_path


@dp.message(F.text.in_([get_text('analytics_button', 'ru'), get_text('analytics_button', 'en')]))
@dp.message(Command("analytics"))
async def analytics_start(message: types.Message, state: FSMContext):
    await select_channel_for_action(message, "analytics")


@dp.callback_query(F.data.startswith("channel_selected_analytics_"))
async def analytics_channel_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    channel_id_str = callback.data.split("_")[-1]

    await callback.message.edit_text("⏳ Собираю статистику...")

    try:
        channel_id_int = int(channel_id_str)
        async with telethon_lock:
            if not tg_client.is_connected(): await tg_client.start()
            full_channel = await tg_client(GetFullChannelRequest(channel=channel_id_int))

        member_count = full_channel.full_chat.participants_count
        channel_name = full_channel.chats[0].title

        graph_path = await create_subscriber_growth_graph(channel_id_str, channel_name)

        caption = (
            f"📊 **Аналитика для канала «{channel_name}»**\n\n"
            f"👥 **Подписчики:** {member_count: ,}\n\n"
            f"ℹ️ _Более детальная статистика (просмотры, реакции) временно недоступна._"
        )

        if graph_path:
            await bot.send_photo(
                chat_id=callback.from_user.id,
                photo=types.FSInputFile(graph_path),
                caption=caption,
                parse_mode="Markdown"
            )
            os.remove(graph_path)
        else:
            await bot.send_message(
                chat_id=callback.from_user.id,
                text=caption + "\n\n📈 _График роста будет доступен, когда накопится больше данных (минимум 2 дня)._",
                parse_mode="Markdown"
            )

        await callback.message.delete()

        # After sending the main stats, offer to analyze posts
        builder = InlineKeyboardBuilder()
        builder.button(text=get_text('analytics_posts_button', lang), callback_data=f"analyze_posts_{channel_id_str}")
        await bot.send_message(
            chat_id=callback.from_user.id,
            text=get_text('analytics_ask_post_analysis', lang),
            reply_markup=builder.as_markup()
        )

    except Exception as e:
        logging.error(f"Ошибка при получении аналитики через Telethon для {channel_id_str}: {e}")
        await callback.message.edit_text(get_text('analytics_fetch_error', lang), parse_mode="Markdown")

    await callback.answer()


@dp.callback_query(F.data.startswith("analyze_posts_"))
async def analyze_posts_start(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    channel_id_str = callback.data.split("_")[-1]

    await callback.message.edit_text(get_text('analytics_analyzing_posts', lang))

    try:
        async with telethon_lock:
            if not tg_client.is_connected(): await tg_client.start()
            messages = await tg_client.get_messages(int(channel_id_str), limit=50)

        total_views = 0
        total_reactions = 0
        total_forwards = 0
        post_count = 0

        for message in messages:
            if not message or not message.is_channel_post:
                continue
            post_count += 1
            if message.views:
                total_views += message.views
            if message.forwards:
                total_forwards += message.forwards
            if message.reactions:
                for reaction in message.reactions.results:
                    total_reactions += reaction.count

        if post_count == 0:
            # Handle case with no posts
            await callback.message.edit_text("Не найдено постов для анализа.")
            return

        avg_views = total_views / post_count

        report = get_text('analytics_posts_report_header', lang).format(post_count=post_count)
        report += get_text('analytics_posts_total_views', lang).format(total_views=total_views)
        report += get_text('analytics_posts_avg_views', lang).format(avg_views=avg_views)
        report += get_text('analytics_posts_total_reactions', lang).format(total_reactions=total_reactions)
        report += get_text('analytics_posts_total_forwards', lang).format(total_forwards=total_forwards)

        await callback.message.edit_text(report, parse_mode="Markdown")

    except Exception as e:
        logging.error(f"Ошибка при анализе постов для {channel_id_str}: {e}")
        await callback.message.edit_text(get_text('reg_unexpected_error', lang).format(error_message=e))

    await callback.answer()


@dp.callback_query(F.data == "cancel_fsm")
async def cancel_fsm_handler(callback: types.CallbackQuery, state: FSMContext):
    # This message should also be translated, but it's generic.
    # For now, we leave it, but in a full implementation, it would also use get_text.
    await state.clear()
    await callback.message.edit_text("Действие отменено.")
    await callback.answer()


@dp.callback_query(F.data.startswith("delete_channel_"))
async def delete_channel(callback: types.CallbackQuery):
    channel_id = callback.data.split("_")[2]
    lang = callback.from_user.language_code
    cursor.execute("DELETE FROM channels WHERE channel_id=? AND user_id=?", (channel_id, callback.from_user.id))
    conn.commit()
    await callback.answer(get_text('channel_deleted', lang), show_alert=True)
    # Use the real message object from the callback
    await my_channels(callback.message)
    await callback.message.delete()


# --- Регистрация канала (новый, улучшенный флоу) ---
@dp.callback_query(F.data == "register_channel_start")
async def register_channel_start_new(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(RegisterChannel.getting_post)
    lang = callback.from_user.language_code
    await callback.message.edit_text(get_text('reg_start', lang))
    await callback.answer()


@dp.message(RegisterChannel.getting_post, F.forward_from_chat)
async def reg_post_forwarded(message: types.Message, state: FSMContext):
    channel_id = message.forward_from_chat.id
    lang = message.from_user.language_code

    await message.answer(get_text('reg_checking_admin', lang))

    try:
        # 1. Admin Verification using the bot itself
        member = await bot.get_chat_member(chat_id=channel_id, user_id=message.from_user.id)
        if member.status not in [ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR]:
            await message.answer(get_text('reg_admin_error', lang))
            await state.clear()
            return

        await message.answer(get_text('reg_admin_success', lang))
        await message.answer(get_text('reg_fetching_info', lang))

        # 2. Fetch Channel Info using the bot
        chat_info = await bot.get_chat(chat_id=channel_id)

        await state.update_data(
            user_id=message.from_user.id,
            channel_id=str(channel_id),
            channel_name=chat_info.title,
            description=chat_info.description,
            photos=[]
        )

        # 3. Download Avatar using the bot
        if chat_info.photo:
            file = await bot.get_file(chat_info.photo.big_file_id)
            avatar_bytes_io = await bot.download_file(file.file_path)
            await state.update_data(avatar=avatar_bytes_io.read())

        await message.answer(get_text('reg_channel_recognized', lang).format(channel_title=chat_info.title))

        # Add navigation buttons
        builder = InlineKeyboardBuilder()
        builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")

        await state.set_state(RegisterChannel.getting_link)
        await message.answer(get_text('reg_send_link', lang), reply_markup=builder.as_markup())

    except TelegramBadRequest as e:
        # This specific error message is better left untranslated for debugging
        if "user not found" in e.message:
            await message.answer(get_text('reg_admin_error', lang))  # Re-using a similar message
        else:
            await message.answer(get_text('reg_telegram_error', lang).format(error_message=e.message))
        await state.clear()
    except Exception as e:
        logging.error(f"Ошибка при регистрации канала: {e}")
        await message.answer(get_text('reg_unexpected_error', lang).format(error_message=e))
        await state.clear()


# --- Navigation Callbacks ---
@dp.callback_query(F.data == "back_to_getting_link")
async def back_to_getting_link(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    builder = InlineKeyboardBuilder().button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await state.set_state(RegisterChannel.getting_link)
    await callback.message.edit_text(get_text('reg_send_link', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(RegisterChannel.getting_link, F.text.startswith('https://t.me/'))
async def reg_link_new(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(link=message.text)
    await state.set_state(RegisterChannel.getting_photos)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('done', lang), callback_data="skip_photos_new")
    builder.button(text=get_text('back', lang), callback_data="back_to_getting_link")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(1)
    await message.answer(get_text('reg_send_photos', lang), reply_markup=builder.as_markup())


@dp.message(RegisterChannel.getting_photos, F.photo)
async def reg_photos_collect_new(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    data = await state.get_data()
    photos = data.get('photos', [])
    if len(photos) >= 8:
        await message.answer(get_text('reg_photo_limit', lang))
        return
    file = await message.bot.get_file(message.photo[-1].file_id)
    photo_path = os.path.join(CHANNEL_PHOTOS_DIR, f"{uuid.uuid4()}.jpg")
    await message.bot.download_file(file.file_path, destination=photo_path)
    photos.append(photo_path)
    await state.update_data(photos=photos)
    await message.answer(get_text('reg_photo_added', lang).format(photo_count=len(photos)))


@dp.callback_query(F.data == "skip_photos_new", StateFilter(RegisterChannel.getting_photos))
async def reg_photos_done_new(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(RegisterChannel.getting_audience_profession)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_getting_photos")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('reg_ask_audience_profession', lang), reply_markup=builder.as_markup())
    await callback.answer()


# ... Handlers for audience questions with back buttons ...

@dp.callback_query(F.data == "back_to_getting_photos")
async def back_to_getting_photos(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(RegisterChannel.getting_photos)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('done', lang), callback_data="skip_photos_new")
    builder.button(text=get_text('back', lang), callback_data="back_to_getting_link")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(1)
    await callback.message.edit_text(get_text('reg_send_photos', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(RegisterChannel.getting_audience_profession)
async def reg_audience_profession(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(audience_profession=message.text)
    await state.set_state(RegisterChannel.getting_audience_location)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_getting_profession")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await message.answer(get_text('reg_ask_audience_location', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_getting_profession")
async def back_to_getting_profession(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(RegisterChannel.getting_audience_profession)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_getting_photos")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('reg_ask_audience_profession', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(RegisterChannel.getting_audience_location)
async def reg_audience_location(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(audience_location=message.text)
    await state.set_state(RegisterChannel.getting_audience_age)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_audience_location")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await message.answer(get_text('reg_ask_audience_age', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_audience_location")
async def back_to_audience_location(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(RegisterChannel.getting_audience_location)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_getting_profession")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('reg_ask_audience_location', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(RegisterChannel.getting_audience_age)
async def reg_audience_age(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(audience_age=message.text)
    await state.set_state(RegisterChannel.getting_audience_interests)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_audience_age")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await message.answer(get_text('reg_ask_audience_interests', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_audience_age")
async def back_to_audience_age(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(RegisterChannel.getting_audience_age)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_audience_location")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('reg_ask_audience_age', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(RegisterChannel.getting_audience_interests)
async def reg_audience_interests(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(audience_interests=message.text)
    await state.set_state(RegisterChannel.getting_channel_goal)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_audience_interests")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await message.answer(get_text('reg_ask_channel_goal', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_audience_interests")
async def back_to_audience_interests(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(RegisterChannel.getting_audience_interests)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_audience_age")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('reg_ask_audience_interests', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(RegisterChannel.getting_channel_goal)
async def reg_channel_goal(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(channel_goal=message.text)
    await state.set_state(RegisterChannel.getting_language)
    builder = InlineKeyboardBuilder()
    builder.button(text="Русский", callback_data="lang_ru")
    builder.button(text="English", callback_data="lang_en")
    builder.button(text=get_text('back', lang), callback_data="back_to_channel_goal")
    builder.adjust(2, 1)
    await message.answer(get_text('reg_ask_language', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_channel_goal")
async def back_to_channel_goal(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(RegisterChannel.getting_channel_goal)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_audience_interests")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    await callback.message.edit_text(get_text('reg_ask_channel_goal', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("lang_"))
async def reg_language_selected(callback: types.CallbackQuery, state: FSMContext):
    lang_choice = callback.data.split("_")[1]
    language_map = {'ru': 'Русский', 'en': 'English'}
    await state.update_data(language=language_map.get(lang_choice, 'Русский'))

    # --- Save all data to DB ---
    data = await state.get_data()
    lang = callback.from_user.language_code
    try:
        cursor.execute("""
            INSERT INTO channels (user_id, channel_name, channel_id, description, link, avatar, 
                                  audience_profession, audience_location, audience_age, audience_interests, 
                                  channel_goal, language)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            data['user_id'], data['channel_name'], data['channel_id'], data.get('description'),
            data.get('link'), data.get('avatar'), data.get('audience_profession'),
            data.get('audience_location'), data.get('audience_age'), data.get('audience_interests'),
            data.get('channel_goal'), data.get('language')
        ))
        channel_db_id = cursor.lastrowid
        for photo_path in data.get('photos', []):
            cursor.execute("INSERT INTO channel_photos (channel_db_id, photo_path) VALUES (?, ?)",
                           (channel_db_id, photo_path))
        conn.commit()
        await callback.message.edit_text(get_text('reg_finish', lang).format(channel_name=data['channel_name']))
    except sqlite3.IntegrityError:
        await callback.message.edit_text("⚠️ Этот канал уже зарегистрирован.")
    except Exception as e:
        await callback.message.edit_text(get_text('reg_unexpected_error', lang).format(error_message=e))
    finally:
        await state.clear()


# --- Создание поста ---
async def select_channel_for_action(message: types.Message, action: str):
    user_id = message.from_user.id
    lang = message.from_user.language_code
    cursor.execute("SELECT channel_name, channel_id FROM channels WHERE user_id=?", (user_id,))
    channels = cursor.fetchall()
    if not channels:
        await message.answer(get_text('no_channels_registered', lang),
                             reply_markup=InlineKeyboardBuilder().button(
                                 text=get_text('register_new_channel_button', lang),
                                 callback_data="register_channel_start").as_markup())
        return False
    builder = InlineKeyboardBuilder()
    for name, ch_id in channels:
        builder.button(text=name, callback_data=f"channel_selected_{action}_{ch_id}")
    builder.adjust(1)
    await message.answer(get_text('select_channel_for_action', lang), reply_markup=builder.as_markup())
    return True


@dp.message(F.text.in_([get_text('create_post', 'ru'), get_text('create_post', 'en')]))
async def create_post_start(message: types.Message, state: FSMContext):
    if await select_channel_for_action(message, "create"):
        await state.set_state(CreatePost.source_choice)


@dp.callback_query(F.data.startswith("channel_selected_create_"))
async def create_post_channel_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.update_data(target_channel_id=callback.data.split("_")[-1])
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('create_post_use_channel_data', lang), callback_data="create_from_channel_data")
    builder.button(text=get_text('create_post_fill_new', lang), callback_data="create_fill_new")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(1)
    await callback.message.edit_text(get_text('create_post_source_choice', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "create_from_channel_data")
async def create_from_channel_data(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    data = await state.get_data()
    cursor.execute("""
        SELECT audience_profession, audience_location, audience_age, audience_interests, channel_goal, link 
        FROM channels 
        WHERE channel_id=?
    """, (data['target_channel_id'],))
    ch_data = cursor.fetchone()

    if not ch_data:
        # This error message should be translated
        await callback.message.edit_text("⚠️ Не удалось найти данные для этого канала. Пожалуйста, попробуйте снова.")
        await callback.answer()
        return

    audience_full_description = (
        f"Профессия: {ch_data[0] or 'не указано'}\n"
        f"Место жительства: {ch_data[1] or 'не указано'}\n"
        f"Возраст: {ch_data[2] or 'не указано'}\n"
        f"Интересы: {ch_data[3] or 'не указано'}"
    )

    await state.update_data(
        post_audience=audience_full_description,
        post_goal=ch_data[4],
        post_link=ch_data[5]
    )

    await state.set_state(CreatePost.prompt)
    await callback.message.edit_text(get_text('create_post_data_loaded', lang))
    await callback.answer()


@dp.callback_query(F.data == "create_fill_new")
async def create_fill_new(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CreatePost.goal)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_create_source_choice")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('create_post_ask_goal', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "back_to_create_source_choice")
async def back_to_create_source_choice(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CreatePost.source_choice)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('create_post_use_channel_data', lang), callback_data="create_from_channel_data")
    builder.button(text=get_text('create_post_fill_new', lang), callback_data="create_fill_new")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(1)
    await callback.message.edit_text(get_text('create_post_source_choice', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(CreatePost.goal)
async def post_goal(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(post_goal=message.text)
    await state.set_state(CreatePost.audience)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_post_goal")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await message.answer(get_text('create_post_ask_audience', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_post_goal")
async def back_to_post_goal(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CreatePost.goal)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_create_source_choice")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('create_post_ask_goal', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(CreatePost.audience)
async def post_audience(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(post_audience=message.text)
    await state.set_state(CreatePost.style)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('style_formal', lang), callback_data="style_formal")
    builder.button(text=get_text('style_humorous', lang), callback_data="style_humorous")
    builder.button(text=get_text('style_emotional', lang), callback_data="style_emotional")
    builder.button(text=get_text('style_informative', lang), callback_data="style_informative")
    builder.button(text=get_text('back', lang), callback_data="back_to_post_audience")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2, 2, 2)
    await message.answer(get_text('ask_post_style', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_post_audience")
async def back_to_post_audience(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CreatePost.audience)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_post_goal")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('create_post_ask_audience', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data.startswith("style_"))
async def post_style_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    style = callback.data.split("_")[1]
    await state.update_data(post_style=style)
    await state.set_state(CreatePost.prompt)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_post_style")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('create_post_ask_prompt', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "back_to_post_style")
async def back_to_post_style(callback: types.CallbackQuery, state: FSMContext):
    # This is the same logic as post_audience handler, so we just call it
    # But we need a message object. This is getting tricky.
    # It's easier to just rebuild the keyboard here.
    lang = callback.from_user.language_code
    await state.set_state(CreatePost.style)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('style_formal', lang), callback_data="style_formal")
    builder.button(text=get_text('style_humorous', lang), callback_data="style_humorous")
    builder.button(text=get_text('style_emotional', lang), callback_data="style_emotional")
    builder.button(text=get_text('style_informative', lang), callback_data="style_informative")
    builder.button(text=get_text('back', lang), callback_data="back_to_post_audience")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2, 2, 2)
    await callback.message.edit_text(get_text('ask_post_style', lang), reply_markup=builder.as_markup())
    await callback.answer()


async def generate_and_show_post_text(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await message.answer(get_text('create_post_generating_text', lang))
    await bot.send_chat_action(chat_id=message.chat.id, action='typing')
    data = await state.get_data()

    cursor.execute("SELECT language FROM channels WHERE channel_id=?", (data['target_channel_id'],))
    lang_data = cursor.fetchone()
    language = lang_data[0] if lang_data else 'Русский'

    full_prompt = POST_TEMPLATE.format(
        style=data.get('post_style', 'neutral'),  # Add style
        goal=data.get('post_goal', ''),
        audience=data.get('post_audience', ''),
        prompt=data.get('post_prompt', ''),
        cta=data.get('post_cta', ''),
        link=data.get('post_link', ''),
        language=language
    )

    variants = await generate_multiple_variants(full_prompt, n=3)

    if not variants:  # If all requests failed, variants will be None or empty
        await message.answer(get_text('create_post_generation_error', lang))
        await state.clear()
        return

    await state.update_data(post_variants=variants)
    await state.set_state(CreatePost.variant_selection)

    builder = InlineKeyboardBuilder()
    response_text = get_text('variant_selection_header', lang) + "\n\n"

    for i, variant in enumerate(variants):
        response_text += f"--- **Вариант {i + 1}** ---\n{clean_html(variant)}\n\n"
        builder.button(text=get_text('variant_select_button', lang).format(variant_num=i + 1),
                       callback_data=f"select_variant_{i}")

    builder.button(text=get_text('variant_regenerate_button', lang), callback_data="regenerate_variants")
    builder.adjust(1)  # Each button on a new line

    await message.answer(response_text, reply_markup=builder.as_markup(), disable_web_page_preview=True)


@dp.callback_query(F.data == "regenerate_variants", StateFilter(CreatePost.variant_selection))
async def regenerate_variants(callback: types.CallbackQuery, state: FSMContext):
    # We need a message object to pass to the generation function
    await callback.message.delete()  # clean up the old variants message
    await generate_and_show_post_text(callback.message, state)


@dp.callback_query(F.data.startswith("select_variant_"), StateFilter(CreatePost.variant_selection))
async def select_variant(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    variant_index = int(callback.data.split("_")[-1])
    data = await state.get_data()

    selected_text = data['post_variants'][variant_index]

    # Let the user know we're doing one more step
    await callback.message.edit_text(get_text('post_embellishing', lang))

    # Add emojis and hashtags
    embellished_text = await generate_with_openai(
        EMOJI_HASHTAG_TEMPLATE.format(text=selected_text)
    )

    # Use the embellished text if successful, otherwise fall back to the original
    final_text = embellished_text if embellished_text else selected_text

    await state.update_data(post_text=final_text)

    # Clean up the "embellishing" message
    await callback.message.delete()

    # Move to the next step
    await state.set_state(CreatePost.media_choice)
    await choose_media_options(callback.message, state, "create")


@dp.message(CreatePost.prompt)
async def post_prompt(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    data = await state.get_data()
    await state.update_data(post_prompt=message.text)
    if 'post_cta' not in data:
        await state.set_state(CreatePost.cta)
        builder = InlineKeyboardBuilder()
        builder.button(text=get_text('back', lang), callback_data="back_to_post_prompt")
        builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
        builder.adjust(2)
        await message.answer(get_text('create_post_ask_cta', lang), reply_markup=builder.as_markup())
    else:
        await generate_and_show_post_text(message, state)


@dp.callback_query(F.data == "back_to_post_prompt")
async def back_to_post_prompt(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CreatePost.prompt)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_post_audience")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('create_post_ask_prompt', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(CreatePost.cta)
async def post_cta(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await state.update_data(post_cta=message.text)
    data = await state.get_data()
    if 'post_link' in data and data['post_link']:
        await generate_and_show_post_text(message, state)
    else:
        await state.set_state(CreatePost.link)
        builder = InlineKeyboardBuilder()
        builder.button(text=get_text('back', lang), callback_data="back_to_post_cta")
        builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
        builder.adjust(2)
        await message.answer(get_text('create_post_ask_link', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_post_cta")
async def back_to_post_cta(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CreatePost.cta)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_post_prompt")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('create_post_ask_cta', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(CreatePost.link)
async def post_link(message: types.Message, state: FSMContext):
    await state.update_data(post_link=message.text)
    await generate_and_show_post_text(message, state)


# Note: The back handler for post_link is implicitly handled by back_to_post_cta,
# which redisplays the "insert link" message with its own back button.
# No back_to_post_link handler is needed.


# --- Копирование поста ---
@dp.message(F.text.in_([get_text('copy_post', 'ru'), get_text('copy_post', 'en')]))
async def copy_post_start(message: types.Message, state: FSMContext):
    if await select_channel_for_action(message, "copy"):
        await state.set_state(CopyPost.link_input)


@dp.callback_query(F.data.startswith("channel_selected_copy_"))
async def copy_post_channel_selected(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.update_data(target_channel_id=callback.data.split("_")[-1])
    await state.set_state(CopyPost.link_input)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_copy_channel_select")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('copy_post_ask_link', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "back_to_copy_channel_select")
async def back_to_copy_channel_select(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state()
    if await select_channel_for_action(callback.message, "copy"):
        await state.set_state(CopyPost.link_input)
    await callback.message.delete()
    await callback.answer()


async def process_copied_post(message: types.Message, state: FSMContext, msg):
    lang = message.from_user.language_code
    await message.answer(get_text('copy_post_rewriting', lang))
    await bot.send_chat_action(chat_id=message.chat.id, action='typing')
    data = await state.get_data()

    # Fetch audience and language for the target channel
    cursor.execute("""
        SELECT language, audience_profession, audience_location, audience_age, audience_interests 
        FROM channels 
        WHERE channel_id=?
    """, (data['target_channel_id'],))
    ch_data = cursor.fetchone()

    language = ch_data[0] if ch_data else 'Русский'
    if ch_data:
        audience_full_description = (
            f"Профессия: {ch_data[1] or 'не указано'}\n"
            f"Место жительства: {ch_data[2] or 'не указано'}\n"
            f"Возраст: {ch_data[3] or 'не указано'}\n"
            f"Интересы: {ch_data[4] or 'не указано'}"
        )
    else:
        audience_full_description = "Общая аудитория"  # Fallback audience

    prompt = PARAPHRASE_TEMPLATE.format(
        text=msg.text,
        language=language,
        audience=audience_full_description
    )
    new_text = await generate_with_openai(prompt)

    if not new_text:
        await message.answer(get_text('copy_post_rewrite_failed', lang))
        await state.clear()
        return

    await state.update_data(post_text=new_text)
    original_media_path = None
    if msg.media and (isinstance(msg.media, MessageMediaPhoto) or isinstance(msg.media, MessageMediaDocument)):
        await message.answer(get_text('copy_post_downloading_media', lang))
        original_media_path = await tg_client.download_media(msg.media, file=MEDIA_DIR)
        await state.update_data(original_media_path=original_media_path)
    await message.answer(get_text('copy_post_paraphrased_header', lang))
    await message.answer(clean_html(new_text), disable_web_page_preview=True)
    await state.set_state(CopyPost.media_choice)
    await choose_media_options(message, state, "copy")


@dp.message(CopyPost.link_input, F.text.startswith("https://t.me/"))
async def copy_link_received(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    await message.answer(get_text('copy_post_searching', lang))
    async with telethon_lock:
        if not tg_client.is_connected(): await tg_client.start()
        try:
            parts = message.text.strip().split('/')
            entity = parts[3]
            post_id = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else None
            if post_id:
                msg = await tg_client.get_messages(entity, ids=post_id)
                if not msg or not msg.text:
                    await message.answer(get_text('copy_post_no_text', lang))
                    return
                await process_copied_post(message, state, msg)
            else:
                # Channel link received, ask for action
                await state.update_data(source_channel_entity=entity)
                await state.set_state(CopyPost.action_choice)
                builder = InlineKeyboardBuilder()
                builder.button(text=get_text('copy_action_list_last', lang), callback_data="copy_action_list")
                builder.button(text=get_text('copy_action_search', lang), callback_data="copy_action_search")
                builder.button(text=get_text('back', lang), callback_data="back_to_link_input")
                builder.adjust(2, 1)
                await message.answer(get_text('copy_action_choice_prompt', lang), reply_markup=builder.as_markup())

        except Exception as e:
            await message.answer(get_text('reg_unexpected_error', lang).format(error_message=e))
            await state.clear()


@dp.callback_query(F.data == "back_to_link_input")
async def back_to_link_input(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CopyPost.link_input)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_copy_channel_select")
    builder.button(text=get_text('cancel', lang), callback_data="cancel_fsm")
    builder.adjust(2)
    await callback.message.edit_text(get_text('copy_post_ask_link', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.callback_query(F.data == "copy_action_list", StateFilter(CopyPost.action_choice))
async def copy_action_list_posts(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    data = await state.get_data()
    entity = data['source_channel_entity']

    await callback.message.edit_text(get_text('copy_post_searching', lang))

    async with telethon_lock:
        if not tg_client.is_connected(): await tg_client.start()
        messages = await tg_client.get_messages(entity, limit=10)
        valid_posts = [m for m in messages if m and m.text and not m.sticker][:5]

    if not valid_posts:
        await callback.message.answer(get_text('copy_post_no_valid_posts', lang))
        return

    builder = InlineKeyboardBuilder()
    for i, msg in enumerate(valid_posts):
        builder.button(text=f"Пост #{i + 1}: {msg.text[:30]}...", callback_data=f"copy_select_{msg.id}")
    builder.button(text=get_text('back', lang), callback_data="back_to_action_choice")
    builder.adjust(1)
    await state.set_state(CopyPost.post_choice)
    await callback.message.edit_text(get_text('copy_post_select_post', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "copy_action_search", StateFilter(CopyPost.action_choice))
async def copy_action_search_prompt(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CopyPost.keyword_prompt)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('back', lang), callback_data="back_to_action_choice")
    await callback.message.edit_text(get_text('copy_keyword_prompt', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data == "back_to_action_choice")
async def back_to_action_choice(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    await state.set_state(CopyPost.action_choice)
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('copy_action_list_last', lang), callback_data="copy_action_list")
    builder.button(text=get_text('copy_action_search', lang), callback_data="copy_action_search")
    builder.button(text=get_text('back', lang), callback_data="back_to_link_input")
    builder.adjust(2, 1)
    await callback.message.edit_text(get_text('copy_action_choice_prompt', lang), reply_markup=builder.as_markup())
    await callback.answer()


@dp.message(CopyPost.keyword_prompt, F.text)
async def copy_keyword_search(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    keywords = message.text
    data = await state.get_data()
    entity = data['source_channel_entity']

    await message.answer(get_text('copy_search_in_progress', lang))

    async with telethon_lock:
        if not tg_client.is_connected(): await tg_client.start()
        # Use iter_messages for searching, as get_messages with search can be unreliable
        search_results = await tg_client.get_messages(entity, search=keywords, limit=20)
        valid_posts = [m for m in search_results if m and m.text and not m.sticker][:5]

    if not valid_posts:
        await message.answer(get_text('copy_search_no_results', lang))
        # Stay in the same state to allow another search
        return

    builder = InlineKeyboardBuilder()
    for i, msg in enumerate(valid_posts):
        builder.button(text=f"Пост #{i + 1}: {msg.text[:30]}...", callback_data=f"copy_select_{msg.id}")
    builder.button(text=get_text('back', lang), callback_data="back_to_action_choice")
    builder.adjust(1)
    await state.set_state(CopyPost.post_choice)
    await message.answer(get_text('copy_post_select_post', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data.startswith("copy_select_"), StateFilter(CopyPost.post_choice))
async def copy_post_selected(callback: types.CallbackQuery, state: FSMContext):
    post_id = int(callback.data.split("_")[-1])
    data = await state.get_data()
    async with telethon_lock:
        if not tg_client.is_connected(): await tg_client.start()
        msg = await tg_client.get_messages(data['source_channel_entity'], ids=post_id)
        await process_copied_post(callback.message, state, msg)


# --- Выбор медиа и публикация (общие хендлеры) ---
async def choose_media_options(message: types.Message, state: FSMContext, action_type: str):
    lang = message.from_user.language_code
    data = await state.get_data()
    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('media_upload_button', lang), callback_data=f"media_upload_{action_type}")
    builder.button(text=get_text('media_generate_button', lang), callback_data=f"media_generate_{action_type}")
    builder.button(text=get_text('media_search_button', lang), callback_data=f"media_search_{action_type}")
    if action_type == "copy" and data.get('original_media_path'):
        builder.button(text=get_text('media_original_button', lang), callback_data="media_original")
    builder.button(text=get_text('media_none_button', lang), callback_data=f"media_none_{action_type}")
    builder.adjust(1)
    await message.answer(get_text('media_choice_header', lang), reply_markup=builder.as_markup())


async def generate_single_campaign_post(campaign_id: int, post_index: int):
    logging.info(f"Generating post {post_index} for campaign {campaign_id}")
    cursor.execute(
        "SELECT user_id, channel_id, theme, post_count, media_method, manual_confirmation FROM campaigns WHERE id=?",
        (campaign_id,))
    camp_data = cursor.fetchone()
    if not camp_data:
        logging.error(f"Campaign {campaign_id} not found.")
        return

    user_id, channel_id, theme, post_count, media_method, manual_confirmation = camp_data

    # Generate text
    cursor.execute(
        "SELECT language, audience_profession, audience_location, audience_age, audience_interests, channel_goal, link FROM channels WHERE channel_id=?",
        (channel_id,))
    ch_data = cursor.fetchone()
    language = ch_data[0] if ch_data else 'Русский'
    audience = f"Профессия: {ch_data[1] or 'н/у'}, Место жительства: {ch_data[2] or 'н/у'}, Возраст: {ch_data[3] or 'н/у'}, Интересы: {ch_data[4] or 'н/у'}" if ch_data else "Общая"

    post_prompt = POST_TEMPLATE.format(
        style="informative",
        goal="Часть контент-кампании",
        audience=audience,
        prompt=f"Это пост #{post_index + 1} из серии постов на тему: {theme}",
        cta="",
        link="",
        language=language
    )
    post_text = await generate_with_openai(post_prompt)
    if not post_text:
        logging.error(f"Failed to generate text for post {post_index} of campaign {campaign_id}")
        await bot.send_message(user_id, f"Не удалось сгенерировать текст для поста #{post_index + 1} вашей кампании.")
        return

    # Generate media
    media_paths = []
    if media_method == 'generate':
        prompt = await generate_with_openai(IMAGE_PROMPT_TEMPLATE.format(text=post_text))
        image_url = await generate_image_with_openai(prompt) if prompt else None
        if image_url:
            media_paths.append(await download_and_clean_image(image_url))
    elif media_method == 'search':
        query = await generate_with_openai(SEARCH_QUERY_TEMPLATE.format(text=post_text))
        image_url = await search_google_image(query) if query else None
        if image_url:
            media_paths.append(await download_and_clean_image(image_url))

    # Save post and decide next action
    post_id = str(uuid.uuid4())
    cursor.execute(
        "INSERT INTO scheduled_posts (id, user_id, channel_id, text, media, schedule_time) VALUES (?, ?, ?, ?, ?, ?)",
        (post_id, user_id, channel_id, post_text, json.dumps(media_paths), datetime.now().isoformat())
    )
    conn.commit()

    if manual_confirmation:
        await send_confirmation_job(post_id)
    else:
        await publish_post_job(post_id)
        await schedule_next_post(campaign_id, post_index + 1)


async def confirm_post_creation(message: types.Message, state: FSMContext, action_type: str):
    lang = message.from_user.language_code
    if action_type == "create":
        await state.set_state(CreatePost.confirm)
    else:
        await state.set_state(CopyPost.confirm)
    data = await state.get_data()
    await message.answer(get_text('post_preview_header', lang), parse_mode="Markdown")

    text = data.get('post_text', '')
    media = data.get('final_media', [])

    try:
        if not media:
            # Send text only
            await message.answer(text)
        else:
            # Send first image with caption, ignore others for preview
            await bot.send_photo(
                chat_id=message.chat.id,
                photo=types.FSInputFile(media[0]),
                caption=text
            )
    except Exception as e:
        logging.error(f"Error creating post preview: {e}")
        await message.answer(f"Не удалось сформировать превью: {e}\n\nТекст поста:\n{text}")

    builder = InlineKeyboardBuilder()
    builder.button(text=get_text('publish_now_button', lang), callback_data="publish_now")
    builder.button(text=get_text('publish_schedule_button', lang), callback_data="publish_schedule")
    builder.button(text=get_text('publish_cancel_button', lang), callback_data="publish_cancel")
    builder.adjust(2, 1)
    await message.answer(get_text('post_confirm_prompt', lang), reply_markup=builder.as_markup())


@dp.callback_query(F.data.startswith("media_upload_"))
async def media_upload_start(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    action_type = callback.data.split('_')[-1]

    if action_type == "create":
        await state.set_state(CreatePost.media_upload)
    elif action_type == "copy":
        await state.set_state(CopyPost.media_upload)

    await state.update_data(uploaded_media=[])
    await callback.message.edit_text(
        get_text('media_upload_prompt', lang),
        reply_markup=InlineKeyboardBuilder().button(
            text=get_text('done', lang),
            callback_data=f"upload_done_{action_type}"
        ).as_markup()
    )


@dp.message(StateFilter(CreatePost.media_upload, CopyPost.media_upload), F.photo)
async def media_upload_process(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    data = await state.get_data()
    media_list = data.get('uploaded_media', [])
    if len(media_list) >= 8:
        await message.answer(get_text('reg_photo_limit', lang))  # Reusing key from registration
        return
    file = await message.bot.get_file(message.photo[-1].file_id)
    file_path = os.path.join(MEDIA_DIR, f"{uuid.uuid4()}.jpg")
    await message.bot.download(file, destination=file_path)
    media_list.append(file_path)
    await state.update_data(uploaded_media=media_list)
    await message.answer(get_text('reg_photo_added', lang).format(photo_count=len(media_list)))  # Reusing key


@dp.callback_query(F.data.startswith("upload_done_"))
async def media_upload_done(callback: types.CallbackQuery, state: FSMContext):
    action_type = callback.data.split('_')[-1]
    data = await state.get_data()
    await state.update_data(final_media=data.get('uploaded_media', []))
    await confirm_post_creation(callback.message, state, action_type)


@dp.callback_query(F.data.startswith("media_generate_"))
async def media_generate(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    action_type = callback.data.split('_')[-1]
    data = await state.get_data()
    await callback.message.edit_text(get_text('media_generating_image', lang))
    await bot.send_chat_action(chat_id=callback.message.chat.id, action='typing')
    prompt = await generate_with_openai(IMAGE_PROMPT_TEMPLATE.format(text=data.get('post_text')))
    image_url = await generate_image_with_openai(prompt) if prompt else None
    image_path = await download_and_clean_image(image_url) if image_url else None
    if not image_path:
        await callback.message.answer(get_text('media_generation_failed', lang))
        await choose_media_options(callback.message, state, action_type)
        return
    await state.update_data(final_media=[image_path])
    await confirm_post_creation(callback.message, state, action_type)


@dp.callback_query(F.data.startswith("media_search_"))
async def media_search(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    action_type = callback.data.split('_')[-1]
    data = await state.get_data()
    await callback.message.edit_text(get_text('media_searching_google', lang))
    await bot.send_chat_action(chat_id=callback.message.chat.id, action='typing')
    query = await generate_with_openai(SEARCH_QUERY_TEMPLATE.format(text=data.get('post_text')))

    if not query:
        await callback.message.answer(get_text('media_search_query_failed', lang))
        await choose_media_options(callback.message, state, action_type)
        return

    image_url = await search_google_image(query)

    if not image_url:
        await callback.message.answer(get_text('media_search_failed', lang).format(query=query))
        await choose_media_options(callback.message, state, action_type)
        return

    image_path = await download_and_clean_image(image_url)

    if not image_path:
        await callback.message.answer(get_text('media_download_failed', lang))
        await choose_media_options(callback.message, state, action_type)
        return

    await state.update_data(final_media=[image_path])
    await confirm_post_creation(callback.message, state, action_type)


@dp.callback_query(F.data == "media_original")
async def media_original(callback: types.CallbackQuery, state: FSMContext):
    action_type = "copy"  # This is always for copy
    data = await state.get_data()
    await state.update_data(final_media=[data.get('original_media_path')] if data.get('original_media_path') else [])

    # This button doesn't appear in the campaign flow, so no special check is needed.
    await confirm_post_creation(callback.message, state, action_type)


@dp.callback_query(F.data.startswith("media_none_"))
async def media_none(callback: types.CallbackQuery, state: FSMContext):
    action_type = callback.data.split('_')[-1]
    await state.update_data(final_media=[])
    await confirm_post_creation(callback.message, state, action_type)


@dp.callback_query(F.data == "publish_now", StateFilter(CreatePost.confirm, CopyPost.confirm))
async def publish_now(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    data = await state.get_data()
    await callback.message.edit_text(get_text('publishing_post', lang))
    try:
        # Send the post to the channel
        await send_post_to_channel(data['target_channel_id'], data['post_text'], data.get('final_media', []))

        # Log the post to the database
        post_id = str(uuid.uuid4())
        cursor.execute(
            """INSERT INTO published_posts (id, user_id, channel_id, text, media, publish_time, rating) 
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                post_id,
                callback.from_user.id,
                data['target_channel_id'],
                data['post_text'],
                json.dumps(data.get('final_media', [])),
                datetime.now().isoformat(),
                None  # Rating is initially NULL
            )
        )
        conn.commit()

        # Build feedback keyboard
        feedback_kb = InlineKeyboardBuilder()
        feedback_kb.button(text=get_text('feedback_good', lang), callback_data=f"feedback_1_{post_id}")
        feedback_kb.button(text=get_text('feedback_bad', lang), callback_data=f"feedback_-1_{post_id}")

        await callback.message.answer(get_text('publish_success', lang), reply_markup=feedback_kb.as_markup())

    except Exception as e:
        await callback.message.answer(get_text('publish_error', lang).format(error=e))
    finally:
        for path in data.get('final_media', []):
            if os.path.exists(path): os.remove(path)
        # Use the real message object from the callback
        await start(callback.message, state)


@dp.callback_query(F.data == "publish_schedule", StateFilter(CreatePost.confirm, CopyPost.confirm))
async def publish_schedule_start(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    current_state = await state.get_state()
    await state.set_state(CreatePost.schedule_time if "CreatePost" in current_state else CopyPost.schedule_time)
    await callback.message.edit_text(get_text('schedule_prompt', lang))


@dp.message(StateFilter(CreatePost.schedule_time, CopyPost.schedule_time))
async def publish_schedule_set(message: types.Message, state: FSMContext):
    lang = message.from_user.language_code
    try:
        schedule_time = datetime.strptime(message.text, "%Y-%m-%d %H:%M")
        if schedule_time < datetime.now() or schedule_time > datetime.now() + timedelta(days=365):
            await message.answer(get_text('schedule_invalid_date', lang))
            return
        data = await state.get_data()
        post_id = str(uuid.uuid4())
        cursor.execute(
            "INSERT INTO scheduled_posts (id, user_id, channel_id, text, media, schedule_time) VALUES (?, ?, ?, ?, ?, ?)",
            (post_id, message.from_user.id, data['target_channel_id'], data['post_text'],
             json.dumps(data.get('final_media', [])), schedule_time.isoformat()))
        conn.commit()

        # Schedule the main publication job
        scheduler.add_job(publish_post_job, 'date', run_date=schedule_time, args=[post_id], id=post_id)

        # Schedule the reminder job
        reminder_time = schedule_time - timedelta(hours=1)
        if reminder_time > datetime.now():
            scheduler.add_job(
                send_reminder_job,
                'date',
                run_date=reminder_time,
                args=[message.from_user.id, data['target_channel_id']],
                id=f"{post_id}_reminder"
            )

        await message.answer(
            get_text('schedule_success', lang).format(schedule_time=schedule_time.strftime('%d.%m.%Y в %H:%M')))
        await start(message, state)
    except ValueError:
        await message.answer(get_text('schedule_invalid_format', lang))


@dp.callback_query(F.data == "publish_cancel", StateFilter(CreatePost.confirm, CopyPost.confirm))
async def publish_cancel(callback: types.CallbackQuery, state: FSMContext):
    lang = callback.from_user.language_code
    data = await state.get_data()
    for path in data.get('final_media', []):
        if os.path.exists(path): os.remove(path)
    await callback.message.edit_text(get_text('action_cancelled', lang))
    # Use the real message object from the callback
    await start(callback.message, state)


@dp.callback_query(F.data.startswith("feedback_"))
async def process_feedback(callback: types.CallbackQuery):
    lang = callback.from_user.language_code
    parts = callback.data.split("_")
    rating = int(parts[1])
    post_id = parts[2]

    try:
        cursor.execute("UPDATE published_posts SET rating = ? WHERE id = ?", (rating, post_id))
        conn.commit()
        await callback.message.edit_text(get_text('feedback_thanks', lang))
    except Exception as e:
        logging.error(f"Ошибка при сохранении отзыва: {e}")
        # Optionally, inform the user that something went wrong
        await callback.answer("Произошла ошибка при сохранении отзыва.", show_alert=True)


# =============================================================================
# --- 10. ЗАПУСК БОТА ---
# =============================================================================
async def collect_analytics_job():
    logging.info("Запуск ежедневного сбора аналитики (Telethon)...")
    cursor.execute("SELECT channel_id FROM channels")
    all_channels = cursor.fetchall()

    async with telethon_lock:
        if not tg_client.is_connected(): await tg_client.start()
        for (channel_id_str,) in all_channels:
            try:
                channel_id_int = int(channel_id_str)
                full_channel = await tg_client(GetFullChannelRequest(channel=channel_id_int))
                member_count = full_channel.full_chat.participants_count

                cursor.execute("""
                    INSERT INTO analytics_data (channel_id, timestamp, member_count)
                    VALUES (?, ?, ?)
                """, (
                    channel_id_str,
                    datetime.now().isoformat(),
                    member_count
                ))
                conn.commit()
                logging.info(f"Успешно собрана аналитика для канала {channel_id_str} через Telethon")
                await asyncio.sleep(2)  # Avoid hitting API limits

            except Exception as e:
                logging.error(f"Не удалось собрать аналитику для канала {channel_id_str} через Telethon: {e}")
                continue
    logging.info("Сбор аналитики (Telethon) завершен.")


async def check_spying_campaigns():
    logging.info("Scheduler triggered: Starting to check spying campaigns...")
    cursor.execute(
        "SELECT id, user_id, target_channel_id, source_channel_link, manual_confirmation, media_option, last_processed_post_id FROM spying_campaigns WHERE is_active = 1")
    campaigns = cursor.fetchall()

    async with telethon_lock:
        if not tg_client.is_connected(): await tg_client.start()
        for camp in campaigns:
            camp_id, user_id, target_channel_id, source_link, manual_confirmation, media_option, last_post_id = camp
            try:
                entity = await tg_client.get_entity(source_link)
                # If it's the first run, just get the latest post ID and store it.
                if last_post_id is None:
                    latest_message = await tg_client.get_messages(entity, limit=1)
                    if latest_message:
                        last_post_id = latest_message[0].id
                        cursor.execute("UPDATE spying_campaigns SET last_processed_post_id = ? WHERE id = ?",
                                       (last_post_id, camp_id))
                        conn.commit()
                        logging.info(
                            f"Initial run for campaign {camp_id}. Last post ID set to {last_post_id}. No post will be sent.")
                    continue

                messages = await tg_client.get_messages(entity, min_id=last_post_id, limit=10)
                for message in reversed(messages):  # Process oldest first
                    if message.text and message.id > last_post_id:
                        # Paraphrase text
                        audience_query = "SELECT audience_profession, audience_location, audience_age, audience_interests FROM channels WHERE channel_id=?"
                        cursor.execute(audience_query, (target_channel_id,))
                        ch_data = cursor.fetchone()
                        audience = f"Профессия: {ch_data[0] or 'н/у'}, Место жительства: {ch_data[1] or 'н/у'}, Возраст: {ch_data[2] or 'н/у'}, Интересы: {ch_data[3] or 'н/у'}" if ch_data else "Общая"
                        paraphrase_prompt = PARAPHRASE_TEMPLATE.format(text=message.text, audience=audience,
                                                                       language="Русский")
                        new_text = await generate_with_openai(paraphrase_prompt)
                        if not new_text: continue

                        # Handle media
                        media_paths = []
                        if media_option == 'original' and message.media:
                            media_paths.append(await tg_client.download_media(message.media, file=MEDIA_DIR))
                        elif media_option == 'generate':
                            prompt = await generate_with_openai(IMAGE_PROMPT_TEMPLATE.format(text=new_text))
                            image_url = await generate_image_with_openai(prompt) if prompt else None
                            if image_url: media_paths.append(await download_and_clean_image(image_url))
                        elif media_option == 'search':
                            query = await generate_with_openai(SEARCH_QUERY_TEMPLATE.format(text=new_text))
                            image_url = await search_google_image(query) if query else None
                            if image_url: media_paths.append(await download_and_clean_image(image_url))

                        # Save and publish/confirm
                        post_id = str(uuid.uuid4())
                        cursor.execute(
                            "INSERT INTO scheduled_posts (id, user_id, channel_id, text, media, schedule_time) VALUES (?, ?, ?, ?, ?, ?)",
                            (post_id, user_id, target_channel_id, new_text, json.dumps(media_paths),
                             datetime.now().isoformat()))
                        conn.commit()

                        if manual_confirmation:
                            await send_confirmation_job(post_id)
                        else:
                            await publish_post_job(post_id)
                            # Only schedule next post if it's not a manual confirmation
                            await schedule_next_post(camp_id, message.id)

                        cursor.execute("UPDATE spying_campaigns SET last_processed_post_id = ? WHERE id = ?",
                                       (message.id, camp_id))
                        conn.commit()
                        # Process only one new post per check
                        break
            except Exception as e:
                logging.error(f"Error processing spying campaign {camp_id}: {e}")


async def on_startup(bot: Bot) -> None:
    """Действия при старте: установка вебхука."""
    # Важно: Убедитесь, что на вашем сервере настроен обратный прокси (например, Nginx),
    # который будет перенаправлять HTTPS-трафик с порта 443 на порт вашего приложения (WEB_SERVER_PORT).
    # Также необходим SSL-сертификат (например, от Let's Encrypt).
    webhook_url = f"{WEBHOOK_HOST}{WEBHOOK_PATH}"
    await bot.set_webhook(webhook_url)
    logging.info(f"Webhook установлен на {webhook_url}")


async def on_shutdown(bot: Bot) -> None:
    """Действия при остановке: удаление вебхука."""
    await bot.delete_webhook()
    logging.info("Webhook удален.")


async def main():
    logging.info("Setting up database...")
    setup_database()
    logging.info("Adding jobs to scheduler...")
    scheduler.add_job(collect_analytics_job, 'interval', days=1, misfire_grace_time=3600)
    scheduler.add_job(check_spying_campaigns, 'interval', minutes=1, misfire_grace_time=3600)
    logging.info("Starting scheduler...")
    scheduler.start()
    logging.info("Loading scheduled jobs...")
    load_scheduled_jobs()

    async with telethon_lock:
        await tg_client.start()

    logging.info("Бот запущен и готов к работе.")

    if RUN_MODE == 'webhook':
        # --- Webhook Mode ---
        logging.info("Запуск в режиме webhook...")
        # Register startup/shutdown handlers ONLY for webhook mode
        dp.startup.register(on_startup)
        dp.shutdown.register(on_shutdown)

        app = web.Application()
        webhook_requests_handler = SimpleRequestHandler(
            dispatcher=dp,
            bot=bot,
        )
        webhook_requests_handler.register(app, path=WEBHOOK_PATH)
        setup_application(app, dp, bot=bot)

        logging.info(f"Запуск веб-сервера на порту {WEB_SERVER_PORT}")
        await web._run_app(app, port=WEB_SERVER_PORT, host="0.0.0.0")
    else:
        # --- Polling Mode ---
        logging.info("Запуск в режиме polling...")
        # Ensure any existing webhook is deleted before starting polling
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Бот остановлен.")
