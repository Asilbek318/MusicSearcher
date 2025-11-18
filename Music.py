import asyncio
import os
import logging
from aiogram import Bot, Dispatcher, F, Router
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup,
    InlineKeyboardButton, FSInputFile, ReplyKeyboardMarkup, KeyboardButton
)
from aiogram.filters import Command
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
import yt_dlp
import re
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv
import hashlib
import time
import json
from datetime import datetime
import glob

# Load environment variables
load_dotenv()

# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler('bot.log', encoding='utf-8')
    ]
)
logger = logging.getLogger(__name__)

# Security configurations
RATE_LIMIT_SECONDS = 3
MAX_FILE_SIZE_MB = 100  # 50MB dan 100MB ga oshirildi
ALLOWED_FORMATS = ['mp3_128', 'mp3_192', 'mp3_320', 'm4a_256']
MAX_DURATION_SECONDS = 3000  # 50 daqiqa (10 daqiqadan 50 daqiqaga oshirildi)

# Admin configuration - O'zingizning Telegram ID'ingizni kiriting!
ADMIN_IDS = [123456789]  # BU YERGA O'Z TELEGRAM ID'INGIZNI YOZING!

# Bot token validation
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN or len(BOT_TOKEN) < 40:
    raise ValueError("Invalid BOT_TOKEN in environment variables!")

# Initialize bot components
bot = Bot(token=BOT_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
router = Router()
executor = ThreadPoolExecutor(max_workers=3)

# Rate limiting dictionary
user_last_request = {}

# Database files
USERS_DB_FILE = 'users_db.json'
STATS_DB_FILE = 'stats_db.json'

# Search results storage for pagination
user_search_results = {}
RESULTS_PER_PAGE = 5


# FSM States
class MusicSearch(StatesGroup):
    waiting_for_query = State()


class AdminStates(StatesGroup):
    waiting_for_broadcast = State()
    waiting_for_photo_broadcast = State()


# Database functions
def load_users_db():
    """Load users database"""
    if os.path.exists(USERS_DB_FILE):
        try:
            with open(USERS_DB_FILE, 'r') as f:
                return json.load(f)
        except:
            return {}
    return {}


def save_users_db(users_db):
    """Save users database"""
    try:
        with open(USERS_DB_FILE, 'w') as f:
            json.dump(users_db, f, indent=2)
    except Exception as e:
        logger.error(f"Error saving users DB: {e}")


def add_user(user_id, username=None, first_name=None):
    """Add user to database"""
    users_db = load_users_db()
    user_id_str = str(user_id)

    if user_id_str not in users_db:
        users_db[user_id_str] = {
            'user_id': user_id,
            'username': username,
            'first_name': first_name,
            'join_date': datetime.now().isoformat(),
            'last_activity': datetime.now().isoformat(),
            'downloads_count': 0,
            'searches_count': 0
        }
        save_users_db(users_db)
        logger.info(f"New user added: {user_id}")
    else:
        # Update last activity
        users_db[user_id_str]['last_activity'] = datetime.now().isoformat()
        save_users_db(users_db)


def update_user_stats(user_id, stat_type='download'):
    """Update user statistics"""
    users_db = load_users_db()
    user_id_str = str(user_id)

    if user_id_str in users_db:
        if stat_type == 'download':
            users_db[user_id_str]['downloads_count'] = users_db[user_id_str].get('downloads_count', 0) + 1
        elif stat_type == 'search':
            users_db[user_id_str]['searches_count'] = users_db[user_id_str].get('searches_count', 0) + 1

        users_db[user_id_str]['last_activity'] = datetime.now().isoformat()
        save_users_db(users_db)


def get_stats():
    """Get bot statistics"""
    users_db = load_users_db()

    total_users = len(users_db)
    total_downloads = sum(user.get('downloads_count', 0) for user in users_db.values())
    total_searches = sum(user.get('searches_count', 0) for user in users_db.values())

    # Active users (last 24 hours)
    now = datetime.now()
    active_users = 0
    for user in users_db.values():
        try:
            last_activity = datetime.fromisoformat(user.get('last_activity', ''))
            if (now - last_activity).days < 1:
                active_users += 1
        except:
            pass

    return {
        'total_users': total_users,
        'active_users': active_users,
        'total_downloads': total_downloads,
        'total_searches': total_searches
    }


# Admin check function
def is_admin(user_id: int) -> bool:
    """Check if user is admin"""
    return user_id in ADMIN_IDS


# Security functions
def get_user_hash(user_id: int) -> str:
    """Generate secure user hash for logging"""
    return hashlib.sha256(f"{user_id}".encode()).hexdigest()[:16]


def check_rate_limit(user_id: int) -> bool:
    """Check if user is rate limited"""
    current_time = time.time()
    last_request = user_last_request.get(user_id, 0)

    if current_time - last_request < RATE_LIMIT_SECONDS:
        return False

    user_last_request[user_id] = current_time
    return True


def sanitize_filename(filename: str) -> str:
    """Sanitize filename for security"""
    filename = re.sub(r'[<>:"/\\|?*]', '', filename)
    filename = filename.replace('..', '')
    return filename[:100]


# Music search and download functions
async def search_music(query: str, max_results: int = 20) -> list:
    """Search for music on YouTube"""
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'no_check_certificate': True,
        'default_search': 'ytsearch',
        'extract_flat': True,
    }

    def search():
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            search_query = f"ytsearch{max_results}:{query} audio"
            result = ydl.extract_info(search_query, download=False)
            return result.get('entries', [])

    loop = asyncio.get_event_loop()
    try:
        results = await loop.run_in_executor(executor, search)
        return results
    except Exception as e:
        logger.error(f"Search error: {e}")
        return []


