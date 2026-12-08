import os
import asyncio
import logging
import secrets
import tempfile
import shutil
import threading
from pathlib import Path

import yt_dlp
import imageio_ffmpeg

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ================= CONFIG =================

BOT_TOKEN = os.getenv("BOT_TOKEN")
HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME")
PORT = int(os.getenv("PORT", "10000"))

WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", "telegram")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", secrets.token_urlsafe(32))

DEFAULT_CHANNEL = os.getenv("REQUIRED_CHANNEL", "@AyiBots")
DEFAULT_CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/AyiBots")

DEFAULT_WELCOME = (
    "Hello! 🚀\n\n"
    "Welcome to AyiMediaDownloader.\n\n"
    "Send a video link from:\n"
    "YouTube | Instagram | TikTok | Facebook | X\n\n"
    "Other websites supported by yt-dlp may also work."
)

DEFAULT_ADMIN_CONTACT = os.getenv("ADMIN_CONTACT", "the AyiMediaDownloader admin")

COOKIE_FILE = "/etc/secrets/youtube_cookies.txt"
FFMPEG_PATH = imageio_ffmpeg.get_ffmpeg_exe()
MAX_FILE_SIZE = 49 * 1024 * 1024

PROXY_URL = os.getenv("PROXY_URL")

CHECK_CALLBACK = "membership:check"
CANCEL_CALLBACK = "download:cancel"

try:
    ADMIN_IDS = {
        int(value.strip())
        for value in os.getenv("ADMIN_IDS", "").split(",")
        if value.strip()
    }
except ValueError:
    ADMIN_IDS = set()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def current_settings(context):
    """Return runtime settings, initializing defaults when needed."""
    settings = context.application.bot_data.setdefault("settings", {})
    settings.setdefault("channel", DEFAULT_CHANNEL)
    settings.setdefault("channel_url", DEFAULT_CHANNEL_URL)
    settings.setdefault("welcome", DEFAULT_WELCOME)
    settings.setdefault("admin_contact", DEFAULT_ADMIN_CONTACT)
    return settings


def is_admin(update):
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)


def admin_contact_line(context):
    contact = current_settings(context)["admin_contact"]
    return f"Please contact {contact} for help."


def membership_keyboard():
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "📢 Join the channel",
                    url=DEFAULT_CHANNEL_URL,
                )
            ],
            [
                InlineKeyboardButton(
                    "✅ I’ve Joined — Check Again",
                    callback_data=CHECK_CALLBACK,
                )
            ],
        ]
    )


def find_deno():
    """Find Deno, which yt-dlp may use for YouTube support."""
    found = shutil.which("deno")
    if found:
        return found

    candidate = Path.home() / ".deno" / "bin" / "deno"
    if candidate.is_file():
        return str(candidate)

    return None


DENO_PATH = find_deno() or "/opt/render/project/src/.deno/bin/deno"


def load_cookies(options, folder):
    if not os.path.isfile(COOKIE_FILE):
        logger.warning("YouTube cookies not found: %s", COOKIE_FILE)
        return

    temp_cookie = os.path.join(folder, "cookies.txt")
    shutil.copyfile(COOKIE_FILE, temp_cookie)

    cookie_size = os.path.getsize(temp_cookie)
    if cookie_size == 0:
        logger.error("YouTube cookie file is empty")
        return

    options["cookiefile"] = temp_cookie
    logger.info("YouTube cookies loaded. Size: %s bytes", cookie_size)


def base_options(folder):
    """Build options shared by metadata extraction and downloads."""
    options = {
        "noplaylist": True,
        "socket_timeout": 45,
        "retries": 3,
        "quiet": False,
        "no_warnings": False,
        "verbose": os.getenv("YTDLP_VERBOSE", "1") == "1",
        "ffmpeg_location": FFMPEG_PATH,
    }

    if DENO_PATH:
        options["js_runtimes"] = {"deno": {"path": DENO_PATH}}

    if PROXY_URL:
        options["proxy"] = PROXY_URL

    load_cookies(options, folder)
    
    return options


