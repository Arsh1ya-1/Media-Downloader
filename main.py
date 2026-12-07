import os
import asyncio
import logging
import secrets
import tempfile
import shutil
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

# Required public channel for membership checks
REQUIRED_CHANNEL = "@AyiBots"
CHANNEL_URL = "https://t.me/AyiBots"

COOKIE_FILE = "/etc/secrets/youtube_cookies.txt"
FFMPEG_PATH = imageio_ffmpeg.get_ffmpeg_exe()
MAX_FILE_SIZE = 49 * 1024 * 1024

# Optional: set PROXY_URL in Render to route yt-dlp through a proxy.
PROXY_URL = os.getenv("PROXY_URL")

JOIN_CALLBACK = "membership:join"
CHECK_CALLBACK = "membership:check"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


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


def friendly_error(error):
    """Return a short, user-friendly English error message."""
    text = str(error)

    if "Sign in to confirm" in text or "not a bot" in text:
        return (
            "YouTube could not process this request from the server.\n"
            "Please try again later or contact the AyiMediaDownloader admin."
        )

    if "Requested format is not available" in text:
        return (
            "That video quality is unavailable.\n"
            "Please choose another quality or contact the admin for help."
        )

    if "File is larger than max-filesize" in text or "max-filesize" in text:
        return (
            "This file is larger than the 49 MB limit.\n"
            "Please try a lower quality or MP3."
        )

    return (
        "An error occurred while processing your request.\n"
        "Please try again later or contact the AyiMediaDownloader admin."
    )


def membership_keyboard():
    """Buttons shown when the user has not joined the required channel."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "📢 Join @AyiBots",
                    url=CHANNEL_URL,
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


async def is_member(update, context):
    """Check whether the current user belongs to the required channel."""
    user = update.effective_user
    if not user:
        return False

    try:
        member = await context.bot.get_chat_member(
            chat_id=REQUIRED_CHANNEL,
            user_id=user.id,
        )
        return member.status in ("member", "administrator", "creator")
    except Exception:
        logger.exception("Could not check membership in %s", REQUIRED_CHANNEL)
        return False


async def require_membership(update, context):
    """Allow members through; otherwise show the join prompt."""
    if await is_member(update, context):
        return True

    message = update.effective_message
    if message:
        await message.reply_text(
            "🔒 To use AyiMediaDownloader, please join our channel first:\n"
            "@AyiBots\n\n"
            "After joining, tap “I’ve Joined — Check Again”.",
            reply_markup=membership_keyboard(),
        )

    return False


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return

    if not await require_membership(update, context):
        return

    await update.message.reply_text(
        """Hello! 🚀

Welcome to AyiMediaDownloader.

Send a video link from:
YouTube | Instagram | TikTok | Facebook | X

Other websites supported by yt-dlp may also work."""
    )


async def membership_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    if query.data == JOIN_CALLBACK:
        await query.answer(
            "Tap the channel button to join, then check your membership.",
            show_alert=True,
        )
        return

    if query.data != CHECK_CALLBACK:
        return

    if await is_member(update, context):
        await query.edit_message_text(
            "✅ Membership confirmed!\n"
            "Send /start or send a video link to use AyiMediaDownloader."
        )
    else:
        await query.answer(
            "I couldn’t confirm your membership yet. Join @AyiBots and try again.",
            show_alert=True,
        )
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

            for fmt in formats:
                logger.info(
                    "FORMAT: id=%s | ext=%s | height=%s | audio=%s | video=%s",
                    fmt.get("format_id"),
                    fmt.get("ext"),
                    fmt.get("height"),
                    fmt.get("acodec"),
                    fmt.get("vcodec"),
                )

            return info


# ================= MESSAGE HANDLER =================

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return

    # Check membership for every submitted link, not only /start.
    if not await require_membership(update, context):
        return

    url = update.message.text.strip()

    if not url.startswith(("https://", "http://")):
        await update.message.reply_text(
            "❌ Please send a valid video link."
        )
        return

    msg = await update.message.reply_text("⏳ Checking your link...")

    try:
        info = await asyncio.to_thread(extract_info, url)

        title = info.get("title") or "Media"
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

        await msg.edit_text(
            f"📌 {title}\n\nChoose your preferred quality:",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )

    except Exception as error:
        logger.exception("Media extraction failed")
        await msg.edit_text(
            "⚠️ An error occurred while processing your link.\n"
            "Please try again later or contact the "
            "AyiMediaDownloader admin."
        )


# ================= DOWNLOAD ENGINE =================

def download_media(url, quality, folder):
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

    options.update(
        {
            "outtmpl": output,
            "fragment_retries": 3,
            "socket_timeout": 30,
            "max_filesize": MAX_FILE_SIZE,
            "overwrites": True,
        }
    )

    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([url])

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


# ================= BUTTON HANDLER =================

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    # Membership might have changed after the link was submitted.
    if not await is_member(update, context):
        await query.edit_message_text(
            "🔒 Please join @AyiBots to use AyiMediaDownloader.",
            reply_markup=membership_keyboard(),
        )
        return

    quality = query.data
    url = context.user_data.get("url")

    if quality not in ("1080", "720", "480", "mp3"):
        return

    if not url:
        await query.edit_message_text(
            "⚠️ This link has expired. Please send it again."
        )
        return

    label = "MP3" if quality == "mp3" else quality + "p"
    await query.edit_message_text(f"⏳ Downloading in {label}...")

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
            )

            with open(filename, "rb") as media:
                if quality == "mp3":
                    await context.bot.send_audio(
                        chat_id=query.message.chat_id,
                        audio=media,
                        title=Path(filename).stem,
                        **upload_timeouts,
                    )
                elif Path(filename).suffix.lower() == ".mp4":
                    await context.bot.send_video(
                        chat_id=query.message.chat_id,
                        video=media,
                        supports_streaming=True,
                        **upload_timeouts,
                    )
                else:
                    await context.bot.send_document(
                        chat_id=query.message.chat_id,
                        document=media,
                        **upload_timeouts,
                    )

        await query.edit_message_text(
            "✅ Your download is complete and the file was sent successfully."
        )

    except Exception as error:
        logger.exception("Download failed")
        await query.edit_message_text(
            "⚠️ An error occurred while downloading your media.\n"
            "Please try again later or contact the "
            "AyiMediaDownloader admin."
        )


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

    logger.info("yt-dlp version: %s", yt_dlp.version.__version__)
    logger.info(
        "Deno path: %s",
        DENO_PATH or "NOT FOUND (YouTube may use limited clients)",
    )
    logger.info("Proxy: %s", "enabled" if PROXY_URL else "none")
    logger.info("Cookies file present: %s", os.path.isfile(COOKIE_FILE))

    app = Application.builder().token(BOT_TOKEN).build()

    # Handle membership-button callbacks before the download-quality callbacks.
    app.add_handler(
        CallbackQueryHandler(
            membership_callback,
            pattern=r"^membership:",
        )
    )
    app.add_handler(CommandHandler("start", start))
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
    