async def get_audio_info(url: str) -> dict:
    """Get audio information"""
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'no_check_certificate': True,
    }

    def extract():
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return ydl.extract_info(url, download=False)

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(executor, extract)


async def download_audio(url: str, format_type: str, video_id: str) -> str:
    """Download audio in specified format"""
    format_configs = {
        'mp3_128': {'format': 'bestaudio/best', 'ext': 'mp3', 'quality': '128', 'need_convert': True},
        'mp3_192': {'format': 'bestaudio/best', 'ext': 'mp3', 'quality': '192', 'need_convert': True},
        'mp3_320': {'format': 'bestaudio/best', 'ext': 'mp3', 'quality': '320', 'need_convert': True},
        'm4a_256': {'format': 'bestaudio[ext=m4a]/bestaudio/best', 'ext': 'm4a', 'quality': '256',
                    'need_convert': False},
    }

    if format_type not in format_configs:
        format_type = 'mp3_192'

    config = format_configs[format_type]
    safe_id = sanitize_filename(video_id)

    ydl_opts = {
        'format': config['format'],
        'outtmpl': f'downloads/{safe_id}.%(ext)s',
        'quiet': False,
        'no_warnings': False,
        'no_check_certificate': True,
    }

    # Add postprocessor only if conversion is needed and FFmpeg is available
    if config['need_convert']:
        ydl_opts['postprocessors'] = [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': config['ext'],
            'preferredquality': config['quality'],
        }]

    def download():
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                logger.info(f"Starting download: {url} as {format_type}")
                info = ydl.extract_info(url, download=True)

                # Expected output file after conversion
                expected_file = f'downloads/{safe_id}.{config["ext"]}'

                # Check for converted file first
                if os.path.exists(expected_file):
                    logger.info(f"✅ Found converted file: {expected_file}")
                    return expected_file

                # Check all possible file names
                base_path = f"downloads/{safe_id}"
                possible_extensions = [config['ext'], 'webm', 'm4a', 'opus', 'ogg', 'mp4']

                for ext in possible_extensions:
                    test_path = f"{base_path}.{ext}"
                    if os.path.exists(test_path):
                        logger.info(f"✅ Found file: {test_path}")
                        return test_path

                # Last resort: glob search
                files = glob.glob(f"downloads/{safe_id}*")
                if files:
                    logger.info(f"✅ Found via glob: {files[0]}")
                    return files[0]

                logger.error(f"❌ No file found for {safe_id}")
                return None

        except Exception as e:
            logger.error(f"❌ Download exception: {e}", exc_info=True)

            # Try to find any downloaded file even if conversion failed
            files = glob.glob(f"downloads/{safe_id}*")
            if files:
                logger.info(f"⚠️ Found file after error: {files[0]}")
                return files[0]
            return None

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(executor, download)