def friendly_error(error):
    """Map common yt-dlp errors to clear English messages."""
    text = str(error).lower()

    if "private video" in text or "login" in text or "members-only" in text:
        return (
            "This media is private or requires an account, so it cannot be "
            "downloaded here."
        )

    if "unsupported url" in text or "not a valid url" in text:
        return "This link is not supported. Please check the link and try again."

    if "requested format is not available" in text:
        return (
            "That video quality is unavailable. Please choose another quality."
        )

    if "max-filesize" in text or "file is larger" in text:
        return (
            "This file is larger than the 49 MB limit. "
            "Please try a lower quality or MP3."
        )

    if "sign in to confirm" in text or "not a bot" in text:
        return (
            "The website could not process this request from the server. "
            "Please try again later."
        )

    return (
        "An error occurred while processing your request. "
        "Please try again later."
    )


def format_duration(seconds):
    if not seconds:
        return "Unknown"

    seconds = int(seconds)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)

    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


async def is_member(update, context):
    user = update.effective_user
    if not user:
        return False

    settings = current_settings(context)

    try:
        member = await context.bot.get_chat_member(
            chat_id=settings["channel"],
            user_id=user.id,
        )
        return member.status in ("member", "administrator", "creator")
    except Exception:
        logger.exception(
            "Could not check membership in %s",
            settings["channel"],
        )
        return False


async def require_membership(update, context):
    if await is_member(update, context):
        return True

    settings = current_settings(context)
    message = update.effective_message

    if message:
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "📢 Join the channel",
                        url=settings["channel_url"],
                    )
                ],
                [
                    InlineKeyboardButton(
                        "✅ I’ve Joined — Check Again",
                        callback_data=CHECK_CALLBACK,
                    )
                ],
            ]
        )

        await message.reply_text(
            "🔒 Please join our channel before using "
            "AyiMediaDownloader:\n"
            f"{settings['channel']}\n\n"
            "After joining, tap “I’ve Joined — Check Again”.",
            reply_markup=keyboard,
        )

    return False


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return

    if not await require_membership(update, context):
        return

    settings = current_settings(context)
    await update.message.reply_text(settings["welcome"])


async def membership_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if query.data != CHECK_CALLBACK:
        return

    if await is_member(update, context):
        await query.edit_message_text(
            "✅ Membership confirmed!\n"
            "Send a video link or use /start to continue."
        )
    else:
        await query.answer(
            "I couldn’t confirm your membership yet. "
            "Join the channel and try again.",
            show_alert=True,
        )


# ================= ADMIN COMMANDS =================

async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    await update.effective_message.reply_text(
        "AyiMediaDownloader admin commands:\n\n"
        "/setchannel @channel https://t.me/channel\n"
        "/setwelcome Your new welcome message\n"
        "/setcontact @admin_username\n\n"
        "These runtime settings reset when the bot restarts."
    )


async def setchannel_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Usage:\n/setchannel @channel https://t.me/channel"
        )
        return

    channel, channel_url = context.args[0], context.args[1]
    if not channel.startswith("@") or not channel_url.startswith("https://t.me/"):
        await update.effective_message.reply_text(
            "Please provide a public channel username and its t.me link."
        )
        return

    settings = current_settings(context)
    settings["channel"] = channel
    settings["channel_url"] = channel_url

    await update.effective_message.reply_text(
        f"✅ Required channel updated to {channel}."
    )


async def setwelcome_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    raw_text = update.effective_message.text or ""
    parts = raw_text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await update.effective_message.reply_text(
            "Usage:\n/setwelcome Your new welcome message"
        )
        return

    current_settings(context)["welcome"] = parts[1].strip()
    await update.effective_message.reply_text("✅ Welcome message updated.")

async def support_command(update, context):
    settings = current_settings(context)
    await update.effective_message.reply_text(
        f"For help, contact {settings['admin_contact']}."
    )

async def setcontact_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_admin(update):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    raw_text = update.effective_message.text or ""
    parts = raw_text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await update.effective_message.reply_text(
            "Usage:\n/setcontact @admin_username"
        )
        return

    current_settings(context)["admin_contact"] = parts[1].strip()
    await update.effective_message.reply_text("✅ Admin contact updated.")
    # ================= DOWNLOAD INFO =================

def extract_info(url):
    with tempfile.TemporaryDirectory() as temp_dir:
        options = base_options(temp_dir)

        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)

            if not info:
                raise Exception("No media information was returned.")

            formats = info.get("formats") or []
            logger.info(
                "Extraction: title=%s | formats=%s",
                info.get("title"),
                len(formats),
            )

            if not formats:
                raise Exception("No downloadable formats were found.")

            return info


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    if not await require_membership(update, context):
        return

    url = update.message.text.strip()

    if not url.startswith(("https://", "http://")):
        await update.message.reply_text(
            "❌ Please send a valid video link."
        )
        return

    status_message = await update.message.reply_text(
        "⏳ Checking your link..."
    )

    try:
        info = await asyncio.to_thread(extract_info, url)
        title = info.get("title") or "Media"
        duration = format_duration(info.get("duration"))
        context.user_data["url"] = url

        keyboard = [
            [
                InlineKeyboardButton("1080p", callback_data="1080"),
                InlineKeyboardButton("720p", callback_data="720"),
                InlineKeyboardButton("480p", callback_data="480"),
            ],
            [
                InlineKeyboardButton(
                    "🎵 Download MP3",
                    callback_data="mp3",
                )
            ],
        ]

        await status_message.edit_text(
            f"📌 {title}\n"
            f"⏱ Duration: {duration}\n\n"
            "Choose your preferred quality:",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )

    except Exception as error:
        logger.exception("Media extraction failed")
        await status_message.edit_text(
            "⚠️ " + friendly_error(error) + "\n"
            + admin_contact_line(context)
        )


# ================= DOWNLOAD ENGINE =================

class DownloadCancelled(Exception):
    pass


def download_media(
    url,
    quality,
    folder,
    cancel_event,
    progress_callback,
):
    output = str(Path(folder) / "media.%(ext)s")
    options = base_options(folder)

    if quality == "mp3":
        options["format"] = "bestaudio/best"
        options["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    else:
        q = quality
        options["format"] = (
            f"bestvideo[height<={q}][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={q}]+bestaudio/"
            f"best[height<={q}]/best"
        )
        options["merge_output_format"] = "mp4"

    last_reported = {"percent": -5}

    def progress_hook(data):
        if cancel_event.is_set():
            raise DownloadCancelled()

        if data.get("status") == "downloading":
            raw_percent = data.get("_percent_str", "").strip()
            try:
                percent = int(float(raw_percent.replace("%", "")))
            except (TypeError, ValueError):
                return

            if percent >= last_reported["percent"] + 5:
                last_reported["percent"] = percent
                progress_callback(percent)

        elif data.get("status") == "finished":
            progress_callback(100)

    options.update(
    {
        "outtmpl": output,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 4,
        "socket_timeout": 30,
        "max_filesize": MAX_FILE_SIZE,
        "overwrites": True,
        "progress_hooks": [progress_hook],
        }
    )

    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([url])

    if cancel_event.is_set():
        raise DownloadCancelled()

    files = [
        path
        for path in Path(folder).glob("media.*")
        if path.is_file()
        and not path.name.endswith((".part", ".ytdl"))
    ]

    if not files:
        raise Exception("The output file could not be created.")

    result = max(files, key=lambda path: path.stat().st_mtime)

    if result.stat().st_size > MAX_FILE_SIZE:
        raise Exception("The file is larger than Telegram's size limit.")

    return str(result)


def cancel_keyboard():
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("✖️ Cancel download", callback_data=CANCEL_CALLBACK)]]
    )


async def cancel_download_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    user = update.effective_user
    jobs = context.bot_data.setdefault("active_downloads", {})
    job = jobs.get(user.id) if user else None

    if not job:
        await query.edit_message_text("There is no active download to cancel.")
        return

    job["cancel_event"].set()
    await query.edit_message_text(
        "🛑 Cancellation requested. Please wait..."
    )


def schedule_progress_update(
    loop,
    status_message,
    percent,
    user_id,
    jobs,
):
    job = jobs.get(user_id)
    if not job or job["cancel_event"].is_set():
        return

    async def update_message():
        current_job = jobs.get(user_id)
        if not current_job or current_job["cancel_event"].is_set():
            return

        try:
            await status_message.edit_text(
                f"⏬ Downloading... {percent}%\n"
                "You can cancel using the button below.",
                reply_markup=cancel_keyboard(),
            )
        except Exception:
            logger.debug("Could not update download progress message.")

    asyncio.run_coroutine_threadsafe(update_message(), loop)
    # ================= BUTTON HANDLER =================