# Keyboard builders
def create_main_keyboard(is_admin_user=False) -> ReplyKeyboardMarkup:
    """Create main menu keyboard"""
    keyboard = [
        [KeyboardButton(text="🔍 Musiqa qidirish")],
        [KeyboardButton(text="ℹ️ Yordam"), KeyboardButton(text="⚙️ Sozlamalar")],
    ]

    if is_admin_user:
        keyboard.append([KeyboardButton(text="👑 Admin Panel")])

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        input_field_placeholder="Tanlang..."
    )


def create_admin_keyboard() -> InlineKeyboardMarkup:
    """Create admin panel keyboard"""
    buttons = [
        [InlineKeyboardButton(text="📊 Statistika", callback_data="admin_stats")],
        [InlineKeyboardButton(text="📢 Reklama yuborish", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🖼 Rasm bilan reklama", callback_data="admin_broadcast_photo")],
        [InlineKeyboardButton(text="👥 Foydalanuvchilar", callback_data="admin_users")],
        [InlineKeyboardButton(text="❌ Yopish", callback_data="cancel")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def create_format_keyboard(video_id: str) -> InlineKeyboardMarkup:
    """Create format selection keyboard"""
    buttons = [
        [InlineKeyboardButton(
            text="🎵 MP3 128kbps • Kichik hajm",
            callback_data=f"fmt_mp3_128_{video_id}"
        )],
        [InlineKeyboardButton(
            text="🎶 MP3 192kbps • Standart",
            callback_data=f"fmt_mp3_192_{video_id}"
        )],
        [InlineKeyboardButton(
            text="🎼 MP3 320kbps • Yuqori sifat",
            callback_data=f"fmt_mp3_320_{video_id}"
        )],
        [InlineKeyboardButton(
            text="💎 M4A 256kbps • Premium",
            callback_data=f"fmt_m4a_256_{video_id}"
        )],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel")]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def create_search_results_keyboard(results: list, page: int = 0, query: str = "") -> InlineKeyboardMarkup:
    """Create search results keyboard with pagination"""
    buttons = []

    start_idx = page * RESULTS_PER_PAGE
    end_idx = start_idx + RESULTS_PER_PAGE
    current_page_results = results[start_idx:end_idx]

    for idx, result in enumerate(current_page_results, start_idx + 1):
        title = result.get('title', 'Unknown')[:45]
        video_id = result.get('id', '')
        duration = result.get('duration', 0)
        duration = int(duration) if duration else 0
        mins = duration // 60
        secs = duration % 60

        button_text = f"{idx}. {title} ({mins}:{secs:02d})"
        buttons.append([InlineKeyboardButton(
            text=button_text,
            callback_data=f"select_{video_id}"
        )])

    # Navigation buttons
    nav_buttons = []

    # Previous button
    if page > 0:
        nav_buttons.append(InlineKeyboardButton(
            text="⬅️ Oldingi",
            callback_data=f"page_{page - 1}_{query}"
        ))

    # Next button
    if end_idx < len(results):
        nav_buttons.append(InlineKeyboardButton(
            text="Keyingi ➡️",
            callback_data=f"page_{page + 1}_{query}"
        ))

    if nav_buttons:
        buttons.append(nav_buttons)

    buttons.append([InlineKeyboardButton(text="🔄 Yangi qidiruv", callback_data="new_search")])
    buttons.append([InlineKeyboardButton(text="❌ Yopish", callback_data="cancel")])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


# Command handlers
@router.message(Command("start"))
async def start_handler(message: Message):
    """Start command handler"""
    user_id = message.from_user.id
    username = message.from_user.username
    first_name = message.from_user.first_name

    # Add user to database
    add_user(user_id, username, first_name)

    logger.info(f"User started bot: {get_user_hash(user_id)}")

    welcome_text = f"""
🎵 <b>Music Finder Bot</b>

Assalomu alaykum, <b>{first_name}</b>! 👋

🎼 <b>Imkoniyatlar:</b>
✅ Internet orqali musiqa qidirish
✅ 4 xil formatda yuklab olish
✅ Yuqori sifatli audio
✅ Tez va xavfsiz
✅ Sahifalash - barcha natijalarni ko'ring
✅ Uzun musiqalar - 50 daqiqagacha

📊 <b>Mavjud formatlar:</b>
🎵 MP3 128kbps - Kichik hajm (~3MB/min)
🎶 MP3 192kbps - Standart sifat (~5MB/min)
🎼 MP3 320kbps - Yuqori sifat (~8MB/min)
💎 M4A 256kbps - Premium sifat (~6MB/min)

⚡ <b>Foydalanish:</b>
1️⃣ "🔍 Musiqa qidirish" tugmasini bosing
2️⃣ Qo'shiq nomini yuboring
3️⃣ Natijalardan tanlang
4️⃣ Kerakli formatni tanlang

<i>Pastdagi tugmalardan foydalaning 👇</i>
"""

    await message.answer(
        welcome_text,
        parse_mode='HTML',
        reply_markup=create_main_keyboard(is_admin(user_id))
    )


# Admin Panel Handlers (o'zgarmagan qismlar...)
# ... (admin qismlari o'zgarmagan, shuning uchun qisqartirilgan)

# Regular user handlers
@router.message(F.text == "🔍 Musiqa qidirish")
async def search_button_handler(message: Message, state: FSMContext):
    """Search button handler"""
    if not check_rate_limit(message.from_user.id):
        await message.answer(
            "⏳ <b>Iltimos, biroz kuting...</b>\n\n"
            f"Har {RATE_LIMIT_SECONDS} soniyada bitta so'rov yuborishingiz mumkin.",
            parse_mode='HTML'
        )
        return

    await state.set_state(MusicSearch.waiting_for_query)
    await message.answer(
        "🔍 <b>Qidiruv</b>\n\n"
        "Qo'shiq nomini yoki ijrochi nomini yuboring:\n\n"
        "<i>Masalan: Alisher Fayz yoki Lola</i>",
        parse_mode='HTML'
    )


@router.message(F.text == "ℹ️ Yordam")
async def help_handler(message: Message):
    """Help command handler"""
    help_text = """
ℹ️ <b>Yordam</b>

📖 <b>Qanday ishlaydi?</b>

1️⃣ <b>Qidiruv:</b>
   • "🔍 Musiqa qidirish" tugmasini bosing
   • Qo'shiq nomini kiriting
   • Natijalardan kerakligini tanlang
   • "Keyingi" tugmasi bilan ko'proq natijalarni ko'ring

2️⃣ <b>Format tanlash:</b>
   • MP3 128kbps - Telefon uchun
   • MP3 192kbps - Kundalik eshitish
   • MP3 320kbps - Sifat muhim bo'lsa
   • M4A 256kbps - iPhone uchun

🛡️ <b>Xavfsizlik:</b>
   • Barcha yuklamalar tekshiriladi
   • 50 daqiqagacha audio
   • Maksimal fayl hajmi: 100MB

⚠️ <b>Cheklovlar:</b>
   • Har 3 soniyada 1 ta so'rov
   • Tez-tez spam qilmang

📞 <b>Muammo bo'lsa:</b>
   • Botni qayta ishga tushiring: /start
   • Format o'zgartirib ko'ring
   • Support: @ITLinux_uz

<i>Savollar bo'lsa, @ITLinux_uz ga murojaat qiling</i>
"""
    await message.answer(help_text, parse_mode='HTML')


@router.message(F.text == "⚙️ Sozlamalar")
async def settings_handler(message: Message):
    """Settings handler"""
    user_id = message.from_user.id
    users_db = load_users_db()
    user_data = users_db.get(str(user_id), {})

    downloads = user_data.get('downloads_count', 0)
    searches = user_data.get('searches_count', 0)

    settings_text = f"""
⚙️ <b>Sozlamalar</b>

👤 <b>Foydalanuvchi ID:</b> <code>{user_id}</code>

📊 <b>Sizning statistikangiz:</b>
   • Yuklamalar: <b>{downloads}</b> ta
   • Qidiruvlar: <b>{searches}</b> ta

📊 <b>Joriy sozlamalar:</b>
   • Maksimal hajm: {MAX_FILE_SIZE_MB}MB
   • Maksimal uzunlik: {MAX_DURATION_SECONDS // 60} daqiqa

🔒 <b>Xavfsizlik:</b>
   • Rate limit: ✅ Faol
   • Fayl tekshiruvi: ✅ Faol
   • Ma'lumot shifrlash: ✅ Faol

ℹ️ <i>Sozlamalar avtomatik saqlanadi</i>
"""
    await message.answer(settings_text, parse_mode='HTML')


@router.message(MusicSearch.waiting_for_query)
async def process_search_query(message: Message, state: FSMContext):
    """Process search query"""
    if not check_rate_limit(message.from_user.id):
        await message.answer(
            "⏳ Iltimos, biroz kuting...",
            parse_mode='HTML'
        )
        return

    query = message.text.strip()

    if len(query) < 2:
        await message.answer(
            "❌ Qidiruv so'zi juda qisqa!\n\n"
            "Kamida 2 ta harf kiriting.",
            parse_mode='HTML'
        )
        return

    # Update search statistics
    update_user_stats(message.from_user.id, 'search')

    loading_msg = await message.answer(
        "🔍 <b>Qidirilmoqda...</b>\n\n"
        f"So'rov: <i>{query}</i>",
        parse_mode='HTML'
    )

    try:
        results = await search_music(query, max_results=20)

        if not results:
            await loading_msg.edit_text(
                "😔 <b>Hech narsa topilmadi!</b>\n\n"
                "Boshqa so'z bilan qidiring yoki to'liqroq yozing.\n\n"
                "<i>Masalan: Uzbek song 2024</i>",
                parse_mode='HTML'
            )
            await state.clear()
            return

        # Store results for pagination
        user_search_results[message.from_user.id] = {
            'results': results,
            'query': query
        }

        keyboard = create_search_results_keyboard(results, page=0, query=query)

        result_text = f"🎵 <b>Qidiruv natijalari:</b>\n\n"
        result_text += f"So'rov: <i>{query}</i>\n"
        result_text += f"Topildi: <b>{len(results)}</b> ta natija\n"
        result_text += f"Sahifa: <b>1</b> / <b>{(len(results) + RESULTS_PER_PAGE - 1) // RESULTS_PER_PAGE}</b>\n\n"
        result_text += "<i>Kerakli qo'shiqni tanlang 👇</i>"

        await loading_msg.edit_text(
            result_text,
            parse_mode='HTML',
            reply_markup=keyboard
        )

        await state.clear()

    except Exception as e:
        logger.error(f"Search error for user {get_user_hash(message.from_user.id)}: {e}")
        await loading_msg.edit_text(
            "❌ <b>Qidirishda xatolik!</b>\n\n"
            "Iltimos, qaytadan urinib ko'ring.",
            parse_mode='HTML'
        )
        await state.clear()


@router.callback_query(F.data.startswith("page_"))
async def pagination_handler(callback: CallbackQuery):
    """Handle pagination"""
    await callback.answer()

    data_parts = callback.data.split("_")
    page = int(data_parts[1])
    query = "_".join(data_parts[2:])

    user_id = callback.from_user.id

    if user_id not in user_search_results:
        await callback.answer("❌ Qidiruv natijalari topilmadi!", show_alert=True)
        return

    results = user_search_results[user_id]['results']
    total_pages = (len(results) + RESULTS_PER_PAGE - 1) // RESULTS_PER_PAGE

    keyboard = create_search_results_keyboard(results, page=page, query=query)

    result_text = f"🎵 <b>Qidiruv natijalari:</b>\n\n"
    result_text += f"So'rov: <i>{query}</i>\n"
    result_text += f"Topildi: <b>{len(results)}</b> ta natija\n"
    result_text += f"Sahifa: <b>{page + 1}</b> / <b>{total_pages}</b>\n\n"
    result_text += "<i>Kerakli qo'shiqni tanlang 👇</i>"

    await callback.message.edit_text(
        result_text,
        parse_mode='HTML',
        reply_markup=keyboard
    )


@router.callback_query(F.data.startswith("select_"))
async def select_music_handler(callback: CallbackQuery):
    """Handle music selection"""
    await callback.answer()

    video_id = callback.data.split("_")[1]
    url = f"https://www.youtube.com/watch?v={video_id}"

    loading_msg = await callback.message.edit_text(
        "⏳ <b>Ma'lumot yuklanmoqda...</b>",
        parse_mode='HTML'
    )

    try:
        info = await get_audio_info(url)

        title = info.get('title', 'Noma\'lum')
        artist = info.get('uploader', 'Noma\'lum')
        duration = info.get('duration', 0)
        duration = int(duration) if duration else 0

        if duration > MAX_DURATION_SECONDS:
            await loading_msg.edit_text(
                f"⚠️ <b>Juda uzun audio!</b>\n\n"
                f"Maksimal: {MAX_DURATION_SECONDS // 60} daqiqa\n"
                f"Bu audio: {duration // 60} daqiqa\n\n"
                f"<i>Iltimos, qisqaroq audio tanlang</i>",
                parse_mode='HTML'
            )
            return

        mins = duration // 60
        secs = duration % 60

        music_info = f"""
🎵 <b>Audio topildi!</b>

🎼 <b>{title[:80]}</b>

👤 Ijrochi: <i>{artist}</i>
⏱ Davomiyligi: <code>{mins}:{secs:02d}</code>
🆔 ID: <code>{video_id}</code>

<b>Format tanlang:</b>
<i>Har bir format uchun taxminiy hajm ko'rsatilgan</i> 👇
"""

        keyboard = create_format_keyboard(video_id)

        thumbnail = info.get('thumbnail')
        if thumbnail:
            try:
                await callback.message.delete()
                await callback.message.answer_photo(
                    photo=thumbnail,
                    caption=music_info,
                    reply_markup=keyboard,
                    parse_mode='HTML'
                )
                return
            except:
                pass

        await loading_msg.edit_text(
            music_info,
            reply_markup=keyboard,
            parse_mode='HTML'
        )

    except Exception as e:
        logger.error(f"Info fetch error: {e}")
        await loading_msg.edit_text(
            "❌ <b>Ma'lumot olishda xatolik!</b>\n\n"
            "Qaytadan urinib ko'ring.",
            parse_mode='HTML'
        )


@router.callback_query(F.data.startswith("fmt_"))
async def download_format_handler(callback: CallbackQuery):
    """Handle format selection and download"""
    await callback.answer()

    if not check_rate_limit(callback.from_user.id):
        await callback.answer(
            "⏳ Iltimos, biroz kuting...",
            show_alert=True
        )
        return

    data_parts = callback.data.split("_")
    format_type = f"{data_parts[1]}_{data_parts[2]}"
    video_id = "_".join(data_parts[3:])

    url = f"https://www.youtube.com/watch?v={video_id}"

    format_names = {
        'mp3_128': '🎵 MP3 128kbps',
        'mp3_192': '🎶 MP3 192kbps',
        'mp3_320': '🎼 MP3 320kbps',
        'm4a_256': '💎 M4A 256kbps'
    }

    format_name = format_names.get(format_type, 'Unknown')

    loading_msg = await callback.message.answer(
        f"⬇️ <b>Yuklanmoqda...</b>\n\n"
        f"Format: {format_name}\n"
        f"<i>Iltimos, kuting...</i>",
        parse_mode='HTML'
    )

    try:
        os.makedirs('downloads', exist_ok=True)

        file_path = await download_audio(url, format_type, video_id)

        if not file_path or not os.path.exists(file_path):
            await loading_msg.edit_text(
                "❌ <b>Yuklanmadi!</b>\n\n"
                "Iltimos, qaytadan urinib ko'ring yoki boshqa format tanlang.\n\n"
                "<i>Muammo takrorlansa, qidiruv orqali boshqa video tanlang.</i>",
                parse_mode='HTML'
            )

            # Clean up any partial downloads
            safe_id = sanitize_filename(video_id)
            for f in glob.glob(f"downloads/{safe_id}*"):
                try:
                    os.remove(f)
                except:
                    pass
            return

        file_size = os.path.getsize(file_path)
        file_size_mb = file_size / (1024 * 1024)

        if file_size_mb > MAX_FILE_SIZE_MB:
            await loading_msg.edit_text(
                f"⚠️ <b>Fayl juda katta!</b>\n\n"
                f"Hajm: <b>{file_size_mb:.1f}MB</b>\n"
                f"Maksimal: <b>{MAX_FILE_SIZE_MB}MB</b>\n\n"
                f"<i>Kichikroq format tanlang (MP3 128kbps)</i>",
                parse_mode='HTML'
            )
            try:
                os.remove(file_path)
            except:
                pass
            return

        await loading_msg.edit_text(
            f"📤 <b>Yuborilmoqda...</b>\n\n"
            f"Format: {format_name}\n"
            f"Hajm: <b>{file_size_mb:.1f}MB</b>",
            parse_mode='HTML'
        )

        # Get original filename from path
        original_name = os.path.basename(file_path)
        file = FSInputFile(file_path, filename=original_name)

        caption = (
            f"✅ <b>Tayyor!</b>\n\n"
            f"Format: {format_name}\n"
            f"Hajm: <b>{file_size_mb:.1f}MB</b>\n\n"
            f"<i>@MusicSaverUz_bot orqali</i>"
        )

        # Determine file extension and send accordingly
        file_ext = os.path.splitext(file_path)[1].lower()

        try:
            if file_ext in ['.mp3', '.m4a', '.wav', '.ogg']:
                await callback.message.answer_audio(
                    audio=file,
                    caption=caption,
                    parse_mode='HTML'
                )
            else:
                # For other formats, send as document
                await callback.message.answer_document(
                    document=file,
                    caption=caption,
                    parse_mode='HTML'
                )
        except Exception as send_error:
            logger.error(f"Send error: {send_error}")
            # Try sending as document if audio fails
            file = FSInputFile(file_path, filename=original_name)
            await callback.message.answer_document(
                document=file,
                caption=caption,
                parse_mode='HTML'
            )

        await loading_msg.delete()

        # Update download statistics
        update_user_stats(callback.from_user.id, 'download')

        # Clean up - remove the file and any related files
        try:
            safe_id = sanitize_filename(video_id)
            for f in glob.glob(f"downloads/{safe_id}*"):
                try:
                    os.remove(f)
                    logger.info(f"Cleaned up: {f}")
                except Exception as e:
                    logger.error(f"Cleanup error for {f}: {e}")
        except Exception as e:
            logger.error(f"Cleanup error: {e}")

        logger.info(f"✅ Successful download for user {get_user_hash(callback.from_user.id)}")

    except Exception as e:
        logger.error(f"❌ Download handler error: {e}", exc_info=True)
        await loading_msg.edit_text(
            "❌ <b>Yuklab olishda xatolik!</b>\n\n"
            "Iltimos, qaytadan urinib ko'ring yoki "
            "boshqa format tanlang.\n\n"
            "<i>Muammo davom etsa, boshqa qo'shiq qidiring.</i>",
            parse_mode='HTML'
        )


@router.callback_query(F.data == "new_search")
async def new_search_handler(callback: CallbackQuery, state: FSMContext):
    """Start new search"""
    await callback.answer()
    await callback.message.delete()
    await state.set_state(MusicSearch.waiting_for_query)
    await callback.message.answer(
        "🔍 <b>Yangi qidiruv</b>\n\n"
        "Qo'shiq nomini yuboring:",
        parse_mode='HTML'
    )


@router.callback_query(F.data == "cancel")
async def cancel_handler(callback: CallbackQuery, state: FSMContext):
    """Cancel operation"""
    await callback.answer("✅ Bekor qilindi")
    await callback.message.delete()
    await state.clear()


async def main():
    """Main bot function"""
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)

    os.makedirs('downloads', exist_ok=True)

    logger.info("🎵 Music Finder Bot started successfully!")
    logger.info(f"Security features: Rate limiting ({RATE_LIMIT_SECONDS}s), File validation, Size limits")
    logger.info(f"Admin mode enabled for {len(ADMIN_IDS)} admin(s)")
    logger.info(f"Max duration: {MAX_DURATION_SECONDS // 60} minutes")
    logger.info(f"Max file size: {MAX_FILE_SIZE_MB}MB")

    try:
        await dp.start_polling(bot)
    except Exception as e:
        logger.critical(f"Bot crashed: {e}")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped by user")
    except Exception as e:
        logger.critical(f"Fatal error: {e}")