async def button_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if not await is_member(update, context):
        settings = current_settings(context)
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "📢 Join the channel",
                        url=settings["channel_url"],
                    )
                ],
                [
                    InlineKeyboardButton(
                        "✅ I’ve Joined — Check Again",
                        callback_data=CHECK_CALLBACK,
                    )
                ],
            ]
        )
        await query.edit_message_text(
            "🔒 Please join the required channel before downloading.",
            reply_markup=keyboard,
        )
        return

    quality = query.data
    if quality not in ("1080", "720", "480", "mp3"):
        return

    user = update.effective_user
    if not user:
        return

    url = context.user_data.get("url")
    if not url:
        await query.edit_message_text(
            "⚠️ This link has expired. Please send it again."
        )
        return

    jobs = context.bot_data.setdefault("active_downloads", {})
    existing_job = jobs.get(user.id)
    if existing_job and not existing_job["cancel_event"].is_set():
        await query.edit_message_text(
            "You already have a download in progress. "
            "Please wait for it to finish or cancel it."
        )
        return

    cancel_event = threading.Event()
    status_message = query.message
    jobs[user.id] = {
        "cancel_event": cancel_event,
        "message_id": status_message.message_id,
    }

    label = "MP3" if quality == "mp3" else quality + "p"
    await query.edit_message_text(
        f"⏬ Starting your {label} download...",
        reply_markup=cancel_keyboard(),
    )

    loop = asyncio.get_running_loop()

    def progress_callback(percent):
        schedule_progress_update(
            loop=loop,
            status_message=status_message,
            percent=percent,
            user_id=user.id,
            jobs=jobs,
        )

    upload_timeouts = {
        "read_timeout": 180,
        "write_timeout": 180,
        "connect_timeout": 30,
        "pool_timeout": 30,
    }

    try:
        with tempfile.TemporaryDirectory() as folder:
            filename = await asyncio.to_thread(
                download_media,
                url,
                quality,
                folder,
                cancel_event,
                progress_callback,
            )

            if cancel_event.is_set():
                raise DownloadCancelled()

            await status_message.edit_text("📤 Uploading your file...")

            with open(filename, "rb") as media:
                if quality == "mp3":
                    await context.bot.send_audio(
                        chat_id=status_message.chat_id,
                        audio=media,
                        title=Path(filename).stem,
                        **upload_timeouts,
                    )
                elif Path(filename).suffix.lower() == ".mp4":
                    await context.bot.send_video(
                        chat_id=status_message.chat_id,
                        video=media,
                        supports_streaming=True,
                        **upload_timeouts,
                    )
                else:
                    await context.bot.send_document(
                        chat_id=status_message.chat_id,
                        document=media,
                        **upload_timeouts,
                    )

        await status_message.edit_text(
            "✅ Your download is complete and the file was sent successfully."
        )

    except DownloadCancelled:
        await status_message.edit_text("🛑 Download cancelled.")

    except Exception as error:
        logger.exception("Download failed")
        await status_message.edit_text(
            "⚠️ " + friendly_error(error) + "\n"
            + admin_contact_line(context)
        )

    finally:
        current_job = jobs.get(user.id)
        if current_job and current_job["cancel_event"] is cancel_event:
            jobs.pop(user.id, None)


# ================= ERROR HANDLER =================

async def error_handler(update, context):
    logger.error("Unhandled exception", exc_info=context.error)
    # ================= MAIN =================

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing")

    if not HOSTNAME:
        raise RuntimeError(
            "RENDER_EXTERNAL_HOSTNAME is missing. "
            "Deploy this application as a Render Web Service."
        )

    if not ADMIN_IDS:
        logger.warning(
            "ADMIN_IDS is empty. Admin commands will be unavailable."
        )

    logger.info("yt-dlp version: %s", yt_dlp.version.__version__)
    logger.info("Deno path: %s", DENO_PATH or "NOT FOUND")
    logger.info("Proxy: %s", "enabled" if PROXY_URL else "none")
    logger.info("Cookies file present: %s", os.path.isfile(COOKIE_FILE))

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(
        CallbackQueryHandler(
            membership_callback,
            pattern=r"^membership:check$",
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            cancel_download_callback,
            pattern=r"^download:cancel$",
        )
    )
    app.add_handler(CommandHandler("start", start))

    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("setchannel", setchannel_command))
    app.add_handler(CommandHandler("setwelcome", setwelcome_command))
    app.add_handler(CommandHandler("setcontact", setcontact_command))
    app.add_handler(CommandHandler("support", support_command))
    
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message,
        )
    )
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_error_handler(error_handler)

    webhook_url = f"https://{HOSTNAME}/{WEBHOOK_PATH}"

    logger.info("Starting AyiMediaDownloader")
    logger.info("Webhook URL: %s", webhook_url)

    app.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=webhook_url,
        secret_token=WEBHOOK_SECRET,
        bootstrap_retries=-1,
    )


if __name__ == "__main__":
    main()
